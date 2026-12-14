"""Provider-neutral types + IImageGen base class with shared parallel template."""
from __future__ import annotations

import io
import re
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import ClassVar, Literal, get_args

from PIL import Image, ImageOps
from pydantic import BaseModel, Field, field_validator

Resolution = Literal["512", "1K", "2K", "4K", "8K"]
AspectRatio = Literal[
  "1:1", "1:4", "1:8", "2:3", "3:2", "3:4", "4:1",
  "4:3", "4:5", "5:4", "8:1", "9:16", "16:9", "21:9",
]
Quality = Literal["low", "medium", "high", "xhigh", "max", "auto"]
ThinkingLevel = Literal["minimal", "medium", "high"]
Task = Literal["upscale", "svg_layering"]
# None = fan out in parallel; "batch" requests one provider-side multi-image call.
Mode = Literal["parallel", "batch"]

_RESOLUTION_TIERS = frozenset(get_args(Resolution))
_CUSTOM_SIZE_RE = re.compile(r"^(\d+)[xX](\d+)$")


class GenerateRequest(BaseModel):
  prompt: str
  output: Path
  model: str
  refs: list[Path] = Field(default_factory=list)
  input: Path | None = None
  # One-shot / few-shot visual in-context learning example pairs: (before, after).
  examples: list[tuple[Path, Path]] = Field(default_factory=list)
  # Binary PNG mask matching `input` dimensions (white = edit, black = keep).
  mask: Path | None = None
  # Request a transparent 4-channel RGBA PNG background (background=TRANSPARENT).
  transparent: bool = False
  # Specialized image task: direct upsampling ("upscale") or editable SVG ("svg_layering").
  task: Task | None = None
  resolution: str | None = None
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
  # No -o given: the output suffix is only genimg's default, so an image the model sent in
  # another format keeps its own bytes and suffix (a gdm:nb3 JPEG stays .jpg, credentials intact).
  keep_model_format: bool = False

  @field_validator("resolution")
  @classmethod
  def _validate_resolution(cls, value: str | None) -> str | None:
    if value is None or value in _RESOLUTION_TIERS:
      return value
    m = _CUSTOM_SIZE_RE.fullmatch(value.strip())
    if m and int(m.group(1)) > 0 and int(m.group(2)) > 0:
      return f"{int(m.group(1))}x{int(m.group(2))}"
    raise ValueError(
      f"resolution must be one of {sorted(_RESOLUTION_TIERS)} or WIDTHxHEIGHT, got {value!r}"
    )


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


def input_paths_set(req: GenerateRequest) -> set[Path]:
  """Every resolved input/reference/example/mask path that an output must never overwrite."""
  paths: list[Path] = []
  if req.input:
    paths.append(req.input)
  if req.mask:
    paths.append(req.mask)
  paths.extend(req.refs)
  for before, after in req.examples:
    paths.extend((before, after))
  return {p.expanduser().resolve(strict=False) for p in paths}


def _path_collides(candidate: Path, reserved: set[Path]) -> bool:
  resolved = candidate.expanduser().resolve(strict=False)
  if resolved in reserved:
    return True
  if candidate.exists():
    for existing in reserved:
      if existing.exists():
        try:
          if candidate.samefile(existing):
            return True
        except OSError:
          pass
  return False


def avoid_input_collision(candidate: Path, reserved: set[Path]) -> Path:
  """Return `candidate` if it does not collide with any path in `reserved`, else add `_outK`."""
  if not _path_collides(candidate, reserved):
    reserved.add(candidate.expanduser().resolve(strict=False))
    return candidate
  stem, suffix = candidate.stem, candidate.suffix
  for k in range(1, 1000):
    alt = candidate.with_name(f"{stem}_out{k}{suffix}")
    if not _path_collides(alt, reserved):
      reserved.add(alt.expanduser().resolve(strict=False))
      return alt
  raise RuntimeError(f"could not pick a non-colliding output path for {candidate}")


# Output suffix -> the format written there. Other suffixes (.svg) get the bytes as they came.
_SUFFIX_FORMAT = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
_FORMAT_SUFFIX = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}
# Pillow's docs advise against JPEG quality above 95: larger files, no visible gain.
_JPEG_QUALITY = 95


