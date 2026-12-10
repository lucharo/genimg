"""Google Gemini Image provider."""
from __future__ import annotations

import io
import mimetypes
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from google.auth.exceptions import GoogleAuthError
from google.genai import types
from google.genai.errors import ClientError, ServerError
from PIL import Image, ImageOps

from ..auth import google as auth_google
from ..auth.base import AuthProfile
from ..auth.google import get_client
from ..interfaces import (
  GenerateRequest,
  GenerateResult,
  IImageGen,
  ModelText,
  ProbeResult,
  Usage,
  avoid_input_collision,
  input_paths_set,
)
from .base import ALL_ASPECTS, Capabilities, Provider, parse_custom_size, usd_for_usage
from .listing import error_results, listed_model_ids, results_from_model_ids

_GEMINI_ASPECTS = frozenset({"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"})
# SVG layering and 8K upscaling can run for several minutes; Vertex docs recommend >=300s.
_LONG_CALL_TIMEOUT_MS = 300_000
# Direct 8K upsampling requires ~2K input (>2.1 MP) or longest side >= 4096 px.
_UPSCALE_8K_MIN_PIXELS = 2_100_000
_UPSCALE_8K_MIN_LONG_EDGE = 4_096
# Binary mask editing caps at ~2K (~4.2 MP).
_MASK_MAX_PIXELS = 4_250_000
_MIME_EXT = {
  "image/png": ".png",
  "image/jpeg": ".jpg",
  "image/webp": ".webp",
  "image/svg+xml": ".svg",
}

# Rough public per-image rates (Vertex pricing + cloudprice.net); keyed by stable model id and
# max-edge resolution. None = provider default size.
_PER_IMAGE: dict[str, dict[str | None, float]] = {
  # Nano Banana 3 and 2.1: Vertex pricing notes [4] and [5], read 2026-12-09.
  "gemini-nano-banana-3":        {None: 0.034, "1K": 0.034, "2K": 0.05, "4K": 0.113, "8K": 0.34},
  "gemini-nano-banana-2.1":      {None: 0.034, "1K": 0.034, "2K": 0.05, "4K": 0.113},
  "gemini-3-pro-image":          {None: 0.134, "1K": 0.134, "2K": 0.134, "4K": 0.24},
  "gemini-3.1-flash-image":      {None: 0.067, "512": 0.045, "1K": 0.067, "2K": 0.101, "4K": 0.151},
  "gemini-3.1-flash-lite-image": {None: 0.034, "1K": 0.034, "2K": 0.05, "4K": 0.076},
}


# Per-token rates for pricing a response's own usage_metadata, USD per million tokens:
# https://cloud.google.com/vertex-ai/generative-ai/pricing (Gemini image models), read
# 2026-12-01. Input is one rate for text and images; text output covers response and reasoning.
# Only Flash Image lists a non-global rate; elsewhere a non-global region stays unpriced.
# The Gemini Developer API (the `direct` route, which has no region) charges the global rates:
# https://ai.google.dev/gemini-api/docs/pricing, read 2026-12-01.
_USAGE_USD_PER_M: dict[str, dict[str, dict[str, float]]] = {
  # Global only: both serve on no other endpoint (Vertex pricing, read 2026-12-09).
  "gemini-nano-banana-3": {"global": {"input_text": 1.5, "input_image": 1.5, "input_cached": 0.15,
                                      "output_text": 7.5, "output_image": 30.0}},
  "gemini-nano-banana-2.1": {"global": {"input_text": 1.5, "input_image": 1.5, "input_cached": 0.15,
                                        "output_text": 7.5, "output_image": 30.0}},
  "gemini-3-pro-image": {"global": {"input_text": 2.0, "input_image": 2.0, "input_cached": 0.2,
                                    "output_text": 12.0, "output_image": 120.0}},
  "gemini-3.1-flash-image": {
    "global": {"input_text": 0.5, "input_image": 0.5, "input_cached": 0.05,
               "output_text": 3.0, "output_image": 60.0},
    "non-global": {"input_text": 0.55, "input_image": 0.55, "input_cached": 0.055,
                   "output_text": 3.3, "output_image": 66.0},
  },
  "gemini-3.1-flash-lite-image": {"global": {"input_text": 0.25, "input_image": 0.25, "input_cached": 0.025,
                                             "output_text": 1.5, "output_image": 30.0}},
}


