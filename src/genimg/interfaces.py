"""Provider-neutral types + IImageGen base class with shared parallel template."""
from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel, Field

Resolution = Literal["512", "1K", "2K", "4K", "8K"]
AspectRatio = Literal[
  "1:1", "1:4", "1:8", "2:3", "3:2", "3:4", "4:1",
  "4:3", "4:5", "5:4", "8:1", "9:16", "16:9", "21:9",
]
Quality = Literal["low", "medium", "high", "xhigh", "max", "auto"]
ThinkingLevel = Literal["minimal", "medium", "high"]
# None = fan out in parallel; "batch" requests one provider-side multi-image call.
Mode = Literal["parallel", "batch"]


class GenerateRequest(BaseModel):
  prompt: str
  output: Path
  model: str
  refs: list[Path] = Field(default_factory=list)
  input: Path | None = None
  resolution: Resolution | None = None
  aspect_ratio: AspectRatio | None = None
  n: int = 1
  quality: Quality | None = None
  thinking_level: ThinkingLevel | None = None
  region: str | None = None
  project: str | None = None
  # Submission mode (--mode): "parallel" fans out n single-image requests, "batch" sends
  # ONE n-image request. None = provider's natural mode.
  mode: Mode | None = None
  # Diverse mode (-d): per-index effective prompts, len == n. When set, generation i
  # uses prompt_variants[i] instead of prompt (which stays the base prompt).
  # Parallel-mode mechanism only; in batch mode diversity rides the `diverse` flag.
  prompt_variants: list[str] | None = None
  # Diverse + batch (Gemini only): the single request instructs the model to make
  # its n outputs deliberately different.
  diverse: bool = False
  # --thoughts (Gemini only): ask the model for summaries of its reasoning, returned as
  # text parts marked as thoughts and kept apart from its answer text.
  include_thoughts: bool = False


class ModelText(BaseModel):
  """Text a model returned beside one image: its answer, and its thought summaries when asked."""
  text: str | None = None
  thoughts: str | None = None


class Usage(BaseModel):
  """Token counts one API response reported, split by how each is billed."""
  input_text: int = 0
  input_image: int = 0
  input_cached: int = 0  # cached prompt tokens, billed at the cached-input rate
  output_text: int = 0   # text and reasoning output
  output_image: int = 0
  # Where the request went, when that changes the rate: Gemini records "vertex:<location>"
  # or "gemini-api". None when the provider prices every endpoint alike.
  endpoint: str | None = None

  TOKEN_KINDS: ClassVar[tuple[str, ...]] = ("input_text", "input_image", "input_cached", "output_text", "output_image")


class GenerateResult(BaseModel):
  paths: list[Path]
  model_used: str
  cost_usd: float | None = None
  # One entry per API call: None where a call reported no usage or failed, so a partial
  # generation's cost is never priced as complete.
  usage: list[Usage | None] = Field(default_factory=list)
  errors: list[str] = Field(default_factory=list)  # per-variant failures on a partially-successful n>1 batch
  # Original generation index of each entry in paths. On a partial success the paths
  # list is compacted, so per-index data (e.g. -d prompt deltas) must be selected via
  # these indices, not by position. None = identity (no failures possible/observed).
  indices: list[int] | None = None
  # Text the model returned beside each entry in paths (same order), or an empty list when
  # the provider returns no text at all.
  text: list[ModelText | None] = Field(default_factory=list)


class ProbeResult(BaseModel):
  model: str
  status: Literal["listed", "ready", "missing", "working", "404", "403", "auth", "error"]
  detail: str = ""


class IImageGen(ABC):
  """Template-method base. Subclasses implement _generate_single_image() and probe();
  generate() handles n=1 directly, dispatches n>1 in parallel, and routes explicit
  batch mode to _generate_batch() (override where the provider supports one n-image call)."""

  max_parallel: int = 5

  @abstractmethod
  def _generate_single_image(
    self, req: GenerateRequest, i: int,
  ) -> Path | tuple[Path, Usage | None] | tuple[Path, Usage | None, ModelText | None]:
    """Generate exactly one image. Index `i` is used to derive numbered output paths.
    Providers whose API reports token usage return it with the path, and providers whose
    API returns text beside the image return that third."""

  def _generate_batch(
    self, req: GenerateRequest,
  ) -> list[Path] | tuple[list[Path], Usage | None] | tuple[list[Path], Usage | None, list[ModelText | None]]:
    """Generate all n images in ONE API request. Only providers with a server-side
    n>1 call override this; the CLI validates mode support before dispatch."""
    raise RuntimeError(f"provider does not support --mode batch for {req.model!r}")

  @staticmethod
  def _unpack(made) -> tuple:
    """Split a provider's return into (paths-or-path, usage, text); usage and text are None
    when not reported."""
    if not isinstance(made, tuple):
      return made, None, None
    return made if len(made) == 3 else (*made, None)

  @abstractmethod
  def probe(self, model: str, region: str | None = None) -> ProbeResult: ...

  def generate(self, req: GenerateRequest) -> GenerateResult:
    if req.mode == "batch" and req.n > 1:
      paths, usage, texts = self._unpack(self._generate_batch(req))
      return GenerateResult(paths=paths, model_used=req.model, usage=[usage], text=texts or [])
    if req.n == 1:
      path, usage, text = self._unpack(self._generate_single_image(self.req_for_index(req, 0), 0))
      return GenerateResult(paths=[path], model_used=req.model, usage=[usage],
                            text=[text] if text is not None else [])
    # Run variants independently: a batch tool should keep the images that succeeded
    # rather than discard everything (and orphan already-written files) on one failure.
    results: dict[int, Path] = {}
    usages: dict[int, Usage | None] = {}
    texts: dict[int, ModelText | None] = {}
    errors: dict[int, Exception] = {}
    with ThreadPoolExecutor(max_workers=min(req.n, self.max_parallel)) as ex:
      futures = {ex.submit(self._generate_single_image, self.req_for_index(req, i), i): i
                 for i in range(req.n)}
      for future in as_completed(futures):
        i = futures[future]
        try:
          results[i], usages[i], texts[i] = self._unpack(future.result())
        except Exception as e:  # noqa: BLE001 — re-raised (all-fail) or reported (partial) below
          errors[i] = e
    if not results:
      raise errors[min(errors)]  # all variants failed — surface the first (keeps provider-friendly mapping)
    ordered_paths = [results[i] for i in sorted(results)]
    ordered_text = [texts[i] for i in sorted(results)]
    error_msgs = [f"#{i + 1}: {type(errors[i]).__name__}: {errors[i]}" for i in sorted(errors)]
    # A failed call may still have been billed, and its usage is lost with the error: a None
    # for it leaves the generation's usage-priced cost unknown, so the estimate is recorded.
    return GenerateResult(paths=ordered_paths, model_used=req.model, errors=error_msgs,
                          indices=sorted(results), usage=[usages.get(i) for i in range(req.n)],
                          text=ordered_text if any(t is not None for t in ordered_text) else [])

  @staticmethod
  def req_for_index(req: GenerateRequest, i: int) -> GenerateRequest:
    """Per-generation request: swaps in prompt_variants[i] in diverse mode."""
    if not req.prompt_variants:
      return req
    return req.model_copy(update={"prompt": req.prompt_variants[i]})

  @staticmethod
  def numbered_path(out: Path, i: int, n: int) -> Path:
    """Shared filename helper: <stem>_<i+1>.<ext> for n>1, bare path for n=1."""
    if n == 1:
      return out
    return out.with_name(f"{out.stem}_{i + 1}{out.suffix}")
