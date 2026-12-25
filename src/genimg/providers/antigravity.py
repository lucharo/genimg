"""Image generation on the user's own plan through one headless Antigravity CLI run.

Google's terms allow the unmodified CLI to be called as a tool (`agy -p`) and forbid using its
credentials elsewhere, or the CLI as a raw model proxy. So each image is one ordinary run of the
user's own signed-in CLI, one at a time, never retried: https://antigravity.google/terms

agy 1.5.25 saves a finished image in its own folder for the conversation and reports no path.
Read only the conversation this run started; never take a path from the agent's prose.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from ..auth import antigravity as auth_antigravity
from ..auth.base import AuthProfile
from ..interfaces import GenerateRequest, IImageGen, ProbeResult, write_image
from . import agent_cli
from .base import PROMPT_ASPECTS, Capabilities, Provider

TIMEOUT_SECONDS = 300
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})


class AllowanceSpent(RuntimeError):
  """The plan's image allowance is used up, so another run would only be refused."""


def _failure(events: list[dict]) -> RuntimeError:
  # Classify the final report without printing it. Earlier events repeat the user's prompt.
  text = json.dumps([e.get("result") for e in events if e.get("event") == "result"]).lower()
  if any(s in text for s in ("quota exceeded", "quota will reset", "resource_exhausted", "exhausted your capacity")):
    reset = re.search(r"reset after ((?:\d+[hms])+)", text)
    return AllowanceSpent(
      "Antigravity's image allowance is used up" + (f"; it resets in {reset.group(1)}" if reset else "")
      + ". `agy usage` does not count images.")
  if "no capacity available" in text:
    return RuntimeError("Google has no capacity for Antigravity's image model right now; try again later.")
  if any(s in text for s in ("authentication required", "please sign in")):
    return RuntimeError("Antigravity is signed out. Run `agy` and sign in with Google.")
  if any(s in text for s in ("refused", "cannot help", "can't help", "safety", "content policy")):
    return RuntimeError("Antigravity refused the image request.")
  if "no image generated" in text:
    return RuntimeError("Google's image model sent back no image for this request; change it or try again later.")
  return RuntimeError("Antigravity returned no image. Check `agy usage` and update the CLI with `agy update`.")


class AntigravityImageGen(IImageGen):
  max_parallel = 1

  def __init__(self, profile: AuthProfile | None = None):
    self.profile = profile
    self._spent: AllowanceSpent | None = None

  def _info(self):
    return (self.profile or auth_antigravity.AntigravitySubscription()).info()

  def probe(self, model: str, region: str | None = None) -> ProbeResult:
    info = self._info()
    return ProbeResult(model=model, status="ready" if info.ok else "auth",
                       detail="Google sign-in ready; image generation not probed" if info.ok else info.hint)

  def generate(self, req: GenerateRequest):
    agent_cli.refuse_api_controls(req, "Antigravity")
    info = self._info()
    if not info.ok:
      raise RuntimeError(info.hint)
    self._spent = None
    return super().generate(req)

  def _generate_single_image(self, req: GenerateRequest, i: int) -> Path:
    if self._spent:
      raise self._spent
    try:
      return write_image(self._run_agent(req), self.safe_output_path(req, i), req)
    except AllowanceSpent as e:
      self._spent = e
      raise

  def _run_agent(self, req: GenerateRequest) -> bytes:
    """One agent run for one image; returns the image's bytes."""
    sources = [p for pair in req.examples for p in pair] + ([req.input] if req.input else []) + req.refs
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="genimg-antigravity-") as tmp:
      workdir = Path(tmp).resolve()
      # The agent may read only its working folder without asking, so the images go there.
      images = []
      for k, source in enumerate(sources, 1):
        source = source.expanduser()
        if not source.is_file():
          raise RuntimeError(f"Reference image not found: {source}")
        images.append(Path(shutil.copyfile(source, workdir / f"image_{k}{source.suffix.lower()}")))
      cmd = ["agy", "--sandbox", "--mode", "accept-edits", "--disable-slash-commands",
             "--input-format", "stream-json", "--output-format", "stream-json"]
      message = {"event": "user", "message": {"content": _prompt(req, images)}}
      timed_out = None
      try:
        _, stdout = agent_cli.run(cmd, json.dumps(message) + "\n", str(workdir),
                                  env=auth_antigravity.subprocess_env(), timeout=TIMEOUT_SECONDS, name="Antigravity")
      except agent_cli.RunTimeout as e:
        timed_out, stdout = e, e.stdout
    events = agent_cli.json_events(stdout)
    conversations = [e.get("conversation_id") for e in events if e.get("event") == "init"]
    if len(conversations) != 1:
      raise timed_out or _failure(events)
    try:
      conversation = str(uuid.UUID(conversations[0]))
    except (ValueError, TypeError, AttributeError) as e:
      raise RuntimeError("Antigravity returned an invalid conversation ID.") from e
    folder = auth_antigravity.antigravity_home() / "brain" / conversation
    made = [p for p in folder.glob("*") if p.suffix.lower() in _IMAGE_SUFFIXES and p.is_file()
            and not p.is_symlink() and p.stat().st_mtime >= started - 1]
    # An image that was made is kept even if the agent then failed or hung: it used allowance.
    if not made:
      raise timed_out or _failure(events)
    # Antigravity may redraw an image it finds wrong, so the last one is its answer.
    image = max(made, key=lambda p: p.stat().st_mtime_ns)
    try:
      with Image.open(image) as img:
        img.load()
    except (OSError, ValueError, SyntaxError) as e:
      raise RuntimeError("Antigravity produced an invalid image; output was not saved.") from e
    return image.read_bytes()


def _prompt(req: GenerateRequest, images: list[Path]) -> str:
  lines = [
    "Make exactly one image: call your image generation tool once, through the image-generator subagent "
    "if you do not have the tool yourself. If the call fails for any reason, do not retry or schedule a "
    "retry; stop and report the exact error. Do not draw with code or use any other service. Do not copy, "
    "convert, inspect or open the finished image, and do not run commands.",
  ]
  if images:
    lines.append("Pass these images to the tool, in this order: " + json.dumps([str(p) for p in images]) + ".")
  for k in range(len(req.examples)):
    lines.append(f"Images {2 * k + 1} and {2 * k + 2} are example {k + 1} (input → output).")
  first = 2 * len(req.examples) + 1
  if req.input:
    lines.append(f"Image {first} is the image to edit" + (" in the same way" if req.examples else "") + ".")
    first += 1
  if req.refs:
    lines.append(f"Images from {first} on are references to guide the result.")
  if req.aspect_ratio:
    lines.append(f"Requested aspect ratio: {req.aspect_ratio}.")
  lines.append("Pass the image request below to the tool word for word.\nImage request:\n" + req.prompt)
  return "\n".join(lines)


class AntigravityProvider(Provider):
  name = "antigravity"
  label = "Antigravity"
  alias_prefix = "antigravity"
  auth_modes = auth_antigravity.MODES
  flags = frozenset()
  billing = "subscription"
  runtime_selects_model = True
  order = 31

  def capabilities(self, model_id: str) -> Capabilities:
    # Antigravity picks the image model and size; the aspect ratio is only a prompt request.
    return Capabilities(resolutions=frozenset(), aspect_ratios=PROMPT_ASPECTS, batch=False)

  def infer_model(self, model_id: str):
    return None

  def make(self, profile: AuthProfile | None = None, **kw: Any) -> IImageGen:
    return AntigravityImageGen(profile=profile)

  def probe_default(self) -> tuple[str, str | None]:
    return "antigravity:image", None