def write_image(raw: bytes, target: Path, req: GenerateRequest | None = None) -> Path:
  """Write a provider's image bytes to `target` in the format its suffix names; return the path.

  Bytes already in that format are written untouched, keeping RGBA alpha and C2PA chunks.
  Other raster bytes are re-encoded with Pillow, so a JPEG answer saved to a .png path is a
  real PNG (#144). Transparency is flattened onto white for JPEG, which has none. Bytes Pillow cannot
  read (SVG XML) are written as they came. When `req.keep_model_format` is set, mismatched
  bytes are written untouched under their own suffix instead (`x.png` becomes `x.jpg`)."""
  target.parent.mkdir(parents=True, exist_ok=True)
  fmt = _SUFFIX_FORMAT.get(target.suffix.lower())
  try:
    img = Image.open(io.BytesIO(raw)) if fmt else None
  except OSError:  # includes UnidentifiedImageError
    img = None
  if img is None:
    target.write_bytes(raw)
    return target
  with img:
    if req is not None and req.keep_model_format and img.format != fmt and img.format in _FORMAT_SUFFIX:
      # The new suffix was never checked against the inputs: x.png is free, but x.jpg may be the input.
      target = avoid_input_collision(target.with_suffix(_FORMAT_SUFFIX[img.format]), input_paths_set(req))
      fmt = img.format
    if img.format == fmt:
      target.write_bytes(raw)
      return target
    _encode(img, target, fmt)
  return target


def _encode(img: Image.Image, target: Path, fmt: str) -> None:
  """Re-encode a decoded image as `fmt` so it still looks the same."""
  # The encoders write no EXIF unless asked, so turn the pixels the way the tag says.
  img = ImageOps.exif_transpose(img)
  # A CMYK profile does not describe the RGB pixels it is converted to.
  icc = img.info.get("icc_profile") if img.mode != "CMYK" else None
  if fmt == "JPEG" and (img.mode not in ("RGB", "L") or "transparency" in img.info):
    # Alpha, palette or tRNS-keyed transparency: JPEG has none, so composite onto white.
    rgba = img.convert("RGBA")
    img = Image.new("RGB", rgba.size, "white")
    img.paste(rgba, mask=rgba.getchannel("A"))
  elif "transparency" in img.info:
    img = img.convert("RGBA")  # the WebP writer drops a tRNS colour key
  elif img.mode == "CMYK":
    img = img.convert("RGB")  # PNG cannot hold CMYK, which a JPEG may decode as
  # Always pass icc_profile: the PNG writer otherwise reads it from img.info, CMYK one included.
  options: dict[str, object] = {"quality": _JPEG_QUALITY} if fmt == "JPEG" else {}
  img.save(target, format=fmt, icc_profile=icc, **options)


class ProbeResult(BaseModel):
  model: str
  status: Literal["listed", "ready", "missing", "working", "404", "403", "auth", "unreachable", "error"]
  detail: str = ""


