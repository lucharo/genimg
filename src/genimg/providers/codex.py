"""Subscription image generation through a local, ephemeral Codex CLI run.

Codex 0.153.4 omits image-tool items from exec JSONL. Collect only fresh PNGs
in the generated_images directory belonging to the emitted thread.started ID;
never interpret the agent's prose as an output path or scan other runs.
"""
from __future__ import annotations

import json
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from ..auth import codex as auth_codex
from ..auth.base import AuthProfile
from ..interfaces import GenerateRequest, IImageGen, ProbeResult, write_image
from . import agent_cli
from .base import PROMPT_ASPECTS, Capabilities, Provider

TIMEOUT_SECONDS = 300


def _failure_hint(events: list[dict]) -> str:
  # Classify diagnostics without printing a child transcript or credential fragments.
  text = json.dumps(events).lower()
  if any(s in text for s in ("usage limit", "rate limit", "quota", "limit reached")):
    return "Codex subscription limit reached; check your Codex usage before retrying."
  if any(s in text for s in ("refused", "cannot help", "can't help", "content policy")):
    return "Codex refused the image request."
  return "Check native image-tool availability, `codex login status` and CLI version."


class CodexImageGen(IImageGen):
  max_parallel = 2

  def __init__(self, profile: AuthProfile | None = None):
    self.profile = profile

  def _info(self):
    return (self.profile or auth_codex.CodexSubscription()).info().as_dict()

  def probe(self, model: str, region: str | None = None) -> ProbeResult:
    info = self._info()
    return ProbeResult(model=model, status="ready" if info["ok"] else "auth",
                       detail="ChatGPT login ready; native image generation not probed" if info["ok"] else str(info["hint"]))

  def generate(self, req: GenerateRequest):
    agent_cli.refuse_api_controls(req, "Codex")
    info = self._info()
    if not info["ok"]:
      raise RuntimeError(str(info["hint"]))
    return super().generate(req)

  def _generate_single_image(self, req: GenerateRequest, i: int) -> Path:
    example_paths = [p.expanduser().resolve() for pair in req.examples for p in pair]
    refs = example_paths + [p.expanduser().resolve() for p in ([req.input] if req.input else []) + req.refs]
    for ref in refs:
      if not ref.is_file():
        raise RuntimeError(f"Reference image not found: {ref}")
    prompt = (
      "Use the native image_gen tool exactly once to generate or edit exactly one image. "
      "Do not use APIs, genimg, drawing code or other generation tools. Do not modify project files. "
      "If the native tool is unavailable or refuses the request, stop and explain the failure.\n"
    )
    if req.examples:
      for k in range(len(req.examples)):
        prompt += f"Attached images {2 * k + 1} and {2 * k + 2} are Example {k + 1} (input → output).\n"
      if req.input:
        prompt += f"Attached image {len(example_paths) + 1} is the query input to transform in the same way.\n"
      prompt += "Use referenced_image_paths: " + json.dumps([str(p) for p in refs]) + ".\n"
    elif refs:
      prompt += ("Edit the first attached image; any remaining images are references.\n" if req.input
                 else "Create a new image guided by the attached references.\n")
      prompt += "The attached images are the input/references, in this order. Use referenced_image_paths: " + json.dumps([str(p) for p in refs]) + ".\n"
    if req.aspect_ratio:
      prompt += f"Requested aspect ratio: {req.aspect_ratio}.\n"
    prompt += "Image request:\n" + req.prompt
    cmd = ["codex", "exec", "--ignore-user-config", "--enable", "image_generation",
           "--disable", "shell_tool", "-c", "project_doc_max_bytes=0",
           "--skip-git-repo-check", "--sandbox", "read-only", "--ephemeral", "--json"]
    for ref in refs:
      cmd.extend(["-i", str(ref)])
    cmd.append("-")
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="genimg-codex-") as workdir:
      returncode, stdout = agent_cli.run(
        cmd, prompt, workdir, env=auth_codex.subprocess_env(), timeout=TIMEOUT_SECONDS, name="Codex")
    events = agent_cli.json_events(stdout)
    if returncode or any(e.get("type") in {"turn.failed", "error"} for e in events):
      raise RuntimeError("Codex generation failed. " + _failure_hint(events) + " No API fallback was used.")
    threads = [e.get("thread_id") for e in events if e.get("type") == "thread.started"]
    if len(threads) != 1 or not any(e.get("type") == "turn.completed" for e in events):
      raise RuntimeError("Codex did not complete one image-generation run. Update the Codex CLI and retry.")
    try:
      thread_id = str(uuid.UUID(threads[0]))
    except (ValueError, TypeError, AttributeError) as e:
      raise RuntimeError("Codex returned an invalid thread ID.") from e
    directory = auth_codex.codex_home() / "generated_images" / thread_id
    candidates = [p for p in directory.glob("*.png") if p.is_file() and not p.is_symlink()
                  and p.resolve().parent == directory and p.stat().st_mtime >= started - 1]
    if len(candidates) != 1:
      raise RuntimeError("Codex returned no unique native PNG for this run. " + _failure_hint(events))
    source = candidates[0]
    try:
      with Image.open(source) as img:
        if img.format != "PNG":
          raise ValueError("not PNG")
        img.verify()
      with Image.open(source) as img:
        img.load()
    except (OSError, ValueError, SyntaxError) as e:
      raise RuntimeError("Codex produced an invalid PNG; output was not saved.") from e
    return write_image(source.read_bytes(), self.safe_output_path(req, i))


class CodexProvider(Provider):
  name = "codex"
  label = "Codex subscription"
  alias_prefix = "codex"
  auth_modes = auth_codex.MODES
  flags = frozenset()
  billing = "subscription"
  runtime_selects_model = True
  order = 30

  def capabilities(self, model_id: str) -> Capabilities:
    # Codex picks the image model and size; the aspect ratio is only a prompt request.
    return Capabilities(resolutions=frozenset(), aspect_ratios=PROMPT_ASPECTS, batch=False)

  def infer_model(self, model_id: str):
    return None

  def make(self, profile: AuthProfile | None = None, **kw: Any) -> IImageGen:
    return CodexImageGen(profile=profile)

  def probe_default(self) -> tuple[str, str | None]:
    return "codex:image", None