def endpoint_of(client: Any) -> str | None:
  """"vertex:<location>" or "gemini-api" for a genai client, None when it cannot tell."""
  # The public property: the private one is None for a Gemini API (direct) client.
  vertex = getattr(client, "vertexai", None)
  if not isinstance(vertex, bool):
    return None
  location = getattr(getattr(client, "_api_client", None), "location", None)
  return f"vertex:{location or 'global'}" if vertex else "gemini-api"


def usage_from(resp: Any, endpoint: str | None = None) -> Usage | None:
  """The token usage a generate_content response reports, or None when it cannot be split."""
  meta = getattr(resp, "usage_metadata", None)
  if meta is None or not meta.candidates_tokens_details:
    return None

  def by_modality(details, modality: str) -> int:
    return sum(d.token_count or 0 for d in details or []
               if str(getattr(d.modality, "value", d.modality)).upper() == modality)

  # prompt_token_count includes cached tokens; split the cached ones out of each modality so
  # none is billed at both the full and the cached rate.
  # genimg sends no tools; a response that still bills tool-use input is not priced here.
  if meta.tool_use_prompt_token_count or meta.candidates_token_count is None:
    return None
  thoughts = meta.thoughts_token_count or 0
  if meta.prompt_token_count is None:
    # Direct upsampling (task="UPSCALE") can omit prompt_token_count when 0 input tokens are
    # billed; only accept it as 0 when total_token_count accounts for candidates + thoughts exactly.
    if meta.total_token_count is None or meta.total_token_count != meta.candidates_token_count + thoughts:
      return None
    prompt = 0
  else:
    prompt = meta.prompt_token_count
  cached = meta.cached_content_token_count or 0
  image = by_modality(meta.prompt_tokens_details, "IMAGE") - by_modality(meta.cache_tokens_details, "IMAGE")
  text = prompt - cached - image
  out_text = by_modality(meta.candidates_tokens_details, "TEXT")
  out_image = by_modality(meta.candidates_tokens_details, "IMAGE")
  # The output breakdown must account for every candidate token (reasoning is counted apart).
  if (cached and not meta.cache_tokens_details) or image < 0 or text < 0 \
      or out_text + out_image != meta.candidates_token_count:
    return None  # the breakdown does not add up, so no figure would be the bill
  # Every counted token must be accounted for: a total above prompt, candidates and reasoning
  # means a count is missing (say, the reasoning tokens), and pricing the rest would understate.
  accounted = prompt + meta.candidates_token_count + thoughts
  if meta.total_token_count is not None and meta.total_token_count != accounted:
    return None  # the breakdown does not add up, so no figure would be the bill
  return Usage(
    input_text=text, input_image=image, input_cached=cached,
    output_text=out_text + thoughts,
    output_image=out_image,
    endpoint=endpoint,
  )


def _model_text(answer: list[str], thoughts: list[str]) -> ModelText | None:
  """Join collected text parts the way the SDK's `response.text` does; None when both are empty."""
  text = "".join(answer).strip() or None
  thought = "".join(thoughts).strip() or None
  return ModelText(text=text, thoughts=thought) if text or thought else None


def _merge(first: ModelText | None, extra: ModelText | None) -> ModelText | None:
  """Append text that came after an image to the text that came before it."""
  if extra is None:
    return first
  if first is None:
    return extra
  def join(a: str | None, b: str | None) -> str | None:
    return "\n\n".join(s for s in (a, b) if s) or None
  return ModelText(text=join(first.text, extra.text), thoughts=join(first.thoughts, extra.thoughts))


def split_parts(parts: list | None) -> tuple[list[tuple[Any, ModelText | None]], ModelText | None]:
  """Pair each final image part with the text that came before it.

  Returns ([(image_part, text_before_it)], text_after_the_last_image). Thought parts
  (`part.thought`) go to `thoughts`, the rest to `text`. Interim thought images are not
  outputs, so they are skipped.
  """
  images: list[tuple[Any, ModelText | None]] = []
  answer: list[str] = []
  thoughts: list[str] = []
  for part in parts or []:
    is_thought = getattr(part, "thought", None) is True
    if part.inline_data is not None:
      if not is_thought:
        images.append((part, _model_text(answer, thoughts)))
        answer, thoughts = [], []
    elif part.text:
      (thoughts if is_thought else answer).append(part.text)
  return images, _model_text(answer, thoughts)


