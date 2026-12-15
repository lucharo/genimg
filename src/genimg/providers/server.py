"""Self-hosted OpenAI-compatible image server provider (e.g. stable-diffusion.cpp's sd-server).

Speaks the standard `/v1/images/generations`, `/v1/images/edits` and `/v1/models` endpoints
against a user-configured `[profiles.NAME]` table in config.toml. No API billing; sizes map
to multiples of 16 within sd-server's supported bounds (256..8192 per side, <= 4096x4096 area).
"""
from __future__ import annotations

import base64
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from openai import (
  APIConnectionError,
  APIStatusError,
  APITimeoutError,
  AuthenticationError,
  NotFoundError,
)

from .. import config as _cfg
from ..auth import server as auth_server
from ..auth.base import AuthProfile, profile_from_table
from ..auth.server import (
  ALIAS_PREFIX,
  DISCOVERY_TIMEOUT_SECONDS,
  PROVIDER_LABEL,
  PROVIDER_NAME,
  SETTING_KEY_ENV,
  SETTING_TIMEOUT,
  ServerAuth,
  get_client,
)
from ..interfaces import GenerateRequest, IImageGen, ProbeResult, Usage, write_image
from .base import ALL_ASPECTS, Capabilities, Provider, parse_custom_size
from .openai import api_error_detail, usage_from

# stable-diffusion.cpp's sd-server accepts any WxH in multiples of 16 from 256 to 8192 per side,
# up to 4096x4096 in total pixel area.
SERVER_MIN_EDGE = 256
SERVER_MAX_EDGE = 8192
SERVER_MAX_AREA = 4096 * 4096
SERVER_EDGE_STEP = 16

_RES_LONG_EDGE: dict[str, int] = {
  "512": 512,
  "1K": 1024,
  "2K": 2048,
  "4K": 4096,
}

_INPUT_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def server_custom_size_error(width: int, height: int) -> str | None:
  """Return an error message if WxH is outside self-hosted server size rules, else None."""
  if width < SERVER_MIN_EDGE or height < SERVER_MIN_EDGE:
    return f"size {width}x{height} is too small for {PROVIDER_LABEL} (minimum side is {SERVER_MIN_EDGE}px)."
  if width > SERVER_MAX_EDGE or height > SERVER_MAX_EDGE:
    return f"size {width}x{height} exceeds the {SERVER_MAX_EDGE}px maximum side."
  if width % SERVER_EDGE_STEP != 0 or height % SERVER_EDGE_STEP != 0:
    return f"size {width}x{height} must use multiples of {SERVER_EDGE_STEP}."
  area = width * height
  if area > SERVER_MAX_AREA:
    return (f"size {width}x{height} ({area:,} px) exceeds the 4096x4096 "
            f"({SERVER_MAX_AREA:,} px) area limit.")
  return None


def _round_step(value: float, step: int = SERVER_EDGE_STEP) -> int:
  return int(round(value / step)) * step


def _build_size_map() -> dict[tuple[str, str], str]:
  """Map (resolution, aspect) → 'WxH' in multiples of 16 within server bounds."""
  table: dict[tuple[str, str], str] = {}
  for res, long_edge in _RES_LONG_EDGE.items():
    for aspect in sorted(ALL_ASPECTS):
      aw_s, _, ah_s = aspect.partition(":")
      aw, ah = int(aw_s), int(ah_s)
      if aw >= ah:
        w = long_edge
        h = _round_step(long_edge * ah / aw)
      else:
        h = long_edge
        w = _round_step(long_edge * aw / ah)
      if server_custom_size_error(w, h) is None:
        table[(res, aspect)] = f"{w}x{h}"
  return table


SIZE_MAP: dict[tuple[str, str], str] = _build_size_map()


