"""Google Gemini Image provider."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from google.auth.exceptions import GoogleAuthError
from google.genai import types
from google.genai.errors import ClientError, ServerError
from PIL import Image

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
)
from .base import ALL_ASPECTS, Capabilities, Provider, usd_for_usage
from .listing import error_results, listed_model_ids, results_from_model_ids

_GEMINI_ASPECTS = frozenset({"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"})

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
  if meta.prompt_token_count is None or meta.tool_use_prompt_token_count:
    return None
  prompt = meta.prompt_token_count
  cached = meta.cached_content_token_count or 0
  image = by_modality(meta.prompt_tokens_details, "IMAGE") - by_modality(meta.cache_tokens_details, "IMAGE")
  text = prompt - cached - image
  out_text = by_modality(meta.candidates_tokens_details, "TEXT")
  out_image = by_modality(meta.candidates_tokens_details, "IMAGE")
  # The output breakdown must account for every candidate token (reasoning is counted apart).
  if (cached and not meta.cache_tokens_details) or image < 0 or text < 0 \
      or meta.candidates_token_count is None or out_text + out_image != meta.candidates_token_count:
    return None  # the breakdown does not add up, so no figure would be the bill
  # Every counted token must be accounted for: a total above prompt, candidates and reasoning
  # means a count is missing (say, the reasoning tokens), and pricing the rest would understate.
  accounted = prompt + meta.candidates_token_count + (meta.thoughts_token_count or 0)
  if meta.total_token_count is not None and meta.total_token_count != accounted:
    return None  # the breakdown does not add up, so no figure would be the bill
  return Usage(
    input_text=text, input_image=image, input_cached=cached,
    output_text=out_text + (meta.thoughts_token_count or 0),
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


class GeminiImageGen(IImageGen):
  def __init__(self, region: str = "global", project: str | None = None,
               profile: AuthProfile | None = None):
    self.region = region
    self.project = project
    self.profile = profile

  def _client(self, region: str | None = None):
    return get_client(region=region or self.region, project=self.project, profile=self.profile)

  def generate(self, req: GenerateRequest) -> GenerateResult:
    """Use template parallelism, or one Gemini call on explicit --mode batch."""
    try:
      return super().generate(req)
    except ClientError as e:
      raise self._friendly(e, req) from e

  @staticmethod
  def _config(req: GenerateRequest) -> types.GenerateContentConfig:
    image_kwargs = {}
    if req.aspect_ratio:
      image_kwargs["aspect_ratio"] = req.aspect_ratio
    if req.resolution:
      image_kwargs["image_size"] = req.resolution
    thinking_kwargs: dict[str, Any] = {}
    if req.thinking_level:
      thinking_kwargs["thinking_level"] = req.thinking_level
    if req.include_thoughts:
      thinking_kwargs["include_thoughts"] = True
    return types.GenerateContentConfig(
      response_modalities=["TEXT", "IMAGE"],
      image_config=types.ImageConfig(**image_kwargs) if image_kwargs else None,
      thinking_config=types.ThinkingConfig(**thinking_kwargs) if thinking_kwargs else None,
    )

  @staticmethod
  def _contents(head: str, req: GenerateRequest) -> list:
    contents: list = [head]
    for ref in req.refs:
      contents.append(Image.open(ref))
    if req.input:
      contents.append(Image.open(req.input))
    return contents

  def _generate_single_image(self, req: GenerateRequest, i: int) -> tuple[Path, Usage | None, ModelText | None]:
    client = self._client(req.region)
    resp = self._call_with_retry(client, req.model, self._contents(req.prompt, req), self._config(req))
    out = self.numbered_path(req.output, i, req.n)
    out.parent.mkdir(parents=True, exist_ok=True)
    images, trailing = split_parts(resp.parts)
    # One request, one output: every text part of the response belongs to it.
    text = None
    for _, before in images:
      text = _merge(text, before)
    text = _merge(text, trailing)
    _print_answer(text)
    if not images:
      raise RuntimeError("No image returned. Likely a safety filter — rephrase the prompt.")
    images[0][0].as_image().save(out)
    return out, usage_from(resp, endpoint_of(client)), text

  def _generate_batch(self, req: GenerateRequest) -> tuple[list[Path], Usage | None, list[ModelText | None]]:
    """--mode batch on Gemini: ONE generate_content call asked to emit all n images.
    Unlike OpenAI n>1 (independent samples of one prompt), the model sees the
    whole batch, so with req.diverse it can deliberately differentiate the takes.
    Multi-image output is prompt-instructed, i.e. best-effort: partial results are
    kept with a warning rather than discarded."""
    client = self._client(req.region)
    header = f"Generate exactly {req.n} separate images"
    if req.diverse:
      header += (", each a deliberately different interpretation — vary style, "
                 "composition, palette, and mood; no two alike")
    resp = self._call_with_retry(client, req.model, self._contents(f"{header}: {req.prompt}", req),
                                 self._config(req))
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
    paths: list[Path] = []
    for part, _ in kept:
      out = self.numbered_path(req.output, len(paths), req.n)
      out.parent.mkdir(parents=True, exist_ok=True)
      part.as_image().save(out)
      paths.append(out)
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
      return Capabilities(resolutions=frozenset({"1K", "2K", "4K", "8K"}), aspect_ratios=ALL_ASPECTS,
                          thinking_levels=("minimal", "medium", "high"), batch=True)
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