def _print_answer(text: ModelText | None) -> None:
  if text is not None and text.text:
    print(f"[genimg/google] model said: {text.text}")


def _stable_id(model_id: str) -> str:
  """Saved metadata may still carry a retired `-preview` id; price and size it like the GA id."""
  return model_id[: -len("-preview")] if model_id.endswith("-preview") else model_id


_FORMAT_MIME = {
  "PNG": "image/png",
  "JPEG": "image/jpeg",
  "WEBP": "image/webp",
  "GIF": "image/gif",
}


def _image_part_from_path(path: Path) -> types.Part:
  """Read an input image and label its Part with its actual encoded MIME type, not just filename."""
  raw = path.read_bytes()
  mime: str | None = None
  try:
    with Image.open(io.BytesIO(raw)) as img:
      mime = _FORMAT_MIME.get((img.format or "").upper())
  except (OSError, ValueError):
    pass
  if not mime:
    mime = mimetypes.guess_type(str(path))[0] or "image/png"
  return types.Part.from_bytes(data=raw, mime_type=mime)


def _encode_mask_pair(base_path: Path, mask_path: Path) -> tuple[bytes, bytes]:
  """Validate matching EXIF-oriented dimensions and encode base (opaque RGB PNG) + mask (lossless L PNG)."""
  with Image.open(base_path) as raw_base:
    base = ImageOps.exif_transpose(raw_base)
    bw, bh = base.size
    if bw * bh > _MASK_MAX_PIXELS:
      raise RuntimeError(
        f"binary mask editing caps at ~2K (~4.2 MP), but {base_path.name} is {bw}x{bh} ({bw * bh:,} px)."
      )
    base_buf = io.BytesIO()
    base.convert("RGB").save(base_buf, format="PNG")
  with Image.open(mask_path) as raw_mask:
    mask = ImageOps.exif_transpose(raw_mask)
    mw, mh = mask.size
    if (mw, mh) != (bw, bh):
      raise RuntimeError(
        f"--mask dimensions ({mw}x{mh}) must match --input ({bw}x{bh}) after EXIF orientation."
      )
    mask_buf = io.BytesIO()
    mask.convert("L").save(mask_buf, format="PNG")
  return base_buf.getvalue(), mask_buf.getvalue()


def needs_two_step_8k_one(path: Path) -> bool:
  """True when one input is below Nano Banana 3's direct 8K upscale floor (~2.1 MP or 4096px long edge)."""
  with Image.open(path) as raw:
    w, h = ImageOps.exif_transpose(raw).size
  return w * h < _UPSCALE_8K_MIN_PIXELS and max(w, h) < _UPSCALE_8K_MIN_LONG_EDGE


def needs_two_step_8k(paths: list[Path]) -> bool:
  """True when any input is below Nano Banana 3's direct 8K upscale floor (~2.1 MP or 4096px long edge)."""
  return any(needs_two_step_8k_one(p) for p in paths)


def count_two_step_8k(paths: list[Path]) -> int:
  """Count how many inputs require an intermediate 2K pass before 8K upsampling."""
  return sum(1 for p in paths if needs_two_step_8k_one(p))


def _write_inline_part(part: Any, target: Path) -> Path:
  """Save one Gemini inline_data part cleanly, preserving SVG XML and lossless RGBA PNG bytes."""
  target.parent.mkdir(parents=True, exist_ok=True)
  inline = part.inline_data
  mime = (getattr(inline, "mime_type", None) or "").lower()
  raw = getattr(inline, "data", None)
  if mime == "image/svg+xml" and isinstance(raw, (bytes, bytearray)):
    target.write_bytes(bytes(raw))
    return target
  expected_ext = _MIME_EXT.get(mime)
  if isinstance(raw, (bytes, bytearray)) and expected_ext and target.suffix.lower() == expected_ext:
    # Writing raw PNG/JPEG/WebP bytes keeps RGBA alpha and C2PA chunks untouched.
    target.write_bytes(bytes(raw))
    return target
  part.as_image().save(target)
  return target