def size_error(resolution: str | None, aspect_ratio: str | None, model_id: str = "") -> str:
  """Explain why a (resolution, aspect) pair is not supported on a self-hosted server."""
  res, ar = resolution or "1K", aspect_ratio or "1:1"
  if res not in _RES_LONG_EDGE:
    allowed = ", ".join(_RES_LONG_EDGE)
    return (f"{PROVIDER_LABEL}: resolution {res!r} is not supported (max area is 4096x4096). "
            f"Use one of {allowed}, or pass custom WxH in multiples of {SERVER_EDGE_STEP}.")
  if ar in ALL_ASPECTS:
    return (f"{PROVIDER_LABEL}: {res} + {ar} produces a side below {SERVER_MIN_EDGE}px. "
            "Use a higher --resolution (e.g. 2K) or a less extreme aspect ratio.")
  return f"{PROVIDER_LABEL}: unsupported ({res}, {ar}) size combo."


def _extract_model_ids(models: Any) -> list[str]:
  """Ordered, deduplicated model ids from `/v1/models`."""
  seen: set[str] = set()
  out: list[str] = []
  for item in models:
    mid = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
    if isinstance(mid, str) and mid and mid not in seen:
      seen.add(mid)
      out.append(mid)
  return out


def _normalized_origin(url: str) -> tuple[str, str, int] | None:
  """Return (scheme, lowercase host, effective port) for an http(s) URL, else None."""
  try:
    parsed = urlparse(url)
    port = parsed.port
  except ValueError:
    return None
  scheme = parsed.scheme.lower()
  host = (parsed.hostname or "").lower()
  if scheme not in ("http", "https") or not host:
    return None
  effective_port = port if port is not None else (443 if scheme == "https" else 80)
  return scheme, host, effective_port