class IImageGen(ABC):
  """Template-method base. Subclasses implement _generate_single_image() and probe();
  generate() handles n=1 directly, dispatches n>1 in parallel, and routes explicit
  batch mode to _generate_batch() (override where the provider supports one n-image call)."""

  max_parallel: int = 5

  @abstractmethod
  def _generate_single_image(
    self, req: GenerateRequest, i: int,
  ) -> (
    Path
    | list[Path]
    | tuple[Path | list[Path], Usage | list[Usage | None] | None]
    | tuple[Path | list[Path], Usage | list[Usage | None] | None, ModelText | None]
  ):
    """Generate one variant (usually 1 file, or multiple files for layer splits / SVG+preview /
    multi-input upscale). Index `i` is used to derive numbered output paths. Providers whose
    API reports token usage return it (or one Usage per internal call) with the path(s), and
    providers whose API returns text beside the image return that third."""

  def _generate_batch(
    self, req: GenerateRequest,
  ) -> list[Path] | tuple[list[Path], Usage | None] | tuple[list[Path], Usage | None, list[ModelText | None]]:
    """Generate all n images in ONE API request. Only providers with a server-side
    n>1 call override this; the CLI validates mode support before dispatch."""
    raise RuntimeError(f"provider does not support --mode batch for {req.model!r}")

  @staticmethod
  def _unpack(made) -> tuple[list[Path], list[Usage | None], ModelText | list[ModelText | None] | None]:
    """Normalize a provider's return into (list[Path], list[Usage | None], text-or-texts-or-None)."""
    if not isinstance(made, tuple):
      raw_paths, raw_usage, raw_text = made, None, None
    elif len(made) == 2:
      raw_paths, raw_usage, raw_text = made[0], made[1], None
    else:
      raw_paths, raw_usage, raw_text = made[0], made[1], made[2]
    paths = [raw_paths] if isinstance(raw_paths, Path) else list(raw_paths)
    usages = list(raw_usage) if isinstance(raw_usage, list) else [raw_usage]
    return paths, usages, raw_text

  @abstractmethod
  def probe(self, model: str, region: str | None = None) -> ProbeResult: ...

  def generate(self, req: GenerateRequest) -> GenerateResult:
    if req.mode == "batch" and req.n > 1:
      paths, usages, texts = self._unpack(self._generate_batch(req))
      text_list = texts if (isinstance(texts, list) and any(t is not None for t in texts)) else []
      return GenerateResult(paths=paths, model_used=req.model, usage=usages, text=text_list)
    if req.n == 1:
      paths, usages, text = self._unpack(self._generate_single_image(self.req_for_index(req, 0), 0))
      if isinstance(text, list):
        text_list = text if any(t is not None for t in text) else []
      else:
        text_list = [text] if text is not None else []
      return GenerateResult(paths=paths, model_used=req.model, usage=usages, text=text_list)
    # Run variants independently: a batch tool should keep the images that succeeded
    # rather than discard everything (and orphan already-written files) on one failure.
    results: dict[int, list[Path]] = {}
    usages_by_idx: dict[int, list[Usage | None]] = {}
    texts: dict[int, ModelText | None] = {}
    errors: dict[int, Exception] = {}
    with ThreadPoolExecutor(max_workers=min(req.n, self.max_parallel)) as ex:
      futures = {ex.submit(self._generate_single_image, self.req_for_index(req, i), i): i
                 for i in range(req.n)}
      for future in as_completed(futures):
        i = futures[future]
        try:
          results[i], usages_by_idx[i], texts[i] = self._unpack(future.result())
        except Exception as e:  # noqa: BLE001 — re-raised (all-fail) or reported (partial) below
          errors[i] = e
    if not results:
      raise errors[min(errors)]  # all variants failed — surface the first (keeps provider-friendly mapping)
    ordered_paths: list[Path] = []
    ordered_indices: list[int] = []
    ordered_text: list[ModelText | None] = []
    for i in sorted(results):
      for j, p in enumerate(results[i]):
        ordered_paths.append(p)
        ordered_indices.append(i)
        ordered_text.append(texts[i] if j == 0 else None)
    error_msgs = [f"#{i + 1}: {type(errors[i]).__name__}: {errors[i]}" for i in sorted(errors)]
    # A failed call may still have been billed, and its usage is lost with the error: a None
    # for it leaves the generation's usage-priced cost unknown, so the estimate is recorded.
    flat_usages: list[Usage | None] = []
    for i in range(req.n):
      flat_usages.extend(usages_by_idx[i] if i in usages_by_idx else [None])
    return GenerateResult(paths=ordered_paths, model_used=req.model, errors=error_msgs,
                          indices=ordered_indices, usage=flat_usages,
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

  @classmethod
  def safe_numbered_paths(cls, req: GenerateRequest) -> list[Path]:
    """Deterministically resolve all `req.n` output paths so none overwrite any input/example/mask."""
    reserved = input_paths_set(req)
    return [avoid_input_collision(cls.numbered_path(req.output, k, req.n), reserved) for k in range(req.n)]

  @classmethod
  def safe_output_path(cls, req: GenerateRequest, i: int) -> Path:
    """Thread-safe destination for variant `i` (pre-checks all slots against all input/example paths)."""
    return cls.safe_numbered_paths(req)[i]