class GeminiImageGen(IImageGen):
  def __init__(self, region: str = "global", project: str | None = None,
               profile: AuthProfile | None = None):
    self.region = region
    self.project = project
    self.profile = profile

  def _client(self, region: str | None = None, project: str | None = None):
    return get_client(region=region or self.region, project=project or self.project, profile=self.profile)

  def generate(self, req: GenerateRequest) -> GenerateResult:
    """Use template parallelism, or one Gemini call on explicit --mode batch."""
    caps = GoogleProvider().capabilities(req.model)
    if req.mask is not None and not caps.mask_edit:
      raise RuntimeError(f"{req.model} does not support binary mask editing (--mask). Use gdm:nb3.")
    if req.transparent and not caps.transparent:
      raise RuntimeError(f"{req.model} does not support --transparent. Use gdm:nb3.")
    if req.task == "svg_layering" and not caps.svg_layering:
      raise RuntimeError(f"{req.model} does not support editable SVG layering (--svg). Use gdm:nb3.")
    if req.task == "upscale" and not caps.upscale_resolutions:
      raise RuntimeError(f"{req.model} does not support direct upscaling. Use gdm:nb3.")
    if req.task == "upscale" and (req.n != 1 or req.mode == "batch"):
      raise RuntimeError("direct upscaling requires n=1 (pass multiple files as inputs, not -n).")
    if req.mode == "batch" and (req.task == "svg_layering" or req.mask is not None):
      raise RuntimeError("--mode batch is not supported with --svg or --mask; use the default parallel mode.")
    if req.resolution and parse_custom_size(req.resolution) is not None and not caps.custom_size:
      raise RuntimeError(f"{req.model} does not support custom WIDTHxHEIGHT resolution. Use gdm:nb3.")
    try:
      return super().generate(req)
    except ClientError as e:
      raise self._friendly(e, req) from e

  @staticmethod
  def _config(req: GenerateRequest, *, vertex: bool = True) -> types.GenerateContentConfig:
    image_kwargs: dict[str, Any] = {}
    if req.task == "upscale":
      image_kwargs["task"] = types.ImageTask.UPSCALE
      image_kwargs["image_size"] = req.resolution or "2K"
      if req.transparent:
        image_kwargs["background"] = "TRANSPARENT"
        if vertex:
          # Developer API (direct) rejects image_output_options and returns PNG natively
          # when background=TRANSPARENT with an unset output format.
          image_kwargs["image_output_options"] = types.ImageConfigImageOutputOptions(mime_type="image/png")
      http_options = (types.HttpOptions(timeout=_LONG_CALL_TIMEOUT_MS)
                      if image_kwargs["image_size"] == "8K" else None)
      return types.GenerateContentConfig(
        response_modalities=["IMAGE"],
        image_config=types.ImageConfig(**image_kwargs),
        http_options=http_options,
      )
    if req.task == "svg_layering":
      image_kwargs["task"] = types.ImageTask.SVG_LAYERING
    # Binary mask outputs always match BASE_IMAGE dimensions; omitting image_size and
    # aspect_ratio prevents accidental 400s from saved defaults.
    if req.mask is None:
      if req.aspect_ratio:
        image_kwargs["aspect_ratio"] = req.aspect_ratio
      if req.resolution:
        image_kwargs["image_size"] = req.resolution
    if req.transparent:
      image_kwargs["background"] = "TRANSPARENT"
      if vertex:
        image_kwargs["image_output_options"] = types.ImageConfigImageOutputOptions(mime_type="image/png")
    thinking_kwargs: dict[str, Any] = {}
    if req.thinking_level:
      thinking_kwargs["thinking_level"] = req.thinking_level
    if req.include_thoughts:
      thinking_kwargs["include_thoughts"] = True
    http_options = (types.HttpOptions(timeout=_LONG_CALL_TIMEOUT_MS)
                    if req.task == "svg_layering" or req.resolution == "8K" else None)
    return types.GenerateContentConfig(
      response_modalities=["TEXT", "IMAGE"],
      image_config=types.ImageConfig(**image_kwargs) if image_kwargs else None,
      thinking_config=types.ThinkingConfig(**thinking_kwargs) if thinking_kwargs else None,
      http_options=http_options,
    )

  @staticmethod
  def _contents(head: str, req: GenerateRequest) -> list:
    if req.mask is not None:
      if req.input is None:
        raise RuntimeError("--mask requires --input (-i) specifying the base image.")
      base_bytes, mask_bytes = _encode_mask_pair(req.input, req.mask)
      contents: list = []
      for idx, (before, after) in enumerate(req.examples, 1):
        contents.extend([f"Example {idx} input:", Image.open(before),
                         f"Example {idx} output:", Image.open(after)])
      contents.extend([
        types.Part(
          inline_data=types.Blob(data=base_bytes, mime_type="image/png"),
          image_metadata=types.ImageMetadata(reference_type=types.ImageReferenceType.BASE_IMAGE),
        ),
        types.Part(
          inline_data=types.Blob(data=mask_bytes, mime_type="image/png"),
          image_metadata=types.ImageMetadata(reference_type=types.ImageReferenceType.MASK),
        ),
      ])
      for ref in req.refs:
        contents.append(Image.open(ref))
      contents.append(head)
      return contents
    if req.examples:
      # Visual in-context learning (separate-files framing): interleave explicit role labels
      # around each (before, after) pair and query image rather than packing into a grid.
      contents = []
      for idx, (before, after) in enumerate(req.examples, 1):
        contents.extend([f"Example {idx} input:", Image.open(before),
                         f"Example {idx} output:", Image.open(after)])
      if req.input:
        contents.extend(["Query input:", Image.open(req.input)])
      for ref in req.refs:
        contents.append(Image.open(ref))
      contents.append(head)
      return contents
    contents = [head]
    for ref in req.refs:
      contents.append(Image.open(ref))
    if req.input:
      contents.append(Image.open(req.input))
    return contents

  def _upscale(self, req: GenerateRequest) -> tuple[list[Path], list[Usage | None]]:
    """Direct upsampling (task=UPSCALE) for 1..14 inputs; auto-chains 2K → 8K only for sub-2K inputs."""
    inputs = ([req.input] if req.input else []) + list(req.refs)
    if not inputs:
      raise RuntimeError("upscale requires at least one input image.")
    client = self._client(req.region, req.project)
    vertex = bool(getattr(client, "vertexai", False))
    ep = endpoint_of(client)
    usages: list[Usage | None] = []

    def call_parts(parts: list[types.Part], target_req: GenerateRequest) -> list[Any]:
      resp = self._call_with_retry(client, target_req.model, parts, self._config(target_req, vertex=vertex))
      media = [p for p in (resp.parts or []) if p.inline_data is not None]
      if len(media) < len(parts):
        raise RuntimeError(f"Upscale returned {len(media)}/{len(parts)} image(s).")
      usages.append(usage_from(resp, ep))
      return media

    reserved = input_paths_set(req)
    final_outs = [avoid_input_collision(self.numbered_path(req.output, j, len(inputs)), reserved)
                  for j in range(len(inputs))]
    step_parts = [_image_part_from_path(p) for p in inputs]
    if req.resolution == "8K":
      small_indices = [j for j, p in enumerate(inputs) if needs_two_step_8k_one(p)]
      if small_indices:
        step1_req = req.model_copy(update={"resolution": "2K"})
        mid_media = call_parts([step_parts[j] for j in small_indices], step1_req)
        # Preserve original order and exact returned bytes + MIME type (e.g. image/jpeg or image/png)
        # without re-guessing MIME from a filename extension.
        for j, part in zip(small_indices, mid_media):
          inline = part.inline_data
          mime = (getattr(inline, "mime_type", None) or "image/png").lower()
          raw = getattr(inline, "data", None)
          if not isinstance(raw, (bytes, bytearray)):
            buf = io.BytesIO()
            part.as_image().save(buf, format="PNG")
            raw, mime = buf.getvalue(), "image/png"
          step_parts[j] = types.Part.from_bytes(data=bytes(raw), mime_type=mime)

    final_media = call_parts(step_parts, req)
    saved = [_write_inline_part(final_media[j], final_outs[j]) for j in range(len(inputs))]
    return saved, usages

  def _generate_single_image(
    self, req: GenerateRequest, i: int,
  ) -> tuple[Path | list[Path], Usage | list[Usage | None] | None, ModelText | None]:
    if req.task == "upscale":
      saved, usages = self._upscale(req)
      return saved, usages, None
    client = self._client(req.region, req.project)
    vertex = bool(getattr(client, "vertexai", False))
    resp = self._call_with_retry(client, req.model, self._contents(req.prompt, req), self._config(req, vertex=vertex))
    out = self.numbered_path(req.output, i, req.n)
    out.parent.mkdir(parents=True, exist_ok=True)
    usage = usage_from(resp, endpoint_of(client))

    images, trailing = split_parts(resp.parts)
    # One request, one logical generation: merge all text/thought parts beside the image(s).
    text = None
    for _, before in images:
      text = _merge(text, before)
    text = _merge(text, trailing)
    _print_answer(text)
    media_parts = [part for part, _ in images]
    if not media_parts:
      raise RuntimeError("No image returned. Likely a safety filter — rephrase the prompt.")

    reserved = input_paths_set(req)

    if req.task == "svg_layering":
      svg_parts = [p for p in media_parts if (p.inline_data.mime_type or "").lower() == "image/svg+xml"]
      raster_parts = [p for p in media_parts if p not in svg_parts]
      saved: list[Path] = []
      if len(svg_parts) == 1:
        target = avoid_input_collision(out.with_suffix(".svg"), reserved)
        saved.append(_write_inline_part(svg_parts[0], target))
      elif len(svg_parts) > 1:
        for j, part in enumerate(svg_parts):
          target = avoid_input_collision(out.with_name(f"{out.stem}_layer{j}.svg"), reserved)
          saved.append(_write_inline_part(part, target))
      else:
        print("[genimg/google] warning: SVG part omitted by model; saving composite PNG preview only.")
      for j, part in enumerate(raster_parts):
        mime = (part.inline_data.mime_type or "").lower()
        ext = _MIME_EXT.get(mime, ".png")
        base_prev = out.with_name(f"{out.stem}_preview{ext}" if len(raster_parts) == 1 else f"{out.stem}_preview_{j}{ext}")
        saved.append(_write_inline_part(part, avoid_input_collision(base_prev, reserved)))
      return saved, usage, text

    if len(media_parts) == 1:
      return _write_inline_part(media_parts[0], self.safe_output_path(req, i)), usage, text

    # Multi-layer output (e.g. background + transparent foreground layers in one call).
    paths: list[Path] = []
    for j, part in enumerate(media_parts):
      mime = (part.inline_data.mime_type or "").lower()
      ext = _MIME_EXT.get(mime, out.suffix or ".png")
      layer_path = avoid_input_collision(out.with_name(f"{out.stem}_layer{j}{ext}"), reserved)
      paths.append(_write_inline_part(part, layer_path))
    return paths, usage, text

  def _generate_batch(self, req: GenerateRequest) -> tuple[list[Path], Usage | None, list[ModelText | None]]:
    """--mode batch on Gemini: ONE generate_content call asked to emit all n images.
    Unlike OpenAI n>1 (independent samples of one prompt), the model sees the
    whole batch, so with req.diverse it can deliberately differentiate the takes.
    Multi-image output is prompt-instructed, i.e. best-effort: partial results are
    kept with a warning rather than discarded."""
    client = self._client(req.region, req.project)
    vertex = bool(getattr(client, "vertexai", False))
    header = f"Generate exactly {req.n} separate images"
    if req.diverse:
      header += (", each a deliberately different interpretation — vary style, "
                 "composition, palette, and mood; no two alike")
    resp = self._call_with_retry(client, req.model, self._contents(f"{header}: {req.prompt}", req),
                                 self._config(req, vertex=vertex))
    images, trailing = split_parts(resp.parts)
    if not images:
      _print_answer(trailing)
      raise RuntimeError("No image returned. Likely a safety filter — rephrase the prompt.")
    # Images past n are not saved; their text, and the text after the last image, stay
    # with the last saved image so nothing the model said is dropped.
    kept, extra = images[:req.n], images[req.n:]
    texts = [text for _, text in kept]
    for _, more in extra:
      texts[-1] = _merge(texts[-1], more)
    texts[-1] = _merge(texts[-1], trailing)
    outs = self.safe_numbered_paths(req)
    paths: list[Path] = []
    for part, _ in kept:
      paths.append(_write_inline_part(part, outs[len(paths)]))
    for text in texts:
      _print_answer(text)
    if len(paths) < req.n:
      print(f"[genimg/google] batch returned {len(paths)}/{req.n} images "
            f"(multi-image output is model-discretionary; --mode parallel guarantees n)")
    return paths, usage_from(resp, endpoint_of(client)), texts

  def probe(self, model: str, region: str | None = None) -> ProbeResult:
    try:
      client = self._client(region)
      client.models.generate_content(
        model=model, contents=["test"],
        config=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
      )
      return ProbeResult(model=model, status="working")
    except ClientError as e:
      code = getattr(e, "code", None)
      if code in (404, 403):
        return ProbeResult(model=model, status=str(code), detail=str(e)[:200])
      return ProbeResult(model=model, status="error", detail=f"{code}: {str(e)[:200]}")
    except ServerError as e:
      return ProbeResult(model=model, status="error", detail=str(e)[:200])
    except Exception as e:
      return ProbeResult(model=model, status="error", detail=f"{type(e).__name__}: {str(e)[:200]}")

  @staticmethod
  def _call_with_retry(client, model, contents, config, max_retries: int = 5):
    for attempt in range(max_retries):
      try:
        return client.models.generate_content(model=model, contents=contents, config=config)
      except ClientError as e:
        if getattr(e, "code", None) == 429 and attempt < max_retries - 1:
          wait = 2 ** attempt * 5
          print(f"[genimg/google] rate-limited, retrying in {wait}s ({attempt + 1}/{max_retries})")
          time.sleep(wait)
        else:
          raise

  @staticmethod
  def _friendly(e: ClientError, req: GenerateRequest) -> RuntimeError:
    code = getattr(e, "code", None)
    if code == 404:
      return RuntimeError(
        f"model {req.model!r} not available on Vertex region {req.region!r}. "
        f"Hint: `genimg models` — check status, try a different region or alias."
      )
    if code == 403:
      return RuntimeError(
        f"Vertex permission denied for {req.model!r}. "
        f"Check the service account's access. Run `genimg auth`."
      )
    return RuntimeError(f"Vertex error {code}: {str(e)[:200]}")