class ServerImageGen(IImageGen):
  # Self-hosted GPU/Mac servers typically process one image at a time; sending n concurrent
  # requests queues them behind each other so later variants can exceed `timeout_seconds`
  # while waiting on earlier ones. Run variants sequentially so each gets the full timeout.
  max_parallel = 1

  def __init__(self, profile: AuthProfile | None = None):
    self.profile = profile

  def _resolve_profile(self) -> ServerAuth:
    if self.profile is not None:
      if isinstance(self.profile, ServerAuth):
        return self.profile
      return self.profile  # type: ignore[return-value]
    from ..auth.resolve import resolve
    return resolve(PROVIDER_NAME)  # type: ignore[return-value]

  def _client(self, *, timeout_seconds: float | None = None):
    return get_client(profile=self.profile, timeout_seconds=timeout_seconds)

  def _size_for(self, req: GenerateRequest) -> str:
    parsed = parse_custom_size(req.resolution)
    if parsed is not None:
      if req.aspect_ratio is not None:
        raise RuntimeError(f"{PROVIDER_LABEL}: --aspect-ratio cannot be combined with custom WxH resolution.")
      err = server_custom_size_error(*parsed)
      if err:
        raise RuntimeError(err)
      return f"{parsed[0]}x{parsed[1]}"
    res = req.resolution or "1K"
    ar = req.aspect_ratio or "1:1"
    size = SIZE_MAP.get((res, ar))
    if size is None:
      raise RuntimeError(size_error(res, ar, req.model))
    return size

  def _request(self, req: GenerateRequest, *, n: int = 1):
    if req.mask is not None or req.transparent or req.task is not None:
      raise RuntimeError(f"{PROVIDER_LABEL} ({req.model}) does not support --mask, --transparent, --svg, or upscale.")
    if req.quality is not None:
      raise RuntimeError(f"--quality is not supported on provider {PROVIDER_NAME!r}; drop the flag.")
    if req.thinking_level is not None or req.include_thoughts:
      raise RuntimeError(f"--thinking/--thoughts are not supported on provider {PROVIDER_NAME!r}; drop the flag.")
    if req.region is not None or req.project is not None:
      raise RuntimeError(f"--region/--project are not supported on provider {PROVIDER_NAME!r}; drop the flag.")
    if req.mode == "batch":
      raise RuntimeError(f"{req.model} does not support --mode batch; use the default parallel mode.")

    size = self._size_for(req)
    profile = self._resolve_profile()
    per_image_timeout = (profile.timeout_seconds() if isinstance(profile, ServerAuth)
                         else auth_server.DEFAULT_TIMEOUT_SECONDS)
    # A single n-image request renders n images sequentially on one GPU, so scale the read
    # timeout by n while keeping the short connect timeout and no-retry policy.
    timeout_s = per_image_timeout * n
    endpoint = profile.url() if isinstance(profile, ServerAuth) else None
    client = self._client(timeout_seconds=timeout_s) if n > 1 else self._client()

    example_inputs: list[Path] = [p for pair in req.examples for p in pair]
    inputs: list[Path] = example_inputs + ([req.input] if req.input else []) + list(req.refs)
    prompt = req.prompt
    if req.examples:
      legend = [
        f"Images {2 * k + 1} and {2 * k + 2} are Example {k + 1} (input → output)."
        for k in range(len(req.examples))
      ]
      if req.input:
        legend.append(f"Image {len(example_inputs) + 1} is the query input to transform in the same way.")
      prompt = " ".join(legend) + "\n\n" + req.prompt

    try:
      if inputs:
        with ExitStack() as stack:
          handles = [stack.enter_context(open(p, "rb")) for p in inputs]
          return client.images.edit(
            model=req.model, image=handles, prompt=prompt,
            size=size, n=n,
          )
      return client.images.generate(
        model=req.model, prompt=prompt,
        size=size, n=n,
      )
    except NotFoundError as e:
      raise RuntimeError(
        f"model {req.model!r} not found on self-hosted server: {api_error_detail(e)}. "
        "Run `genimg models` to see what the server lists."
      ) from e
    except AuthenticationError as e:
      raise RuntimeError(
        f"Self-hosted server auth failed: {api_error_detail(e)}. "
        f"Check `{SETTING_KEY_ENV}` in your profile and run `genimg auth` to inspect."
      ) from e
    except APIStatusError as e:
      raise RuntimeError(f"Self-hosted server error {e.status_code}: {api_error_detail(e)}") from e
    except APITimeoutError as e:
      # By name: openai 3 raises httpx2's ConnectTimeout, openai 1 and 2 raise httpx's.
      if type(e.__cause__).__name__ == "ConnectTimeout":
        where = f" ({endpoint})" if endpoint else ""
        raise RuntimeError(f"Could not reach self-hosted server{where}: connection timed out.") from e
      raise RuntimeError(
        f"Self-hosted server sent no image within {timeout_s:.0f}s (no automatic retry). "
        f"Raise `{SETTING_TIMEOUT}` in your profile if the server needs longer."
      ) from e
    except APIConnectionError as e:
      where = f" ({endpoint})" if endpoint else ""
      raise RuntimeError(f"Could not reach self-hosted server{where}: {str(e)[:200]}") from e

  def _fetch_image_url(self, img_url: str, profile: ServerAuth | None) -> bytes:
    """Download an image returned by URL from an OpenAI-compatible server."""
    target_origin = _normalized_origin(img_url)
    if target_origin is None:
      raise RuntimeError(f"Self-hosted server returned an unsupported image URL: {img_url!r}.")

    headers: dict[str, str] = {}
    timeout_s = auth_server.DEFAULT_TIMEOUT_SECONDS
    if isinstance(profile, ServerAuth):
      timeout_s = profile.timeout_seconds()
      base_url = profile.url()
      key_var = profile.key_env()
      if base_url and key_var:
        token = os.getenv(key_var)
        # Forward the server key only to the same normalized origin, never to third-party hosts.
        if token and _normalized_origin(base_url) == target_origin:
          headers["Authorization"] = f"Bearer {token}"

    timeout = httpx.Timeout(timeout_s, connect=min(auth_server.CONNECT_TIMEOUT_SECONDS, timeout_s))
    try:
      # httpx strips Authorization on cross-origin redirects while following same-origin ones.
      resp = httpx.get(img_url, headers=headers, timeout=timeout, follow_redirects=True)
      resp.raise_for_status()
    except httpx.HTTPStatusError as e:
      raise RuntimeError(
        f"Self-hosted server image download failed ({e.response.status_code}): {img_url}"
      ) from e
    except httpx.HTTPError as e:
      raise RuntimeError(f"Could not download image from self-hosted server ({img_url}): {str(e)[:200]}") from e
    if not resp.content:
      raise RuntimeError(f"Self-hosted server returned an empty image body from {img_url}.")
    return resp.content

  def _write_response_item(self, item: Any, out: Path, req: GenerateRequest) -> Path:
    b64 = getattr(item, "b64_json", None) if item is not None else None
    img_url = getattr(item, "url", None) if item is not None else None
    if b64:
      raw = base64.b64decode(b64)
    elif isinstance(img_url, str) and img_url.strip():
      profile = self._resolve_profile()
      raw = self._fetch_image_url(img_url.strip(), profile if isinstance(profile, ServerAuth) else None)
    else:
      raise RuntimeError("Self-hosted server returned no image data (missing b64_json and url).")
    return write_image(raw, out, req)

  def generate(self, req: GenerateRequest):
    if req.mode == "batch":
      raise RuntimeError(f"{req.model} does not support --mode batch; use the default parallel mode.")
    if req.n > 1 and not req.prompt_variants:
      # When every take shares one prompt, send one n=N request so a server with a fixed seed
      # (such as sd-server) steps the seed per image instead of returning N identical copies.
      # Separate requests are kept only when prompts differ (-d / --deltas).
      from ..interfaces import GenerateResult
      resp = self._request(req, n=req.n)
      data = getattr(resp, "data", None) or []
      if not data:
        raise RuntimeError("Self-hosted server returned no image data (missing b64_json and url).")
      planned = self.safe_numbered_paths(req)
      written: list[Path] = []
      indices: list[int] = []
      errors: list[str] = []
      first_exc: Exception | None = None
      for i, item in enumerate(data[:req.n]):
        try:
          written.append(self._write_response_item(item, planned[i], req))
          indices.append(i)
        except Exception as e:  # noqa: BLE001 — keep surviving images on partial failure
          if first_exc is None:
            first_exc = e
          errors.append(f"#{i + 1}: {type(e).__name__}: {e}")
      if not written:
        raise first_exc or RuntimeError("Self-hosted server returned no image data (missing b64_json and url).")
      return GenerateResult(
        paths=written,
        model_used=req.model,
        usage=[usage_from(resp)],
        errors=errors,
        indices=indices if errors else None,
      )
    return super().generate(req)

  def _generate_single_image(self, req: GenerateRequest, i: int) -> tuple[Path, Usage | None]:
    out = self.safe_output_path(req, i)
    resp = self._request(req, n=1)
    data = getattr(resp, "data", None) or []
    item = data[0] if data else None
    return self._write_response_item(item, out, req), usage_from(resp)

  def probe(self, model: str, region: str | None = None) -> ProbeResult:
    endpoint: str | None = None
    try:
      profile = self._resolve_profile()
      if isinstance(profile, ServerAuth):
        endpoint = profile.url()
      client = self._client(timeout_seconds=DISCOVERY_TIMEOUT_SECONDS)
      ids = _extract_model_ids(client.models.list())
      detail = f"listed: {', '.join(ids[:3])}" if ids else "reachable (no models listed)"
      return ProbeResult(model=model, status="listed", detail=detail)
    except AuthenticationError as e:
      return ProbeResult(model=model, status="auth", detail=api_error_detail(e))
    except APIStatusError as e:
      status = "403" if e.status_code == 403 else ("404" if e.status_code == 404 else "error")
      return ProbeResult(model=model, status=status, detail=f"{e.status_code}: {api_error_detail(e)}")
    except (APIConnectionError, APITimeoutError, OSError) as e:
      where = f" {endpoint}" if endpoint else ""
      return ProbeResult(model=model, status="unreachable", detail=f"Could not reach{where}: {str(e)[:200]}")
    except RuntimeError as e:
      return ProbeResult(model=model, status="auth", detail=str(e)[:200])
    except Exception as e:
      return ProbeResult(model=model, status="error", detail=f"{type(e).__name__}: {str(e)[:200]}")


class ServerProvider(Provider):
  name = PROVIDER_NAME
  label = PROVIDER_LABEL
  alias_prefix = ALIAS_PREFIX
  auth_modes = auth_server.MODES
  flags = frozenset()
  billing = "self-hosted"
  dynamic_models = True
  order = 40

  def capabilities(self, model_id: str) -> Capabilities:
    return Capabilities(
      resolutions=frozenset(r for r, _ in SIZE_MAP),
      aspect_ratios=frozenset(a for _, a in SIZE_MAP),
      qualities=(),
      thinking_levels=(),
      batch=False,
      custom_size=True,
      input_exts=_INPUT_EXTS,
      sizes=dict(SIZE_MAP),
      default_resolution="1K",
      default_aspect="1:1",
      custom_size_validator=server_custom_size_error,
    )

  def infer_model(self, model_id: str):
    """Recognise `server:<name>` and send `<name>` verbatim as the server's `model` field."""
    from ..registry import ModelSpec
    prefix = f"{self.alias_prefix}:"
    if model_id.lower().startswith(prefix.lower()):
      remote = model_id[len(prefix):].strip()
      if remote:
        return ModelSpec(self.name, remote, region=None, quality_rank=0)
    return None

  def make(self, profile: AuthProfile | None = None, **kw: Any) -> IImageGen:
    return ServerImageGen(profile=profile)

  def probe_default(self) -> tuple[str, str | None]:
    return f"{self.alias_prefix}:sd-cpp-local", None

  def size_error(self, resolution: str | None, aspect: str | None, model_id: str = "") -> str:
    return size_error(resolution, aspect, model_id)

  def discover_models(
    self, cfg: dict[str, Any] | None = None,
  ) -> list[tuple[str, Any, ProbeResult, str | None]]:
    """Query `/v1/models` for every configured self-hosted server profile.

    An unreachable or misconfigured server becomes an `unreachable` / `auth` / `error` row
    rather than crashing `genimg models`.
    """
    from ..registry import ModelSpec

    tables = _cfg.profiles_for(self.name, cfg)
    if not tables:
      return []

    def _probe_one(item: tuple[str, dict[str, Any]]) -> list[tuple[str, ModelSpec, ProbeResult, str | None]]:
      prof_name, table = item
      try:
        prof = profile_from_table(self.modes, prof_name, table)
      except ValueError as e:
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, "-"),
                 ProbeResult(model="-", status="error", detail=str(e)[:200]), prof_name)]
      assert isinstance(prof, ServerAuth)
      info = prof.info()
      if not info.ok:
        status = "auth" if prof.url() and prof.key_env() else "unreachable"
        label = prof.url() or "-"
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, label),
                 ProbeResult(model=label, status=status, detail=info.hint[:200]), prof_name)]
      try:
        client = prof.client(timeout_seconds=DISCOVERY_TIMEOUT_SECONDS)
        ids = _extract_model_ids(client.models.list())
      except AuthenticationError as e:
        label = prof.url() or "-"
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, label),
                 ProbeResult(model=label, status="auth", detail=api_error_detail(e)), prof_name)]
      except APIStatusError as e:
        label = prof.url() or "-"
        status = "403" if e.status_code == 403 else ("404" if e.status_code == 404 else "error")
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, label),
                 ProbeResult(model=label, status=status, detail=f"{e.status_code}: {api_error_detail(e)}"), prof_name)]
      except (APIConnectionError, APITimeoutError, OSError) as e:
        label = prof.url() or "-"
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, label),
                 ProbeResult(model=label, status="unreachable",
                             detail=f"Could not reach {label}: {str(e)[:200]}"), prof_name)]
      except Exception as e:
        label = prof.url() or "-"
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, label),
                 ProbeResult(model=label, status="error",
                             detail=f"{type(e).__name__}: {str(e)[:200]}"), prof_name)]

      if not ids:
        return [(f"{self.alias_prefix}:*", ModelSpec(self.name, "(none listed)"),
                 ProbeResult(model="(none listed)", status="missing",
                             detail=f"{prof.url()} returned no models from /v1/models"), prof_name)]
      return [
        (f"{self.alias_prefix}:{mid}", ModelSpec(self.name, mid, quality_rank=0),
         ProbeResult(model=mid, status="listed"), prof_name)
        for mid in ids
      ]

    items = list(tables.items())
    if len(items) == 1:
      return _probe_one(items[0])
    out: list[tuple[str, ModelSpec, ProbeResult, str | None]] = []
    with ThreadPoolExecutor(max_workers=min(len(items), 8)) as ex:
      for group in ex.map(_probe_one, items):
        out.extend(group)
    return out