class GoogleProvider(Provider):
  name = "google"
  label = "Google · Gemini"
  alias_prefix = "gdm"
  auth_modes = auth_google.MODES
  flags = frozenset({"thinking", "thoughts", "region", "project"})
  listing_is_exhaustive = False  # Vertex models.list() omits Model Garden publisher models
  order = 10

  def capabilities(self, model_id: str) -> Capabilities:
    mid = _stable_id(model_id)
    # Nano Banana 3 and 2.1: https://docs.cloud.google.com/gemini/platform/models/guides/gemini-nano-banana-3
    # ("Supported thinking levels: MINIMAL, MEDIUM, HIGH (Default: MEDIUM)", read 2026-12-09).
    if mid.startswith("gemini-nano-banana-3"):
      return Capabilities(
        resolutions=frozenset({"1K", "2K", "4K", "8K"}), aspect_ratios=ALL_ASPECTS,
        thinking_levels=("minimal", "medium", "high"), batch=True,
        custom_size=True, transparent=True, mask_edit=True, svg_layering=True,
        upscale_resolutions=frozenset({"2K", "4K", "8K"}),
      )
    if mid.startswith("gemini-nano-banana-2.1"):
      return Capabilities(resolutions=frozenset({"1K", "2K", "4K"}), aspect_ratios=ALL_ASPECTS,
                          thinking_levels=("minimal", "medium", "high"), batch=True)
    if mid.startswith("gemini-3.1-flash-lite-image"):
      # Thinking levels: https://ai.google.dev/gemini-api/docs/models/gemini-3.1-flash-lite-image
      # ("Thinking: Supported (minimal and high)", read 2026-09-25).
      return Capabilities(resolutions=frozenset({"1K"}), aspect_ratios=ALL_ASPECTS,
                          thinking_levels=("minimal", "high"), batch=True)
    if mid.startswith("gemini-3.1-flash-image"):
      return Capabilities(resolutions=frozenset({"512", "1K", "2K", "4K"}), aspect_ratios=ALL_ASPECTS,
                          thinking_levels=("minimal", "high"), batch=True)
    if mid.startswith("gemini-3-pro-image"):
      return Capabilities(resolutions=frozenset({"1K", "2K", "4K"}), aspect_ratios=_GEMINI_ASPECTS, batch=True)
    # Any other (inferred) Gemini Image id: provider default size, classic aspect set.
    return Capabilities(resolutions=frozenset(), aspect_ratios=_GEMINI_ASPECTS, batch=True)

  def infer_model(self, model_id: str):
    from ..registry import ModelSpec
    mid = model_id.lower()
    if mid.startswith("gemini-") and ("image" in mid or mid.startswith("gemini-nano-banana-")):
      return ModelSpec("google", model_id, region="global", quality_rank=0)
    return None

  def price(self, model_id: str, quality: str | None = None, resolution: str | None = None,
            aspect: str | None = None) -> float | None:
    table = _PER_IMAGE.get(_stable_id(model_id))
    if not table:
      return None
    parsed = parse_custom_size(resolution)
    if parsed is not None:
      tier = "1K" if parsed[0] * parsed[1] <= 1_048_576 else "2K"
      return table.get(tier, table[None])
    return table.get(resolution, table[None])

  def price_usage(self, model_id: str, usage: Usage, region: str | None = None) -> float | None:
    rates = _USAGE_USD_PER_M.get(_stable_id(model_id), {})
    # The endpoint the response came from decides the tier; `region` is only a fallback for
    # usage built without one (a library caller).
    if usage.endpoint is not None:
      regional = usage.endpoint.startswith("vertex:") and usage.endpoint != "vertex:global"
    else:
      regional = (region or "global") != "global"
    tier = rates.get("non-global" if regional else "global")
    return None if tier is None else usd_for_usage(usage, tier)

  def make(self, profile: AuthProfile | None = None, **kw: Any) -> IImageGen:
    return GeminiImageGen(profile=profile, **kw)

  def probe_listed(self, entries, profile: AuthProfile | None = None) -> dict[str, ProbeResult]:
    """One models.list() per region cohort. On Vertex, models.list() may enumerate only the
    project's own/tuned models, not the Model Garden catalog, so "missing" is unconfirmed,
    not absent."""
    by_region: dict[str, list] = {}
    for alias, spec in entries:
      by_region.setdefault(spec.region or "global", []).append((alias, spec))

    def one(region: str, cohort: list) -> dict[str, ProbeResult]:
      # Credentials that are missing, unloadable, rejected or unrefreshable are "auth" rows,
      # which are never cached: the SDK loads Vertex credentials lazily, so they can fail
      # during the listing as well as while the client is built.
      try:
        client = get_client(region=region, profile=profile)
      except (RuntimeError, GoogleAuthError) as e:
        return error_results(cohort, "auth", str(e))
      except Exception as e:  # the SDK client itself failed: this provider's rows only
        return error_results(cohort, "error", f"{type(e).__name__}: {e}")
      try:
        return results_from_model_ids(cohort, listed_model_ids(client.models.list()))
      except GoogleAuthError as e:
        return error_results(cohort, "auth", f"{type(e).__name__}: {e}")
      except ClientError as e:
        code = getattr(e, "code", None)
        if code == 401 or "API_KEY_INVALID" in str(e):
          return error_results(cohort, "auth", f"{code}: {str(e)}")
        return error_results(cohort, str(code) if code in (403, 404) else "error", f"{code}: {str(e)}")
      except ServerError as e:
        return error_results(cohort, "error", str(e))
      except Exception as e:
        return error_results(cohort, "error", f"{type(e).__name__}: {e}")

    out: dict[str, ProbeResult] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(by_region))) as ex:
      for result in ex.map(lambda kv: one(*kv), by_region.items()):
        out.update(result)
    return out

  def probe_default(self) -> tuple[str, str | None]:
    return "gemini-3.1-flash-image", "global"
