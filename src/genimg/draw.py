"""genimg draw — a local "draw studio" web app.

`genimg draw [PATHS...]` starts a stdlib HTTP server that serves a single-page,
Excalidraw-style canvas: prompt-generate a first image or drop/annotate images
with vector strokes, then hit Generate. Canvas jobs flatten to a PNG; every job
spawns its OWN `genimg` subprocess in the background (concurrent), and the page
polls /status until done.
Results land in ~/.genimg/generations/ (so `genimg history` still sees them) and
can be dragged back onto the canvas to iterate.

Ported from a Claude Design mock (vanilla JS, no framework). Stdlib + Pillow only
(Pillow is already a genimg dependency, used here just to read source dimensions).
"""
from __future__ import annotations

import base64
import errno
import io
import ipaddress
import json
import os
import re
import secrets
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from http import server as _http_server
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import discovery, metadata, providers, registry
from .auth import resolve as auth_resolve
from .paths import tilde
from .providers.base import ALL_ASPECTS, _res_order

# Extensions we treat as loadable source images.
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_LAYER_NUM_RE = re.compile(r"_layer(\d+)\.[^.]+$")


def _aspect_sort(aspects) -> list[str]:
  """Wide → square → tall, the order the studio's aspect picker expects."""
  def ratio(a: str) -> float:
    w, h = a.split(":")
    return int(w) / int(h)
  return sorted(aspects, key=ratio, reverse=True)


def _short_alias(alias: str) -> str:
  """The shortest name `--model` takes for this model, without its provider prefix:
  `oai:gpt-image-2.5-sunburst` → `gi2.5`, `gdm:nb2` → `nb2`."""
  shortest = min([alias, *registry.aliases_for(alias)], key=lambda a: (len(a), a))
  return shortest.split(":", 1)[-1]


def _model_name(model_id: str) -> str:
  """A readable name from a model id: `gpt-image-2.5-sunburst` → `GPT Image 2.5 Sunburst`."""
  words = model_id.replace("-preview", "").split("-")
  return " ".join("GPT" if w == "gpt" else w[:1].upper() + w[1:] for w in words)


def _studio_models() -> list[dict]:
  """Every image-editable model in the registry, as dropdown entries.
  Built from the registry and each provider's declared capabilities so the studio never
  drifts out of sync with what genimg supports. Ordered by provider, best quality first."""
  out: list[dict] = []
  order = {p.name: p.order for p in providers.all_providers()}
  for alias, spec in registry.all_canonical().items():
    provider = providers.get(spec.provider)
    caps = provider.capabilities(spec.model_id)
    # The provider picks the model behind a runtime-selected alias, so it has no model name.
    label = (f"{alias} · {provider.label}" if provider.runtime_selects_model
             else f"{_short_alias(alias)} · {_model_name(spec.model_id)}")
    out.append({
      "alias": alias,
      "label": label,
      "modelId": spec.model_id,
      "provider": spec.provider,
      "rank": spec.quality_rank,
      "qualityOptions": list(caps.qualities),
      "resolutionOptions": sorted(caps.resolutions, key=_res_order),
      "resolutionOptionsByAspect": caps.resolution_options_by_aspect(),
      "aspectOptions": _aspect_sort(caps.aspect_ratios),
      "thinkingOptions": list(caps.thinking_levels),
      "maskEdit": caps.mask_edit,
      "transparent": caps.transparent,
      "svgLayering": caps.svg_layering,
      "upscaleResolutions": sorted(caps.upscale_resolutions, key=_res_order),
      "customSize": caps.custom_size,
      "prices": provider.price_table(spec.model_id),
      "subscription": provider.billing == "subscription",
    })
  out.sort(key=lambda m: (order.get(m["provider"], 99), -m["rank"], m["alias"]))
  return out


# Models offered in the studio dropdown (alias sent to genimg + display label + provider/model_id).
STUDIO_MODELS = _studio_models()

# Provider/region-level failures: the whole cohort is unreachable (bad/missing creds, wrong region).
_UNREACHABLE = {"auth", "403", "404", "error"}


def available_models(cache: dict | None, provider_auth: dict | None = None) -> list[dict]:
  """Annotate every Studio model with auth/probe availability; never hide an option.

  Provider auth is conclusive enough to disable a whole cohort. A missing OpenAI catalog entry
  is disabled individually, but a listed Azure base model is only advertised capacity until a
  generation succeeds. Vertex model listing is known to under-report Model Garden models, so
  "missing" is kept selectable. Provider/region request failures disable only affected entries.
  """
  probes = (cache or {}).get("probes") or {}
  provider_auth = provider_auth or {name: info.as_dict() for name, info in auth_resolve.all_info().items()}
  out: list[dict] = []
  for m in STUDIO_MODELS:
    probe = probes.get(m["alias"]) or {}
    status = probe.get("status")
    auth = provider_auth.get(m["provider"]) or {}
    enabled = bool(auth.get("ok"))
    availability = "available" if status == "working" else "unknown"
    reason = "generation verified" if status == "working" else ""
    if status == "listed":
      availability = "listed"
      reason = "listed by provider; generation not verified"
    if m["subscription"] and enabled:
      status = "ready"  # Login is checked live; do not reuse an old logged-out cache.
      availability = "ready"
      reason = "the provider selects the image model and size; aspect ratio is a prompt request"
    if not enabled:
      availability = "unavailable"
      reason = str(auth.get("hint") or f"{m['provider']} auth is not configured")
    elif status == "missing" and providers.get(m["provider"]).listing_is_exhaustive:
      enabled = False
      availability = "unavailable"
      reason = f"not available on this {providers.get(m['provider']).label} endpoint"
    elif status in _UNREACHABLE:
      enabled = False
      availability = "unavailable"
      reason = str(probe.get("detail") or f"provider probe failed ({status})")
    elif status == "missing":
      availability = "unconfirmed"
      reason = "not listed by the provider; it may still generate"
    elif status is None:
      reason = "not probed yet"
    out.append({**m, "enabled": enabled, "availability": availability,
                "probeStatus": status, "reason": reason})
  return out
DEFAULT_PROMPT = (
  "- handwritten marks = edit instructions, don't copy them literally\n"
  "- keep un-annotated parts unchanged\n"
  "- fresh sketch = render it faithfully\n"
  "- output: clean flat-vector diagram, white background, sans-serif labels"
)
PROMPT_STARTERS = [
  {"label": "Create", "prompt": "Create a single clean image of "},
  {"label": "Diagram", "prompt": "Create a clean flat-vector diagram of "},
  {"label": "Polish", "prompt": (
    "Polish this image while keeping its composition and content unchanged. "
    "Improve spacing, alignment, line consistency, and legibility."
  )},
]


def discover_images(paths: list[Path]) -> list[Path]:
  """Expand CLI paths into a sorted, de-duplicated list of image files.

  Directories are globbed (non-recursively) for IMAGE_EXTS; files are kept if
  their extension is an image; everything else is ignored.
  """
  found: list[Path] = []
  seen: set[Path] = set()
  for p in paths:
    p = p.expanduser()
    candidates: list[Path]
    if p.is_dir():
      candidates = sorted(c for c in p.iterdir() if c.is_file() and c.suffix.lower() in IMAGE_EXTS)
    elif p.is_file() and p.suffix.lower() in IMAGE_EXTS:
      candidates = [p]
    else:
      candidates = []
    for c in candidates:
      rp = c.resolve()
      if rp not in seen:
        seen.add(rp)
        found.append(rp)
  return found


def _nearest_aspect(w: int, h: int, aspect_options: list[str]) -> str:
  """Snap the flattened canvas to the closest of the model's declared aspect ratios."""
  ratio = (w / h) if h else 1.0
  ratios = {
    aspect: int(aspect.split(":", 1)[0]) / int(aspect.split(":", 1)[1])
    for aspect in aspect_options
  }
  return min(ratios, key=lambda aspect: abs(ratios[aspect] - ratio))


def _provider_of(model: str) -> str:
  """Provider name for a studio model alias (offline; falls back to a prefix heuristic)."""
  try:
    return registry.resolve(model)[1].provider
  except Exception:
    return "openai" if ("oai" in model or "gpt-image" in model) else "google"


def pick_size(provider: str, w: int, h: int, resolution: str | None,
              aspect: str | None = None,
              aspect_options: list[str] | None = None,
              model_id: str | None = None) -> tuple[str | None, str | None]:
  """Choose a valid (aspect, resolution) for the flattened composite, from the provider's
  declared capabilities.

  - Free-size providers (Gemini) pass the selected image_size when the model exposes one.
  - Table-size providers (OpenAI) snap unsupported aspect/resolution pairs to 2K, or to the
    first valid size when the model has no 2K (GPT Image 1.x).
  - Runtime-selected providers (Codex) pass only a chosen aspect, as a prompt request; Auto
    (aspect None) sends no aspect, as the CLI does without -a.
  """
  prov = providers.get(provider)
  caps = prov.capabilities(model_id or "")
  if caps.sizes:
    by_aspect = caps.resolution_options_by_aspect()
    aspect = aspect if aspect in by_aspect else _nearest_aspect(w, h, list(by_aspect))
    valid = by_aspect[aspect]
    requested = resolution or caps.default_resolution or "1K"
    if requested not in valid:
      requested = "2K" if "2K" in valid else valid[0]
    return aspect, requested
  aspects = aspect_options or _aspect_sort(caps.aspect_ratios if model_id is not None else ALL_ASPECTS)
  if prov.runtime_selects_model:
    return (aspect if aspect in aspects else None), None
  aspect = aspect if aspect in aspects else _nearest_aspect(w, h, aspects)
  if model_id is None:
    return aspect, resolution or None  # unknown model: trust the caller's size
  return aspect, resolution if resolution in caps.resolutions else None


def _genimg_cmd() -> list[str]:
  """Invoke genimg via the SAME interpreter running the studio, so the spawned subprocess is
  always this exact install — never a different/stale `genimg` earlier on PATH."""
  return [sys.executable, "-m", "genimg"]


class _Job:
  __slots__ = ("id", "model", "proc", "out", "log", "started", "kind")

  def __init__(self, jid: str, model: str, proc: subprocess.Popen, out: Path, log: Path, kind: str = "generate"):
    self.id = jid
    self.model = model
    self.proc = proc
    self.out = out
    self.log = log
    self.started = time.time()
    self.kind = kind


class Studio:
  """Holds session state: source images, the work dir, and running jobs."""

  def __init__(self, sources: list[Path], default_model: str):
    self.sources = sources
    self.default_model = default_model
    self.workdir = Path(metadata.GENIMG_HOME) / "draw_work"
    self.workdir.mkdir(parents=True, exist_ok=True)
    self.gen_dir = Path(metadata.GEN_DIR)
    self.gen_dir.mkdir(parents=True, exist_ok=True)
    self.jobs: dict[str, _Job] = {}
    self.lock = threading.Lock()

  def boot_data(self) -> dict:
    # load_fresh_cache() returns None once the probe cache is older than the refresh interval
    # (5 days). Stale/missing probe data is shown as unknown rather than hiding models.
    provider_auth = {name: info.as_dict() for name, info in auth_resolve.all_info().items()}
    models = available_models(discovery.load_fresh_cache(), provider_auth)
    enabled = [m for m in models if m["enabled"]]
    default = self.default_model if any(
      m["alias"] == self.default_model and m["enabled"] for m in models
    ) else (enabled[0]["alias"] if enabled else models[0]["alias"])
    return {
      "sources": [{"idx": i, "name": p.name} for i, p in enumerate(self.sources)],
      "models": models,
      "providers": {name: {"mode": info.get("mode"), "ok": info.get("ok"),
                           "hint": info.get("hint", ""), "label": providers.get(name).label}
                    for name, info in provider_auth.items()},
      "providerOrder": providers.names(),
      "defaultModel": default,
      "defaultPrompt": DEFAULT_PROMPT,
      "promptStarters": PROMPT_STARTERS,
      "genDir": tilde(self.gen_dir),
    }

  def history_items(self, limit: int = 80) -> list[dict]:
    """Recent images in ~/.genimg/generations/ (all past genimg output), newest first — the
    'All' history view's import library. Served via the existing /gen/<name> route; each is
    enriched with model + timestamp from its metadata sidecar when available."""
    files = [p for p in self.gen_dir.glob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    files = files[:limit]
    meta = metadata.outputs_index()
    out = []
    for p in files:
      info = meta.get(str(p.resolve()), {})
      out.append({"name": p.name, "url": f"/gen/{quote(p.name, safe='')}",
                  "model": info.get("model"), "time": info.get("time")})
    return out

  def _stage_example_path(self, path: Path, dest: Path) -> Path:
    """Normalize a resolved example path: transcode GIF to PNG (so all providers accept it)
    and stage paths containing ':' under a delimiter-free temp file so `--example BEFORE:AFTER`
    never splits mid-filename."""
    if path.suffix.lower() == ".gif":
      from PIL import Image
      with Image.open(path) as img:
        img.convert("RGBA").save(dest, format="PNG")
      return dest
    if ":" in str(path):
      dest.write_bytes(path.read_bytes())
      return dest
    return path

  def _resolve_example_image(self, ref: str, dest: Path) -> Path:
    """Resolve a 1-shot example image from a raster data URL, `/src/<idx>`, or `/gen/<name>` safely."""
    if ref.startswith("data:image/"):
      lower = ref.lower()
      if lower.startswith("data:image/svg+xml"):
        raise ValueError("1-shot example images must be raster PNG/JPEG/WebP/GIF, not SVG.")
      raw = base64.b64decode(ref.split(",", 1)[-1])
      if lower.startswith("data:image/gif"):
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as img:
          img.convert("RGBA").save(dest, format="PNG")
        return dest
      dest.write_bytes(raw)
      return dest
    route = urlparse(ref).path
    if route.startswith("/src/"):
      try:
        idx = int(route[len("/src/"):])
        path = self.sources[idx]
      except (ValueError, IndexError):
        raise ValueError(f"unknown source image: {ref}") from None
      if not path.is_file():
        raise ValueError(f"source image missing: {ref}")
      if path.suffix.lower() not in IMAGE_EXTS:
        raise ValueError("1-shot example images must be raster PNG/JPEG/WebP/GIF, not SVG.")
      return self._stage_example_path(path, dest)
    if route.startswith("/gen/"):
      name = _safe_name(route[len("/gen/"):])
      if Path(name).suffix.lower() not in IMAGE_EXTS:
        raise ValueError("1-shot example images must be raster PNG/JPEG/WebP/GIF, not SVG.")
      path = (self.gen_dir / name).resolve()
      if path.parent != self.gen_dir.resolve() or not path.is_file():
        raise ValueError(f"generated image not found: {ref}")
      return self._stage_example_path(path, dest)
    raise ValueError("example image must be a raster data URL, /src/<idx>, or /gen/<name>")

  # ---- job lifecycle ----
  def start_job(self, *, image_b64: str | None, prompt: str, model: str,
                quality: str | None, resolution: str | None, w: int, h: int,
                aspect: str | None = None, thinking: str | None = None,
                mask_b64: str | None = None, transparent: bool = False,
                svg: bool = False, upscale: bool = False,
                example_before: str | None = None, example_after: str | None = None) -> str:
    jid = "draw" + secrets.token_hex(6)  # collision-resistant across processes/restarts
    draft = None
    if image_b64:
      png = base64.b64decode(image_b64.split(",", 1)[-1])
      draft = self.workdir / f"{jid}_in.png"
      draft.write_bytes(png)
    out = self.gen_dir / f"draw_{jid}{'.svg' if svg else '.png'}"
    logp = self.workdir / f"{jid}.log"

    provider = _provider_of(model)
    model_info = next((item for item in STUDIO_MODELS if item["alias"] == model), None)

    if upscale:
      if draft is None:
        raise ValueError("upscale requires an image on the canvas")
      allowed_up = (model_info or {}).get("upscaleResolutions") or ()
      if not allowed_up:
        raise ValueError(f"{model} does not support direct upscaling")
      up_res = resolution if resolution in allowed_up else ("2K" if "2K" in allowed_up else allowed_up[0])
      cmd = _genimg_cmd() + ["upscale", str(draft), "-m", model, "-r", up_res, "-o", str(out)]
      if transparent and (model_info or {}).get("transparent"):
        cmd += ["--transparent"]
      kind = "upscale"
    else:
      aspect_options = model_info.get("aspectOptions") if model_info else None
      aspect, res = pick_size(provider, w, h, resolution, aspect, aspect_options,
                              model_id=(model_info or {}).get("modelId"))
      # Invoke the hidden `_run` command with OPTIONS FIRST, then `--`, then the prompt — so a
      # prompt beginning with "-" (the default prompt does) is parsed as a positional, not an
      # unknown option. `genimg "- text" ...` otherwise errors with "No such option: -".
      cmd = _genimg_cmd() + ["_run", "-m", model]
      if draft:
        cmd += ["-i", str(draft)]
      if mask_b64:
        mask_path = self.workdir / f"{jid}_mask.png"
        mask_path.write_bytes(base64.b64decode(mask_b64.split(",", 1)[-1]))
        cmd += ["--mask", str(mask_path)]
      else:
        if aspect:
          cmd += ["-a", aspect]
        if res:
          if svg and res in ("4K", "8K"):
            res = "2K"  # embedded SVG raster layers cap at 2K
          cmd += ["-r", res]
      if example_before and example_after:
        ex_b = self._resolve_example_image(example_before, self.workdir / f"{jid}_ex_before.png")
        ex_a = self._resolve_example_image(example_after, self.workdir / f"{jid}_ex_after.png")
        cmd += ["--example", f"{ex_b}:{ex_a}"]
      if transparent:
        cmd += ["--transparent"]
      if svg:
        cmd += ["--svg"]
      cmd += ["-o", str(out)]
      # Only values this model offers; anything else (a control left over from another model)
      # falls back to the CLI's default rather than failing the job.
      if quality in (model_info or {}).get("qualityOptions", ()):
        cmd += ["-q", quality]
      if thinking in (model_info or {}).get("thinkingOptions", ()):
        cmd += ["--thinking", thinking]
      cmd += ["--", prompt]
      kind = "svg" if svg else ("mask" if mask_b64 else ("transparent" if transparent else "generate"))

    with open(logp, "wb") as logf:  # child dups the fd; parent closes its copy
      proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT)
    with self.lock:
      self.jobs[jid] = _Job(jid, model, proc, out, logp, kind=kind)
    return jid

  def status(self, jid: str) -> dict:
    with self.lock:
      job = self.jobs.get(jid)
    if not job:
      return {"status": "unknown"}
    rc = job.proc.poll()
    if rc is None:
      return {"status": "running", "elapsed": round(time.time() - job.started, 1)}
    elapsed = round(time.time() - job.started, 1)
    ts = int(time.time())
    if rc == 0:
      if job.out.suffix.lower() == ".svg":
        svg_files = ([job.out] if job.out.exists() else sorted(
          (p for p in self.gen_dir.glob(f"{job.out.stem}_layer*.svg") if p.is_file()),
          key=lambda p: int(m.group(1)) if (m := _LAYER_NUM_RE.search(p.name)) else 999,
        ))
        previews = sorted(p for p in self.gen_dir.glob(f"{job.out.stem}_preview*.*") if p.is_file())
        if svg_files or previews:
          res_file = previews[0] if previews else svg_files[0]
          payload: dict = {
            "status": "done",
            "elapsed": elapsed,
            "resultUrl": f"/gen/{res_file.name}?t={ts}",
            "fileName": svg_files[0].name if svg_files else previews[0].name,
          }
          if svg_files:
            payload["svgUrl"] = f"/gen/{svg_files[0].name}?t={ts}"
            if len(svg_files) > 1:
              payload["svgFiles"] = [{"url": f"/gen/{p.name}?t={ts}", "fileName": p.name} for p in svg_files]
          return payload
      elif job.out.exists():
        return {
          "status": "done",
          "elapsed": elapsed,
          "resultUrl": f"/gen/{job.out.name}?t={ts}",
          "fileName": job.out.name,
        }
      else:
        layer_files = sorted(
          (p for p in self.gen_dir.glob(f"{job.out.stem}_layer*.*") if p.is_file()),
          key=lambda p: int(m.group(1)) if (m := _LAYER_NUM_RE.search(p.name)) else 999,
        )
        if layer_files:
          return {
            "status": "done",
            "elapsed": elapsed,
            "resultUrl": f"/gen/{layer_files[0].name}?t={ts}",
            "fileName": layer_files[0].name,
            "layers": [{"url": f"/gen/{p.name}?t={ts}", "fileName": p.name} for p in layer_files],
          }
    return {"status": "error", "error": _tail(job.log)}


def _tail(path: Path, limit: int = 600) -> str:
  try:
    text = path.read_text(errors="replace")
  except Exception:
    return "generation failed"
  # Strip Rich markup-ish noise; keep the last chunk.
  text = text.strip()
  return text[-limit:] if text else "generation failed"


def _safe_name(name: str) -> str:
  return os.path.basename(unquote(name))


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _host_allowed(host: str | None, bound: tuple[str, int] | None = None) -> bool:
  """Anti-DNS-rebinding guard for ALL routes: the Host header must name an explicit loopback
  address, or exactly the `ADDR:port` the server is bound to (`genimg draw --host ADDR`); on
  port 80 a bare `ADDR` counts too, because browsers omit the default port. A rebinding page
  (Host: attacker.example) is rejected even though it resolves to the server's address, so it
  can't reach /generate or read /history, /gen, /src."""
  if not host:
    return False
  if urlparse("//" + host).hostname in _LOCAL_HOSTS:
    return True
  if bound is None:
    return False
  addr, port = bound
  return host == f"{addr}:{port}" or (port == 80 and host == addr)


def _origin_allowed(origin: str | None, host: str | None) -> bool:
  """CSRF guard for mutating requests. Allow when there's no Origin header (non-browser client
  like curl/tests — not a CSRF vector) or the Origin's host matches the request Host. Blocks a
  drive-by cross-origin POST from a web page while the studio is open on localhost."""
  if not origin:
    return True
  return urlparse(origin).netloc == host


def _boot_json(studio: Studio, boot_data: dict | None = None) -> str:
  """Serialize boot data for inline injection, escaping '<' so a source filename containing
  '<' (or '</script>') can't break out of the inline <script> element."""
  data = studio.boot_data() if boot_data is None else boot_data
  return json.dumps(data).replace("<", "\\u003c")


def _make_handler(studio: Studio):
  boot_data = studio.boot_data()
  models_by_alias = {model["alias"]: model for model in boot_data["models"]}
  page = PAGE.replace("/*__BOOT__*/", _boot_json(studio, boot_data))
  page_bytes = page.encode("utf-8")

  class Handler(_http_server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # keep the console quiet
      pass

    def _send(self, code: int, ctype: str, body: bytes | str):
      if isinstance(body, str):
        body = body.encode("utf-8")
      self.send_response(code)
      self.send_header("Content-Type", ctype)
      self.send_header("Content-Length", str(len(body)))
      self.end_headers()
      try:
        self.wfile.write(body)
      except (BrokenPipeError, ConnectionResetError):
        pass

    def _send_file(self, path: Path):
      if not path.is_file():
        return self._send(404, "text/plain", b"not found")
      mime = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
      }.get(path.suffix.lower(), "application/octet-stream")
      self._send(200, mime, path.read_bytes())

    def _host_ok(self) -> bool:
      return _host_allowed(self.headers.get("Host"), self.server.server_address[:2])

    def do_GET(self):
      if not self._host_ok():
        return self._send(403, "text/plain", b"forbidden")
      route = urlparse(self.path).path
      if route in ("/", "/index.html"):
        return self._send(200, "text/html; charset=utf-8", page_bytes)
      if route.startswith("/status/"):
        return self._send(200, "application/json", json.dumps(studio.status(route[len("/status/"):])))
      if route == "/history":
        return self._send(200, "application/json", json.dumps({"items": studio.history_items()}))
      if route.startswith("/gen/"):
        return self._send_file(studio.gen_dir / _safe_name(route[len("/gen/"):]))
      if route.startswith("/src/"):
        try:
          idx = int(route[len("/src/"):])
          return self._send_file(studio.sources[idx])
        except (ValueError, IndexError):
          return self._send(404, "text/plain", b"not found")
      return self._send(404, "text/plain", b"not found")

    def do_POST(self):
      if not self._host_ok():
        return self._send(403, "text/plain", b"forbidden")
      route = urlparse(self.path).path
      if route != "/generate":
        return self._send(404, "text/plain", b"not found")
      if not _origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
        return self._send(403, "application/json", json.dumps({"error": "cross-origin request refused"}))
      length = int(self.headers.get("Content-Length", 0))
      try:
        data = json.loads(self.rfile.read(length) or b"{}")
      except json.JSONDecodeError:
        return self._send(400, "application/json", json.dumps({"error": "bad json"}))
      image = data.get("image") or None
      upscale = bool(data.get("upscale"))
      mask_b64 = data.get("mask") or None
      transparent = bool(data.get("transparent"))
      svg = bool(data.get("svg"))
      ex_before = data.get("exampleBefore") or None
      ex_after = data.get("exampleAfter") or None
      prompt = (data.get("prompt") or "").strip() or ("" if upscale else (DEFAULT_PROMPT if image else ""))
      if not upscale and not image and not prompt:
        return self._send(400, "application/json", json.dumps({"error": "no image or prompt"}))
      if bool(ex_before) != bool(ex_after):
        return self._send(400, "application/json", json.dumps({"error": "1-shot example requires both before and after images"}))
      model = data.get("model") or studio.default_model
      model_info = models_by_alias.get(model)
      if model_info is None:
        return self._send(400, "application/json", json.dumps({"error": "unknown model"}))
      if not model_info["enabled"]:
        reason = model_info.get("reason") or "model is unavailable"
        return self._send(400, "application/json", json.dumps({"error": reason}))
      if upscale and (not model_info.get("upscaleResolutions") or not image):
        return self._send(400, "application/json", json.dumps({"error": "upscale requires a supporting model (gdm:nb3) and an image"}))
      if mask_b64 and (not model_info.get("maskEdit") or not image):
        return self._send(400, "application/json", json.dumps({"error": "binary mask editing requires gdm:nb3 and an image"}))
      if mask_b64 and svg:
        return self._send(400, "application/json", json.dumps({"error": "binary mask cannot be combined with SVG export"}))
      if transparent and not model_info.get("transparent"):
        return self._send(400, "application/json", json.dumps({"error": "transparent RGBA output requires gdm:nb3"}))
      if svg and not model_info.get("svgLayering"):
        return self._send(400, "application/json", json.dumps({"error": "editable SVG export requires gdm:nb3"}))
      extra: dict = {}
      if mask_b64:
        extra["mask_b64"] = mask_b64
      if transparent:
        extra["transparent"] = True
      if svg:
        extra["svg"] = True
      if upscale:
        extra["upscale"] = True
      if ex_before and ex_after:
        extra["example_before"] = ex_before
        extra["example_after"] = ex_after
      try:
        jid = studio.start_job(
          image_b64=image,
          prompt=prompt,
          model=model,
          quality=data.get("quality"),
          resolution=data.get("resolution"),
          aspect=data.get("aspect"),
          thinking=data.get("thinking"),
          w=int(data.get("w") or 1024),
          h=int(data.get("h") or 1024),
          **extra,
        )
      except Exception as e:  # decode / spawn failure → surface to the tray
        return self._send(400, "application/json", json.dumps({"error": f"{type(e).__name__}: {e}"}))
      return self._send(200, "application/json", json.dumps({"job_id": jid}))

  return Handler


class _Server(socketserver.ThreadingMixIn, _http_server.HTTPServer):
  daemon_threads = True
  allow_reuse_address = True


_HOST_HINT = "`tailscale ip -4` or `ipconfig getifaddr en0`"


def _bind_address(host: str) -> ipaddress.IPv4Address:
  """Validate `--host`: one specific IPv4 address. 0.0.0.0 is refused because the Host guard
  allows exactly the bound `ADDR:port`, which a wildcard bind leaves unknowable."""
  try:
    ip = ipaddress.IPv4Address(host)
  except ValueError:
    raise RuntimeError(f"--host needs an IPv4 address, such as the output of {_HOST_HINT}") from None
  if ip.is_unspecified:
    raise RuntimeError(f"--host {host} listens on every network; pass one address from {_HOST_HINT}")
  return ip


def serve(sources: list[Path], *, port: int = 8788, model: str = "gdm:nb2",
          open_browser: bool = True, host: str = "127.0.0.1") -> None:
  """Start the studio server (auto-bumping the port if busy) and block."""
  ip = _bind_address(host)
  studio = Studio(sources, default_model=model)
  handler = _make_handler(studio)
  httpd = None
  chosen = port
  for candidate in range(port, port + 25):
    try:
      httpd = _Server((str(ip), candidate), handler)
      chosen = candidate
      break
    except OSError as e:
      if e.errno == errno.EADDRNOTAVAIL:
        raise RuntimeError(f"{ip} is not an address of this machine; check {_HOST_HINT}") from None
      continue
  if httpd is None:
    raise RuntimeError(f"no free port in {port}..{port + 24}")

  # Only 127.0.0.1 is `localhost`; another 127/8 address must keep its own number in the URL.
  url = f"http://{'localhost' if str(ip) == '127.0.0.1' else ip}:{chosen}"
  n = len(sources)
  print(f"genimg draw studio → {url}  ({n} source image{'' if n == 1 else 's'})", flush=True)
  if not ip.is_loopback:
    print(f"  warning: anyone who can reach {ip}:{chosen} can generate with your credentials "
          "and open every image in ~/.genimg/generations and the images you loaded.", flush=True)
  print("  Ctrl-C to stop.", flush=True)
  if open_browser:
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
  try:
    httpd.serve_forever()
  except KeyboardInterrupt:
    print("\nstopped.", flush=True)
  finally:
    httpd.server_close()


# ────────────────────────────── the page ──────────────────────────────
# Single self-contained HTML page (vanilla JS, no framework). Boot data is
# injected by replacing the /*__BOOT__*/ marker. Ported from the Claude Design
# mock "Draw Studio v2.dc.html".
PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>genimg draw studio</title>
<style>
  html,body{margin:0;padding:0}
  /* Sober architectural cool-neutral palette (zero warm cream/paper ground, zero neon glow). */
  :root{
    --bg:#f4f5f7;--card:#ffffff;--panel:#f7f8fa;--border:#e2e5eb;--text:#111318;--sub:#5c6370;--control-sub:#525965;--faint:#8b93a1;
    --btn:#eef0f4;--btnb:#d5d9e2;--accent:#2563eb;--cta-bg:#14171f;--cta-fg:#ffffff;--cta-hover:#222736;
    --shadow:0 1px 2px rgba(15,23,42,.05),0 6px 18px rgba(15,23,42,.05);
    --pop-shadow:0 12px 32px rgba(15,23,42,.16),0 2px 6px rgba(15,23,42,.08);
    --cv-bg:#ffffff;--cv-dot:rgba(15,23,42,.09);
  }
  :root[data-theme="dark"]{
    --bg:#0e1014;--card:#161920;--panel:#12151b;--border:#252a34;--text:#f1f3f7;--sub:#9aa2b1;--control-sub:#a7afbe;--faint:#626a79;
    --btn:#1f232c;--btnb:#323846;--accent:#60a5fa;--cta-bg:#f1f3f7;--cta-fg:#111318;--cta-hover:#dce1ea;
    --shadow:0 1px 2px rgba(0,0,0,.35),0 8px 24px rgba(0,0,0,.28);
    --pop-shadow:0 14px 36px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.4);
    --cv-bg:#ffffff;--cv-dot:rgba(15,23,42,.09);
  }
  *{box-sizing:border-box}
  body{background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text','Avenir Next','Segoe UI',Roboto,sans-serif;height:100vh;overflow:hidden;-webkit-font-smoothing:antialiased;transition:background .18s ease,color .18s ease}
  #app{display:flex;flex-direction:column;height:100vh}
  @keyframes spin{to{transform:rotate(360deg)}}
  @keyframes toastin{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
  @keyframes popin{from{opacity:0;transform:translateY(4px) scale(.985)}to{opacity:1;transform:translateY(0) scale(1)}}
  ::-webkit-scrollbar{height:7px;width:7px}::-webkit-scrollbar-thumb{background:var(--btnb);border-radius:4px}
  textarea:focus,select:focus{outline:1.5px solid var(--accent);outline-offset:-1px}
  select{height:34px;background:var(--card);border:1px solid var(--btnb);color:var(--text);border-radius:7px;padding:0 28px 0 10px;font-size:12.5px;font-weight:500;cursor:pointer}
  [hidden]{display:none!important}
  @media (max-width:520px){#hint .sub{display:none}}
  .tbtn{background:transparent;border:1px solid transparent;color:var(--sub);width:30px;height:28px;border-radius:6px;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;transition:background .12s,color .12s,border-color .12s}
  .tbtn:hover:not(:disabled){background:var(--btn);color:var(--text)}
  .tbtn.on{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 13%,var(--card));color:var(--text)}
  .grp{display:inline-flex;gap:2px;background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:2px;align-items:center}
  .icon{background:none;border:none;color:var(--sub);border-radius:5px;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;transition:background .12s,color .12s}
  .icon:hover{background:var(--btn);color:var(--text)}

  /* ---------- Top chrome: compact single-row command bar ---------- */
  .studiohead{position:relative;background:var(--card);border-bottom:1px solid var(--border);display:flex;align-items:flex-end;gap:12px;padding:7px 16px 9px;min-height:58px;flex-wrap:wrap}
  .headmain{display:flex;gap:12px;align-items:flex-end;min-width:0}
  .brandmark{display:flex;align-items:baseline;gap:6px;white-space:nowrap;padding:0 10px 7px 0;border-right:1px solid var(--border)}
  .brandname{font-size:15px;font-weight:650;letter-spacing:-.25px;color:var(--text)}
  .brandsub{font-size:12px;font-weight:500;color:var(--sub)}
  .modelslot{width:236px;flex:0 1 236px}
  .controlpanel{display:flex;align-items:flex-end;gap:10px;flex:1;min-width:0}
  .controltoggle{height:34px;padding:0 10px;background:var(--panel);border:1px solid var(--border);border-radius:7px;color:var(--control-sub);font:inherit;font-size:11.5px;font-weight:500;cursor:pointer;display:inline-flex;align-items:center;gap:6px;white-space:nowrap;order:2;margin-left:auto}
  .controltoggleinner{display:flex;align-items:center;gap:6px}
  .controltoggle:hover{background:var(--btn);color:var(--text);border-color:var(--btnb)}
  .controltoggle:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
  .paramgrid{display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap;order:1}
  .headutil{display:flex;align-items:center;gap:6px;flex-shrink:0}
  .themebtn{width:34px;height:34px;border-radius:7px;border:1px solid var(--border);background:var(--panel);color:var(--sub);cursor:pointer;display:inline-flex;align-items:center;justify-content:center;padding:0}
  .themebtn:hover{color:var(--text);border-color:var(--btnb);background:var(--btn)}
  .themebtn:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
  .railicon{width:15px;height:15px;display:block;flex:0 0 15px}
  .trayframe{width:100%;height:100%;min-width:0;min-height:0;display:flex}
  .traycontent{flex:1;min-width:0;min-height:0;display:flex;flex-direction:column}
  .trayrail{width:36px;flex:0 0 36px;min-height:0;padding:10px 0;border:1px solid var(--border);border-radius:10px;background:var(--card);color:var(--sub);cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:10px;box-shadow:var(--shadow)}
  .trayframe.expanded .trayrail{margin-left:8px}
  .trayrail:hover{border-color:var(--btnb);color:var(--text);background:var(--panel)}
  .trayrail:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
  .trayraillabel{writing-mode:vertical-rl;font-size:12px;font-weight:600;color:var(--text)}
  #studiogrid>.card{grid-column:1;min-height:0;overflow-y:auto}#splith{grid-column:2}#traycol{grid-column:3}
  #generateBtn{position:sticky;bottom:0}
  .controlfield{display:grid;grid-template-rows:12px 36px;gap:3px;align-items:center;min-width:0}
  .qualityfield,.sizefield{width:max-content}.aspectfield{width:112px}.thinkingfield{width:max-content}
  /* Calm sentence-case labels (no uppercase eyebrows). */
  .toplbl{font-size:11px;line-height:12px;color:var(--control-sub);font-weight:500}
  .segctl{display:grid;grid-template-columns:repeat(var(--segments),64px);gap:2px;width:max-content;height:34px;padding:2px;background:var(--panel);border:1px solid var(--border);border-radius:7px}
  .segopt{width:64px;height:28px;padding:0 6px;border:0;border-radius:5px;background:transparent;color:var(--control-sub);font:inherit;font-size:11.5px;font-weight:500;cursor:pointer;white-space:nowrap}
  .segopt:hover:not(.on){color:var(--text);background:color-mix(in srgb,var(--btnb) 45%,transparent)}
  .segopt.on{color:var(--text);background:var(--card);font-weight:600;box-shadow:0 1px 2px rgba(0,0,0,.1),inset 0 0 0 1px var(--border)}
  .segopt:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
  .card{background:var(--card);border:1px solid var(--border);border-radius:10px;box-shadow:var(--shadow)}
  .job img{width:100%;border-radius:6px;display:block;cursor:zoom-in;background:#fff}
  .job img.g{aspect-ratio:1/1;object-fit:contain}
  .srcthumb{width:100%;border-radius:6px;display:block;cursor:pointer;background:#fff;border:1px solid var(--border)}
  .srcthumb:hover{border-color:var(--accent)}

  /* ---------- Canvas stage & toolbar ---------- */
  .canvasstage{flex:1;display:flex;flex-direction:column;gap:8px;min-height:0;min-width:0;position:relative}
  .swatchbtn{width:20px;height:20px;border-radius:5px;cursor:pointer;padding:0;border:2px solid transparent;box-shadow:inset 0 0 0 1px rgba(0,0,0,.12)}
  .swatchbtn.on{border-color:var(--text);box-shadow:0 0 0 1px var(--card),inset 0 0 0 1px rgba(0,0,0,.12)}
  .maskbadge{display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border:1.5px dashed #d97706;border-radius:6px;font-size:11.5px;font-weight:500;color:var(--text);background:color-mix(in srgb,#d97706 10%,var(--card))}

  /* ---------- Vision bar + layer bar ---------- */
  .visionbar,.layerbar{display:flex;align-items:center;gap:5px;flex-wrap:wrap;padding:5px 7px;background:var(--panel);border:1px solid var(--border);border-radius:8px}
  .barlbl{font-size:11.5px;color:var(--sub);font-weight:500;padding:0 4px}
  .vbtn{background:var(--card);border:1px solid var(--border);color:var(--text);height:28px;padding:0 8px;border-radius:6px;font-size:11.5px;font-weight:500;cursor:pointer;display:inline-flex;align-items:center;gap:5px;white-space:nowrap;transition:border-color .12s,background .12s}
  .vbtn-row{display:inline-flex;align-items:center;gap:5px}
  .vbtn svg{color:var(--sub);flex-shrink:0}
  .vbtn:hover:not(:disabled){border-color:var(--accent);background:color-mix(in srgb,var(--accent) 6%,var(--card))}
  .vbtn:hover:not(:disabled) svg{color:var(--accent)}
  .vbtn:disabled{opacity:.42;cursor:not-allowed}
  .vbtn.on{border:1.5px solid var(--accent);background:color-mix(in srgb,var(--accent) 12%,var(--card))}
  .layerchip{display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:6px;font-size:11.5px;background:var(--card);border:1px solid var(--border);color:var(--text);cursor:pointer}
  .layerchip.sel{border:1.5px solid var(--accent)}
  .layerchip.off{border-style:dashed;opacity:.55;text-decoration:line-through}

  /* ---------- Delayed visual Before -> After hover preview popover ---------- */
  .vpop{position:fixed;z-index:1100;width:248px;padding:10px;border-radius:10px;background:var(--card);border:1px solid var(--border);box-shadow:var(--pop-shadow);pointer-events:none;animation:popin .14s ease-out}
  .vpop-art{width:100%;height:68px;border-radius:7px;background:var(--panel);border:1px solid var(--border);display:flex;align-items:center;justify-content:center;margin-bottom:8px;overflow:hidden}
  .vpop-title{font-size:12px;font-weight:600;color:var(--text);margin-bottom:2px}
  .vpop-desc{font-size:11.5px;line-height:1.4;color:var(--sub)}
  .vpop-meta{display:inline-block;margin-top:6px;font-size:10.5px;font-weight:500;color:var(--sub);background:var(--panel);border:1px solid var(--border);border-radius:5px;padding:2px 6px}

  /* ---------- Unified prompt composer ---------- */
  .composer{display:flex;flex-direction:column;gap:6px;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:8px 10px}
  .composer-top{display:flex;align-items:center;gap:5px;flex-wrap:wrap}
  .promptchip{background:var(--card);border:1px solid var(--border);color:var(--sub);height:24px;padding:0 8px;border-radius:6px;font-size:11.5px;font-weight:500;cursor:pointer;display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
  .promptchip:hover{color:var(--text);border-color:var(--btnb)}
  .promptchip.on{border-color:var(--accent)!important;color:var(--text)!important;background:color-mix(in srgb,var(--accent) 12%,var(--card))!important}
  #promptta{background:var(--card);border:1px solid var(--border);border-radius:8px;color:var(--text);font-size:13px;line-height:1.5;padding:8px 11px;font-family:inherit;width:100%;resize:vertical}
  .composer-foot{display:flex;align-items:center;gap:8px}
  .genbtn{background:var(--cta-bg);border:1px solid transparent;color:var(--cta-fg);font-size:13.5px;font-weight:600;height:38px;padding:0 16px;border-radius:8px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:7px;transition:background .12s,opacity .12s;margin-left:auto}
  .genbtn:hover:not(:disabled){background:var(--cta-hover)}
  .genbtn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
  .exdrawer{display:grid;grid-template-columns:1fr auto 1fr;gap:8px;align-items:center;padding:8px;background:var(--card);border:1px solid var(--border);border-radius:8px}
  .exslot{display:flex;flex-direction:column;gap:4px;align-items:center;justify-content:center;min-height:68px;padding:6px;border:1.5px dashed var(--btnb);border-radius:7px;background:var(--panel);text-align:center;font-size:11px;color:var(--sub);cursor:pointer;position:relative;overflow:hidden}
  .exslot.filled{border-style:solid;border-color:var(--accent)}
  .exslot img{max-height:58px;max-width:100%;border-radius:4px;display:block}
  .microbtn{background:var(--btn);border:1px solid var(--border);color:var(--text);padding:2px 7px;border-radius:5px;font-size:10.5px;font-weight:500;cursor:pointer;white-space:nowrap;text-decoration:none;display:inline-flex;align-items:center;gap:3px}
  .microbtn:hover{border-color:var(--accent)}
  .tbtn:disabled{opacity:.35;cursor:default}
  .modelslot.controlfield{grid-template-rows:12px 36px auto}
  .modelnote{font-size:11px;line-height:1.35;color:var(--control-sub)}
  .srcpanel{width:148px;display:flex;flex-direction:column;gap:8px;min-height:0}
  .srclist{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:8px;padding-right:2px}
  .srcrail{width:40px;display:flex;flex-direction:column;align-items:center;gap:10px;padding:12px 0;color:var(--sub);cursor:pointer;border:1px solid var(--border)}
  .srcrail span{writing-mode:vertical-rl;font-size:12px;font-weight:600;color:var(--text)}

  .zoompill{position:absolute;bottom:10px;right:10px;display:flex;gap:1px;padding:2px;border-radius:7px;background:rgba(255,255,255,.94);border:1px solid #d5d9e2;box-shadow:0 2px 8px rgba(15,23,42,.08)}
  .zoompill .icon{color:#334155}
  .zoompill .icon:hover{background:#eef0f4;color:#0f172a}

  /* Compact desktop / laptop height (e.g. 1024x769) */
  @media (max-height:800px){
    .studiohead{padding:6px 14px;min-height:46px}
    #main{padding:10px 14px!important}
  }
  @media (max-width:700px){
    body,#app{height:auto;min-height:100vh}
    body{overflow-x:hidden;overflow-y:auto}
    .studiohead{align-items:flex-start;padding:10px 12px;gap:8px}
    .headmain{width:100%;flex-wrap:wrap;gap:8px}
    .brandmark{border-right:0;padding-right:0}
    .modelslot{width:100%;margin-left:0;flex-basis:100%}
    .controlpanel{width:100%;flex-direction:column;align-items:stretch}
    .controltoggle{order:0;margin-left:0;width:100%;justify-content:space-between}
    .controltoggleinner{width:100%;justify-content:space-between}
    .paramgrid{justify-content:flex-start;width:100%}
    .headutil{position:absolute;top:8px;right:12px;margin-left:0}
    select,#promptta,input{font-size:16px!important}
    #main{flex-direction:column;padding:10px 12px}
    #srccol{flex-direction:column}
    .srcpanel{width:100%}
    .srclist{flex-direction:row;overflow-x:auto;overflow-y:hidden;padding:0 0 4px}
    .srclist>div{flex:0 0 96px;min-width:0}
    .srcrail{width:100%;flex-direction:row;justify-content:center;padding:9px 12px}
    .srcrail span{writing-mode:horizontal-tb}
    #studiogrid{display:flex!important;flex-direction:column}
    #studiogrid>.card{overflow:visible}
    #generateBtn{position:static;width:100%}
    #splith{display:none!important}
    #cvwrap{flex:none!important;height:min(56vh,480px);min-height:260px!important}
    .trayframe:not(.expanded) .trayrail{width:100%;flex:none;height:40px;flex-direction:row;justify-content:center;padding:0 12px}
    .trayframe:not(.expanded) .trayraillabel{writing-mode:horizontal-tb}
    .controlfield{grid-template-rows:12px auto}
    .qualityfield,.sizefield,.thinkingfield,.aspectfield{width:100%}
    .segctl{width:100%;height:auto;grid-template-columns:repeat(auto-fit,minmax(56px,1fr))}
    .segopt{width:auto}
  }
</style></head>
<body><div id="app"></div>
<script>
const BOOT = /*__BOOT__*/;
(function(){
  "use strict";
  const MM={}; BOOT.models.forEach(m=>{MM[m.alias]=m;});
  const BRUSH_PX = [2,4,6,10,14], BRUSH_DOT=[6,9,12,15,18], PAD=12;
  const SWATCHES = ["#FF3B30","#2979FF","#FF9100","#111111"];
  const initTheme = (() => {
    try {
      const saved = window.localStorage && localStorage.getItem("genimg_draw_theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch(e){}
    return (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
  })();
  const S = {
    theme: initTheme,
    prompt: BOOT.defaultPrompt, promptExpanded:true,
    model: BOOT.defaultModel, quality:"medium", resolution:"1K", aspect:"auto", thinking:"minimal",
    tool:"pen", color:"#FF3B30", customColor:"#8E24AA", brushLevel:2,
    strokes:[], maskStrokes:[], items:[], selectedId:null,
    exampleOpen:false, exampleBefore:null, exampleAfter:null,
    history:[],  // undoable stroke actions: {type:"stroke"|"mask",stroke} or {type:"delete",removed:[{stroke,index}]}
    view:{x:0,y:0,s:1}, viewTouched:false,  // untouched: the view refits its content on resize
    jobs:[], splitPct:52, trayCollapsed:false, trayAuto:true, srcCollapsed:false,
    trayScope:"session", trayView:"list", historyItems:[], historyError:"",
    // On a phone the generation controls start folded, so the canvas starts on the first screen.
    lightbox:null, shortcutsOpen:false, dragActive:false, controlsCollapsed:window.matchMedia("(max-width:700px)").matches,
    sizeControlKey:""
  };
  let _jid=0, _iid=0, canvasRev=0; const IMGS={}; let cv=null, off=null, maskOff=null, maskPat=null, cur=null;
  let drawing=false, deleting=null, panning=null, movingId=null, moveOff=null, ro=null, cvSize=null;
  let vpopTimer=null, vpopAnchor=null;
  const $ = (id)=>document.getElementById(id);
  const esc = (s)=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  // ---------- Vision preview diagrams (crisp inline Before -> After SVGs) ----------
  const VISION_TIPS = {
    cutout: {
      title: "Transparent cutout",
      desc: "Lifts the main subject onto a clear alpha background with clean edges.",
      meta: "4-channel RGBA PNG",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <defs>
          <clipPath id="vpCutL"><rect x="6" y="5" width="76" height="44" rx="5"/></clipPath>
          <pattern id="vpChk" width="8" height="8" patternUnits="userSpaceOnUse"><rect width="4" height="4" fill="#cbd5e1" fill-opacity=".65"/><rect x="4" y="4" width="4" height="4" fill="#cbd5e1" fill-opacity=".65"/></pattern>
        </defs>
        <g clip-path="url(#vpCutL)">
          <rect x="6" y="5" width="76" height="44" fill="#94a3b8" fill-opacity=".24"/>
          <rect x="6" y="34" width="76" height="15" fill="#64748b" fill-opacity=".18"/>
        </g>
        <rect x="6" y="5" width="76" height="44" rx="5" stroke="currentColor" stroke-opacity=".25"/>
        <polygon points="27,13 36,21 52,21 61,13 60,30 44,43 28,30" fill="#334155"/>
        <polygon points="29,30 44,43 38,31" fill="#e2e8f0"/><polygon points="59,30 44,43 50,31" fill="#e2e8f0"/>
        <polygon points="42,39 46,39 44,43" fill="#0f172a"/>
        <path d="M94 27h24m-6-5 6 5-6 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="132" y="5" width="76" height="44" rx="5" fill="url(#vpChk)" stroke="currentColor" stroke-opacity=".25"/>
        <polygon points="153,13 162,21 178,21 187,13 186,30 170,43 154,30" fill="var(--accent)"/>
        <polygon points="155,30 170,43 164,31" fill="#ffffff" fill-opacity=".88"/><polygon points="185,30 170,43 176,31" fill="#ffffff" fill-opacity=".88"/>
        <polygon points="168,39 172,39 170,43" fill="#0f172a"/>
      </svg>`
    },
    layers: {
      title: "Split into layers",
      desc: "Separates an inpainted empty background plus movable transparent object layers.",
      meta: "2K · High thinking",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <rect x="8" y="6" width="72" height="42" rx="5" fill="#94a3b8" fill-opacity=".2" stroke="currentColor" stroke-opacity=".25"/>
        <rect x="18" y="26" width="22" height="16" rx="2" fill="#475569"/>
        <circle cx="58" cy="24" r="9" fill="#64748b"/>
        <path d="M94 27h24m-6-5 6 5-6 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="134" y="22" width="54" height="24" rx="4" fill="#94a3b8" fill-opacity=".28" stroke="currentColor" stroke-opacity=".3"/>
        <rect x="145" y="14" width="54" height="24" rx="4" fill="var(--card)" fill-opacity=".9" stroke="var(--accent)" stroke-width="1.3"/>
        <rect x="151" y="21" width="16" height="11" rx="2" fill="var(--accent)" fill-opacity=".75"/>
        <rect x="156" y="6" width="54" height="24" rx="4" fill="var(--card)" fill-opacity=".92" stroke="var(--accent)" stroke-width="1.5" stroke-dasharray="3 2"/>
        <circle cx="192" cy="18" r="6" fill="var(--accent)"/>
      </svg>`
    },
    svg: {
      title: "Editable layered SVG",
      desc: "Converts diagrams and UI graphics into clean vector paths and live text.",
      meta: "Editable SVG + preview PNG",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <rect x="8" y="6" width="72" height="42" rx="5" fill="#94a3b8" fill-opacity=".22" stroke="currentColor" stroke-opacity=".25"/>
        <rect x="18" y="14" width="52" height="10" rx="2" fill="#64748b" fill-opacity=".55"/>
        <rect x="18" y="29" width="34" height="10" rx="2" fill="#64748b" fill-opacity=".35"/>
        <path d="M94 27h24m-6-5 6 5-6 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="134" y="6" width="74" height="42" rx="5" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4" stroke-dasharray="3 2"/>
        <rect x="131" y="3" width="6" height="6" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4"/>
        <rect x="205" y="3" width="6" height="6" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4"/>
        <rect x="131" y="45" width="6" height="6" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4"/>
        <rect x="205" y="45" width="6" height="6" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4"/>
        <text x="148" y="32" font-size="16" font-weight="700" fill="var(--text)" font-family="-apple-system,sans-serif">Aa</text>
        <line x1="173" y1="18" x2="173" y2="35" stroke="var(--accent)" stroke-width="1.8"/>
      </svg>`
    },
    upscale2k: {
      title: "Direct 2K upscale",
      desc: "Sharpens edges and fine texture while preserving exact composition.",
      meta: "0 thinking tokens · ~10s",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <rect x="10" y="6" width="68" height="42" rx="5" fill="#94a3b8" fill-opacity=".18" stroke="currentColor" stroke-opacity=".25"/>
        <path d="M22 40h8v-8h8v-8h8v-8h14v24H22Z" fill="#64748b" fill-opacity=".65"/>
        <path d="M94 27h24m-6-5 6 5-6 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="134" y="6" width="74" height="42" rx="5" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4"/>
        <path d="M144 40c10-20 26-26 42-26v26h-42Z" fill="var(--accent)" fill-opacity=".75"/>
        <rect x="176" y="10" width="26" height="14" rx="3" fill="var(--cta-bg)"/><text x="181" y="20" font-size="9" font-weight="700" fill="var(--cta-fg)" font-family="-apple-system,sans-serif">2K</text>
      </svg>`
    },
    upscale4k: {
      title: "Direct 4K upscale",
      desc: "Magnifies up to 4× per edge (16× pixels) with crisp edges and zero drift.",
      meta: "0 thinking tokens · ~12s",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <rect x="10" y="6" width="68" height="42" rx="5" fill="#94a3b8" fill-opacity=".18" stroke="currentColor" stroke-opacity=".25"/>
        <path d="M22 40h10v-10h10v-10h10v-6h8v26H22Z" fill="#64748b" fill-opacity=".65"/>
        <path d="M94 27h24m-6-5 6 5-6 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="134" y="6" width="74" height="42" rx="5" fill="var(--card)" stroke="var(--accent)" stroke-width="1.4"/>
        <path d="M144 40c10-22 28-28 48-28v28h-48Z" fill="var(--accent)"/>
        <rect x="176" y="10" width="26" height="14" rx="3" fill="var(--cta-bg)"/><text x="181" y="20" font-size="9" font-weight="700" fill="var(--cta-fg)" font-family="-apple-system,sans-serif">4K</text>
      </svg>`
    },
    mask: {
      title: "Binary mask brush (M)",
      desc: "Paint the exact area to regenerate; everything outside stays untouched.",
      meta: "Nano Banana 3 · Hatched preview",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <defs><pattern id="vpHatch" width="6" height="6" patternUnits="userSpaceOnUse"><rect width="6" height="6" fill="#d97706" fill-opacity=".28"/><path d="M0 6L6 0" stroke="#b45309" stroke-width="1.4"/></pattern></defs>
        <rect x="8" y="6" width="72" height="42" rx="5" fill="#94a3b8" fill-opacity=".2" stroke="currentColor" stroke-opacity=".25"/>
        <rect x="16" y="14" width="24" height="26" rx="3" fill="#475569" fill-opacity=".5"/>
        <rect x="44" y="14" width="28" height="26" rx="4" fill="url(#vpHatch)" stroke="#d97706" stroke-dasharray="3 2"/>
        <path d="M94 27h24m-6-5 6 5-6 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="134" y="6" width="74" height="42" rx="5" fill="#94a3b8" fill-opacity=".2" stroke="currentColor" stroke-opacity=".25"/>
        <rect x="142" y="14" width="24" height="26" rx="3" fill="#475569" fill-opacity=".5"/>
        <circle cx="185" cy="27" r="12" fill="var(--accent)"/>
      </svg>`
    },
    export: {
      title: "Export canvas PNG",
      desc: "Downloads your current layered or edited canvas straight from the browser.",
      meta: "Offline · $0 · Instant",
      art: `<svg width="216" height="54" viewBox="0 0 216 54" fill="none">
        <rect x="28" y="8" width="56" height="38" rx="5" fill="var(--card)" stroke="currentColor" stroke-opacity=".35"/>
        <path d="M98 27h22m-5-5 5 5-5 5" stroke="currentColor" stroke-opacity=".45" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="136" y="8" width="52" height="38" rx="5" fill="var(--panel)" stroke="var(--accent)" stroke-width="1.4"/>
        <path d="M162 17v14m-5-5 5 5 5-5" stroke="var(--accent)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <text x="150" y="42" font-size="9" font-weight="600" fill="var(--sub)" font-family="-apple-system,sans-serif">PNG</text>
      </svg>`
    }
  };

  function showVisionPop(el){
    const key = el && el.dataset && el.dataset.vtip;
    const tip = key && VISION_TIPS[key];
    if(!tip) return;
    hideVisionPop();
    vpopAnchor = el;
    el.setAttribute("aria-describedby", "visionPop");
    const pop = document.createElement("div");
    pop.id = "visionPop";
    pop.className = "vpop";
    pop.setAttribute("role", "tooltip");
    pop.innerHTML = `<div class="vpop-art">${tip.art}</div><div class="vpop-title">${esc(tip.title)}</div><div class="vpop-desc">${esc(tip.desc)}</div><span class="vpop-meta">${esc(tip.meta)}</span>`;
    document.body.appendChild(pop);
    const r = el.getBoundingClientRect(), pr = pop.getBoundingClientRect(), pad = 10;
    const left = Math.max(pad, Math.min(window.innerWidth - pr.width - pad, r.left + r.width/2 - pr.width/2));
    let top = r.top - pr.height - 8;
    if(top < pad) top = r.bottom + 8;
    if(top + pr.height > window.innerHeight - pad) top = Math.max(pad, window.innerHeight - pr.height - pad);
    pop.style.left = Math.round(left) + "px";
    pop.style.top = Math.round(top) + "px";
  }
  function hideVisionPop(){
    clearTimeout(vpopTimer); vpopTimer = null;
    if(vpopAnchor){ vpopAnchor.removeAttribute("aria-describedby"); vpopAnchor = null; }
    const old = $("visionPop"); if(old) old.remove();
  }
  function scheduleVisionPop(el, immediate){
    clearTimeout(vpopTimer);
    if(!el || !el.dataset || !el.dataset.vtip){ hideVisionPop(); return; }
    if(immediate) showVisionPop(el);
    else vpopTimer = setTimeout(()=>showVisionPop(el), 240);
  }
  function applyTheme(t, persist){
    S.theme = (t === "dark") ? "dark" : "light";
    if(document.documentElement) document.documentElement.setAttribute("data-theme", S.theme);
    if(persist) { try { localStorage.setItem("genimg_draw_theme", S.theme); } catch(e){} }
    const ico = S.theme === "dark"
      ? '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>'
      : '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>';
    for(const b of document.querySelectorAll('[data-act="toggleTheme"]')){
      b.innerHTML = ico;
      const lbl = S.theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
      b.title = lbl;
      b.setAttribute("aria-label", lbl);
    }
  }

  // ---------- static shell ----------
  function shell(){
    const providerNames={}; (BOOT.providerOrder||Object.keys(BOOT.providers||{})).forEach(p=>{providerNames[p]=(BOOT.providers[p]||{}).label||p;});
    const modelOpts = Object.keys(providerNames).map(provider=>{
      const opts=BOOT.models.filter(m=>m.provider===provider).map(m=>{
        const suffix=!m.enabled?" — unavailable":"";
        return `<option value="${esc(m.alias)}"${m.alias===S.model?" selected":""}${m.enabled?"":" disabled"}>${esc(m.label+suffix)}</option>`;
      }).join("");
      return opts?`<optgroup label="${esc(providerNames[provider])}">${opts}</optgroup>`:"";
    }).join("");
    $("app").innerHTML = `
      <header class="studiohead">
        <div class="headmain">
          <div class="brandmark">
            <span class="brandname">genimg</span>
            <span class="brandsub">Draw</span>
          </div>
          <div class="modelslot controlfield">
            <label class="toplbl" for="modelSel">Model</label>
            <select id="modelSel" style="width:100%" aria-describedby="modelNote">${modelOpts}</select>
            <div id="modelNote" class="modelnote" hidden></div>
          </div>
        </div>
        <div id="generationControls" class="controlpanel">
          <button id="controlsToggle" class="controltoggle" type="button" data-act="toggleControls" aria-expanded="true" aria-controls="paramControls"><span class="controltoggleinner"><span>Controls</span><span id="controlsIcon" aria-hidden="true"></span></span></button>
          <div id="paramControls" class="paramgrid"></div>
        </div>
        <div class="headutil">
          <button type="button" class="themebtn" data-act="toggleTheme" title="Switch theme" aria-label="Switch theme"></button>
        </div>
      </header>
      <div id="main" style="flex:1;display:flex;min-height:0;padding:12px 16px;gap:10px">
        <div id="srccol" style="display:flex"></div>
        <div id="studiogrid" style="flex:1;display:grid;gap:10px;min-height:0;min-width:0">
          <div class="card" style="padding:12px;display:flex;flex-direction:column;gap:8px;min-width:0">
            <div id="layerbar" hidden></div>
            <div class="canvasstage">
              <div id="toolbar" style="display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap"></div>
              <div id="cvwrap" style="position:relative;background:var(--cv-bg);border:1px solid var(--border);border-radius:8px;overflow:hidden;flex:1;min-height:320px">
                <canvas id="cv" style="position:absolute;inset:0;width:100%;height:100%;touch-action:none;cursor:crosshair"></canvas>
                <div class="zoompill">
                  <button class="icon" style="width:24px;height:24px;font-size:13px" data-act="zoomOut" title="Zoom out">−</button>
                  <button class="icon" id="zoompct" style="min-width:40px;height:24px;font-size:11px" data-act="zoomReset" title="Reset zoom (0)">100%</button>
                  <button class="icon" style="width:24px;height:24px;font-size:13px" data-act="zoomIn" title="Zoom in">＋</button>
                  <button class="icon" style="width:24px;height:24px;font-size:11.5px" data-act="shortcuts" title="Shortcuts (?)">?</button>
                  <button class="icon" style="width:24px;height:24px" data-act="zoomFit" title="Fit to content (F)" aria-label="Fit to content"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8V5a2 2 0 0 1 2-2h3"/><path d="M16 3h3a2 2 0 0 1 2 2v3"/><path d="M21 16v3a2 2 0 0 1-2 2h-3"/><path d="M8 21H5a2 2 0 0 1-2-2v-3"/><rect x="8" y="8" width="8" height="8" rx="1"/></svg></button>
                </div>
                <div id="hint" style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;pointer-events:none;padding:0 24px;text-align:center">
                  <div style="font-size:14px;font-weight:500;color:var(--sub)">Add, drop, or paste an image — or start sketching</div>
                  <div class="sub" style="font-size:12px;color:var(--faint);max-width:360px;line-height:1.5">Scroll to pan · ⌘/ctrl-scroll to zoom · Move (V) to arrange layers</div>
                </div>
              </div>
            </div>
            <div id="visionbar" hidden></div>
            <div class="composer">
              <div id="promptbox" style="display:flex;flex-direction:column;gap:6px"></div>
              <div class="composer-foot">
                <button id="generateBtn" class="genbtn" data-act="generate"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2L12 3z"/></svg><span>Generate</span><span id="costtext" style="font-weight:400;opacity:.75;font-size:12px"></span></button>
              </div>
            </div>
          </div>
          <div id="splith" data-act="split" style="cursor:col-resize;width:12px;margin:0 -3px;display:flex;align-items:center;justify-content:center;touch-action:none"><div style="width:3px;height:48px;background:var(--btnb);border-radius:2px"></div></div>
          <div id="traycol" style="display:flex;flex-direction:column;min-width:0;min-height:0"></div>
        </div>
      </div>
      <input type="file" id="fileIn" accept="image/*" multiple hidden>
      <div id="overlays"></div>`;
    // static listeners
    cv = $("cv");
    cv.addEventListener("pointerdown", pdown);
    cv.addEventListener("pointermove", pmove);
    cv.addEventListener("pointerup", pup);
    cv.addEventListener("pointerleave", pup);
    cv.addEventListener("wheel", onWheel, {passive:false});
    const wrap = $("cvwrap");
    wrap.addEventListener("dragover", e=>{e.preventDefault(); if(!S.dragActive){S.dragActive=true; wrap.style.borderColor="var(--accent)"; wrap.style.borderStyle="dashed";}});
    wrap.addEventListener("dragleave", ()=>{S.dragActive=false; wrap.style.borderColor="var(--border)"; wrap.style.borderStyle="solid";});
    wrap.addEventListener("drop", onDrop);
    $("modelSel").addEventListener("change", e=>selectModel(e.target.value));
    $("fileIn").addEventListener("change", e=>{ addFiles(Array.from(e.target.files||[]),null); e.target.value=""; });
    ro = new ResizeObserver(sizeCanvas); ro.observe(cv);
    applyTheme(S.theme, false);
    autoTray(false);
    renderTopbar(); renderToolbar(); renderLayers(); renderVisionBar(); renderPrompt(); renderCost(); renderTray(); renderSrc(); renderGrid();
    sizeCanvas();
  }

  // ---------- render pieces ----------
  function panelTopIcon(expanded){
    const chevron=expanded?'<path d="m9 15 3-3 3 3"/>':'<path d="m9 12 3 3 3-3"/>';
    return `<svg class="railicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="3" y1="9" x2="21" y2="9"/>${chevron}</svg>`;
  }
  function panelRightIcon(expanded){
    const chevron=expanded?'<path d="m9 9 3 3-3 3"/>':'<path d="m12 9-3 3 3 3"/>';
    return `<svg class="railicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="15" y1="3" x2="15" y2="21"/>${chevron}</svg>`;
  }
  function prettyControlValue(v){return v.charAt(0).toUpperCase()+v.slice(1);}
  function segmentedControl(key,label,options,value,fieldClass){
    return `<div class="controlfield ${fieldClass}"><span class="toplbl" id="${key}Label">${esc(label)}</span><div class="segctl" style="--segments:${options.length}" role="radiogroup" aria-labelledby="${key}Label">${options.map(v=>{const on=v===value;return `<button type="button" class="segopt ${on?'on':''}" role="radio" aria-checked="${on}" tabindex="${on?0:-1}" data-seg-key="${key}" data-seg-value="${esc(v)}">${esc(prettyControlValue(v))}</button>`;}).join("")}</div></div>`;
  }
  function controlFocusSnapshot(){
    const active=document.activeElement, controls=$("paramControls");
    if(!active||!controls?.contains(active))return null;
    if(active.id)return {id:active.id};
    if(active.dataset?.segKey)return {key:active.dataset.segKey,value:active.dataset.segValue};
    return null;
  }
  function restoreControlFocus(snapshot){
    if(!snapshot)return;
    const target=snapshot.id?$(snapshot.id):document.querySelector(`[data-seg-key="${snapshot.key}"][data-seg-value="${snapshot.value}"]`);
    target?.focus({preventScroll:true});
  }
  function renderControlsVisibility(){
    const panel=$("generationControls"), controls=$("paramControls"), toggle=$("controlsToggle");
    panel.classList.toggle("collapsed",S.controlsCollapsed);
    controls.hidden=S.controlsCollapsed;
    toggle.setAttribute("aria-expanded",String(!S.controlsCollapsed));
    toggle.title=S.controlsCollapsed?"Show generation controls":"Hide generation controls";
    $("controlsIcon").innerHTML=panelTopIcon(!S.controlsCollapsed);
  }
  // A caveat that changes what Generate does (the provider picks the model, why a model is
  // unavailable). Probe bookkeeping ("not probed yet", "generation verified") stays hidden.
  function modelNote(meta){
    const r=meta.reason||"";
    return r&&(meta.subscription||!meta.enabled)?r.charAt(0).toUpperCase()+r.slice(1):"";
  }
  function renderTopbar(){
    const focusSnapshot=controlFocusSnapshot();
    $("modelSel").value = S.model;
    const meta=MM[S.model]||{};
    const note=$("modelNote"), noteText=modelNote(meta);
    note.textContent=noteText; note.hidden=!noteText;
    // Reset an aspect this model lacks before the sizes are read: they depend on the aspect.
    const supportedAspects=meta.aspectOptions||[];
    if(S.aspect!=="auto"&&!supportedAspects.includes(S.aspect))S.aspect="auto";
    const qualities=meta.qualityOptions||[], resolutions=resolutionOptions(meta), thinking=meta.thinkingOptions||[];
    if(qualities.length&&!qualities.includes(S.quality))S.quality="medium";
    if(thinking.length&&!thinking.includes(S.thinking))S.thinking=thinking[0];
    const aspects=[["auto","Auto"]].concat(supportedAspects.map(a=>[a,a]));
    S.sizeControlKey=sizeControlKey(meta);
    $("paramControls").innerHTML =
      (qualities.length?segmentedControl("quality","Quality",qualities,S.quality,"qualityfield"):"")+
      (resolutions.length>1?segmentedControl("resolution","Image size",resolutions,selectedResolution(),"sizefield"):"")+
      `<div class="controlfield aspectfield"><label class="toplbl" for="aspectSel">Aspect ratio</label><select id="aspectSel" aria-label="Aspect ratio" style="width:100%">${aspects.map(a=>`<option value="${a[0]}"${S.aspect===a[0]?" selected":""}>${a[1]}</option>`).join("")}</select></div>`+
      (thinking.length?segmentedControl("thinking","Thinking",thinking,S.thinking,"thinkingfield"):"");
    renderControlsVisibility();
    const optionSets={quality:qualities,resolution:resolutions,thinking};
    const selectSegment=(key,value,focus=false)=>{
      S[key]=value;
      for(const button of document.querySelectorAll(`[data-seg-key="${key}"]`)){
        const on=button.dataset.segValue===value;
        button.classList.toggle("on",on); button.setAttribute("aria-checked",String(on)); button.tabIndex=on?0:-1;
      }
      renderCost();
      if(focus)document.querySelector(`[data-seg-key="${key}"][data-seg-value="${value}"]`)?.focus();
    };
    for(const button of document.querySelectorAll("[data-seg-key]")){
      button.addEventListener("click",()=>selectSegment(button.dataset.segKey,button.dataset.segValue));
      button.addEventListener("keydown",e=>{
        const key=button.dataset.segKey, options=optionSets[key]||[];
        let idx=options.indexOf(key==="resolution"?selectedResolution():S[key]);
        if(e.key==="ArrowRight"||e.key==="ArrowDown")idx=(idx+1)%options.length;
        else if(e.key==="ArrowLeft"||e.key==="ArrowUp")idx=(idx-1+options.length)%options.length;
        else if(e.key==="Home")idx=0;
        else if(e.key==="End")idx=options.length-1;
        else return;
        e.preventDefault(); selectSegment(key,options[idx],true);
      });
    }
    $("aspectSel").addEventListener("change",e=>{S.aspect=e.target.value;renderTopbar();renderCost();});
    const gen=$("generateBtn");
    if(gen){gen.disabled=!meta.enabled;gen.style.opacity=meta.enabled?"1":".45";gen.style.cursor=meta.enabled?"pointer":"not-allowed";gen.title=meta.enabled?"":"Selected model is unavailable";}
    restoreControlFocus(focusSnapshot);
  }
  function renderToolbar(){
    const meta=MM[S.model]||{};
    const tool=(t,svg,title,vtip)=>`<button class="tbtn ${S.tool===t?'on':''}" data-act="tool" data-tool="${t}"${vtip?` data-vtip="${vtip}"`:""} title="${title}">${svg}</button>`;
    const sw = SWATCHES.map(c=>`<button class="swatchbtn ${(S.color===c&&S.tool==='pen')?'on':''}" data-act="swatch" data-color="${c}" title="${c}" style="background:${c}"></button>`).join("");
    const customSel = (S.tool==='pen'&&S.color===S.customColor);
    const maskBtn = meta.maskEdit
      ? tool("mask",'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3" stroke-dasharray="4 3"/><circle cx="12" cy="12" r="4" fill="currentColor" fill-opacity=".3"/></svg>',"Mask brush (M) — paint exact edit region","mask")
      : "";
    const maskBadge = S.maskStrokes.length
      ? `<span class="maskbadge">${meta.maskEdit?'Mask':'No mask'} <button data-act="clearMask" title="Clear mask strokes" style="background:none;border:none;color:var(--sub);cursor:pointer;padding:0;font-size:11px">✕</button></span>`
      : "";
    $("toolbar").innerHTML = `
      <div class="grp">
        ${tool("move",'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="5 9 2 12 5 15"/><polyline points="9 5 12 2 15 5"/><polyline points="15 19 12 22 9 19"/><polyline points="19 9 22 12 19 15"/><line x1="2" y1="12" x2="22" y2="12"/><line x1="12" y1="2" x2="12" y2="22"/></svg>',"Move / select (V)")}
        ${tool("pen",'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>',"Pen (P)")}
        ${maskBtn}
        ${tool("eraser",'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21"/><path d="M22 21H7"/><path d="m5 11 9 9"/></svg>',"Eraser (E)")}
        ${tool("strokeDel",'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 5H9l-7 7 7 7h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2Z"/><line x1="18" y1="9" x2="12" y2="15"/><line x1="12" y1="9" x2="18" y2="15"/></svg>',"Trace eraser (D) — delete a whole stroke")}
      </div>
      <div class="swatches" style="display:flex;gap:5px;align-items:center">
        ${sw}
        <span style="position:relative;width:20px;height:20px;display:inline-block">
          <span style="position:absolute;inset:0;border-radius:5px;background:conic-gradient(#f00,#ff0,#0f0,#0ff,#00f,#f0f,#f00);border:2px solid ${customSel?'var(--text)':'var(--border)'};box-sizing:border-box"></span>
          <input type="color" value="${S.customColor}" data-act="custom" title="Any color" style="position:absolute;inset:0;opacity:0;width:100%;height:100%;cursor:pointer">
        </span>
      </div>
      <div class="grp" style="align-items:center;gap:1px">
        <button class="icon" style="width:22px;height:26px;font-size:13px;opacity:${S.brushLevel===0?.3:1}" data-act="brushDown" title="Thinner ([)">−</button>
        <span title="Brush ${S.brushLevel+1}/5" style="display:inline-block;width:18px;height:18px;position:relative"><span style="position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);width:${BRUSH_DOT[S.brushLevel]}px;height:${BRUSH_DOT[S.brushLevel]}px;border-radius:50%;background:${S.tool==='mask'?'#d97706':S.color}"></span></span>
        <button class="icon" style="width:22px;height:26px;font-size:13px;opacity:${S.brushLevel===4?.3:1}" data-act="brushUp" title="Thicker (])">＋</button>
      </div>
      <div class="grp">
        <button class="tbtn" data-act="addImage" title="Add image (or paste with ⌘V)" aria-label="Add image"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 5h6"/><path d="M19 2v6"/><path d="M21 11.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h7.5"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/><circle cx="9" cy="9" r="2"/></svg></button>
        <button class="tbtn" data-act="removeSel" title="Remove selected image (Delete)" aria-label="Remove selected image"${S.selectedId==null?" disabled":""}><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 5h6"/><path d="M21 11.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h7.5"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/><circle cx="9" cy="9" r="2"/></svg></button>
      </div>
      <div class="grp">
        <button class="tbtn" data-act="undo" title="Undo (⌘Z)"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"/></svg></button>
        <button class="tbtn" data-act="clear" title="Clear canvas"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/></svg></button>
      </div>
      ${maskBadge}`;
    cv.style.cursor = S.tool==="move" ? "default" : "crosshair";
  }
  function renderLayers(){
    const bar=$("layerbar"); if(!bar)return;
    if(S.items.length<2 && !S.items.some(it=>it.hidden)){ bar.hidden=true; bar.innerHTML=""; return; }
    bar.hidden=false;
    bar.className="layerbar";
    const chips=S.items.map((it,i)=>{
      const label=it.name||("Layer "+i);
      const cls=`layerchip ${S.selectedId===it.id?'sel':''} ${it.hidden?'off':''}`;
      return `<span class="${cls}" data-act="selectLayer" data-id="${it.id}"><button type="button" class="icon" style="width:16px;height:16px;font-size:11px" data-act="toggleLayer" data-id="${it.id}" title="${it.hidden?'Show layer':'Hide layer'}">${it.hidden?'○':'●'}</button><span>${esc(label)}</span></span>`;
    }).join("");
    bar.innerHTML=`<span class="barlbl">Layers</span>${chips}<span style="flex:1"></span><button type="button" class="microbtn" data-act="exportCanvas" data-vtip="export" ${hasVisibleContent()?'':'disabled'}>Export PNG</button>`;
  }
  function renderVisionBar(){
    const bar=$("visionbar"); if(!bar)return;
    const meta=MM[S.model]||{};
    const hasImg=hasVisibleContent();
    const icons={
      cutout:'<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3" stroke-dasharray="3 3"/><circle cx="12" cy="12" r="4"/></svg>',
      layers:'<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>',
      svg:'<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19l7-7 3 3-7 7-3-3z"/><path d="M18 13l-1.5-7.5L2 2l3.5 14.5L13 18l5-5z"/><circle cx="11" cy="11" r="2"/></svg>',
      upscale:'<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>',
      export:'<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>'
    };
    const mkBtn=(act,tipKey,ico,label,extraAttrs="")=>
      `<button type="button" class="vbtn" data-act="${act}" data-vtip="${tipKey}" ${extraAttrs} ${hasImg?'':'disabled'}><span class="vbtn-row">${ico}<span>${label}</span></span></button>`;
    const btns=[];
    if(meta.transparent) btns.push(mkBtn("visionCutout","cutout",icons.cutout,"Cutout"));
    if(meta.transparent) btns.push(mkBtn("visionLayers","layers",icons.layers,"Split layers"));
    if(meta.svgLayering) btns.push(mkBtn("visionSvg","svg",icons.svg,"Vector SVG"));
    const ups=meta.upscaleResolutions||[];
    if(ups.includes("2K")) btns.push(mkBtn("visionUpscale","upscale2k",icons.upscale,"Upscale 2K",'data-res="2K"'));
    if(ups.includes("4K")) btns.push(mkBtn("visionUpscale","upscale4k",icons.upscale,"Upscale 4K",'data-res="4K"'));
    if(!btns.length){ bar.hidden=true; bar.innerHTML=""; return; }
    bar.hidden=false;
    bar.className="visionbar";
    bar.innerHTML=`<span class="barlbl">Vision</span>${btns.join("")}<span style="flex:1"></span><button type="button" class="microbtn" data-act="exportCanvas" data-vtip="export" ${hasImg?'':'disabled'} style="height:26px;padding:0 8px;font-size:11px">PNG</button>`;
  }
  function renderPrompt(){
    const starters=(BOOT.promptStarters||[]).map((p,i)=>{
      const active=S.prompt.startsWith(p.prompt);
      return `<button class="promptchip ${active?'on':''}" data-act="promptStarter" data-idx="${i}" title="Use this prompt starter">${esc(p.label)}</button>`;
    }).join("");
    const defaultActive=S.prompt===BOOT.defaultPrompt;
    const exActive=Boolean(S.exampleBefore&&S.exampleAfter);
    const exBtnLabel=exActive?"✓ Before → After active":(S.exampleOpen?"▴ Before → After":"▸ Before → After");
    const exSlot=(side,val)=>{
      const filled=Boolean(val);
      return `<label class="exslot ${filled?'filled':''}" data-ex-drop="${side}" title="Click to choose or drop a raster image as ${side}">${filled?`<img src="${esc(val)}"><span style="font-size:10px">${side}</span>`:`<strong>${side}</strong><span>drop or click</span>`}<input type="file" accept="image/png,image/jpeg,image/webp,image/gif" data-act="exFile" data-side="${side}" style="display:none"></label>`;
    };
    const exDrawer=S.exampleOpen?`<div class="exdrawer">${exSlot("Before",S.exampleBefore)}<div style="display:flex;flex-direction:column;align-items:center;gap:4px;font-size:12px;color:var(--sub)"><span>→</span>${(S.exampleBefore||S.exampleAfter)?'<button type="button" class="microbtn" data-act="clearExample">Clear</button>':''}</div>${exSlot("After",S.exampleAfter)}</div>`:"";
    $("promptbox").innerHTML = `
      <div class="composer-top"><button data-act="togglePrompt" style="background:none;border:none;color:var(--sub);font-size:11.5px;font-weight:500;cursor:pointer;padding:0;text-align:left;margin-right:4px">${S.promptExpanded?"▴ Prompt":"▸ Prompt"}</button><button type="button" class="promptchip ${exActive?'on':''}" data-act="toggleExample" title="Pass a completed Before → After image pair as a 1-shot visual example">${exBtnLabel}</button>${starters}<button class="promptchip ${defaultActive?'on':''}" data-act="promptDefault" title="Restore the default annotation instructions">Default</button></div>
      ${exDrawer}
      ${S.promptExpanded?`<textarea id="promptta" rows="3" spellcheck="false" placeholder="Describe what to generate or edit…">${esc(S.prompt)}</textarea>`:""}`;
    const ta = $("promptta");
    if (ta) ta.addEventListener("input", e=>{ S.prompt = e.target.value; updatePromptChipState(); });
    for(const slot of document.querySelectorAll("[data-ex-drop]")){
      slot.addEventListener("dragover", e=>{e.preventDefault();});
      slot.addEventListener("drop", e=>{
        e.preventDefault(); e.stopPropagation();
        const side=slot.dataset.exDrop;
        const url=e.dataTransfer&&(e.dataTransfer.getData("text/plain")||e.dataTransfer.getData("text/uri-list"));
        if(url&&(url.indexOf("data:image/")===0||url.indexOf("/gen/")===0||url.indexOf("/src/")===0)){setExample(side,url);return;}
        const f=e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files[0];
        if(f&&f.type.startsWith("image/")){pickExampleFile(side,f);}
      });
    }
  }
  function isSvgRef(url){
    const lower=(url||"").split("?",1)[0].toLowerCase();
    return lower.endsWith(".svg")||lower.startsWith("data:image/svg+xml");
  }
  function pickExampleFile(side,file){
    if(!file)return;
    if((file.type||"").toLowerCase()==="image/svg+xml"||/\.svg$/i.test(file.name||"")){
      toast("1-shot examples must be raster PNG/JPEG/WebP/GIF, not SVG");
      return;
    }
    const rd=new FileReader(); rd.onload=()=>setExample(side,rd.result); rd.readAsDataURL(file);
  }
  function setExample(side,url){
    if(!url)return;
    if(isSvgRef(url)){ toast("1-shot examples must be raster PNG/JPEG/WebP/GIF, not SVG"); return; }
    if(side==="Before")S.exampleBefore=url; else S.exampleAfter=url;
    S.exampleOpen=true; renderPrompt();
    toast("1-shot "+side+" set");
  }
  function updatePromptChipState(){
    for(const button of document.querySelectorAll('[data-act="promptStarter"]')){
      const starter=(BOOT.promptStarters||[])[parseInt(button.dataset.idx,10)];
      button.classList.toggle("on",Boolean(starter&&S.prompt.startsWith(starter.prompt)));
    }
    document.querySelector('[data-act="promptDefault"]')?.classList.toggle("on",S.prompt===BOOT.defaultPrompt);
  }
  // A "Start with" chip swaps freely between templates, but asks before discarding typed text.
  function replacePrompt(text,label){
    const templates=(BOOT.promptStarters||[]).map(p=>p.prompt).concat(BOOT.defaultPrompt);
    if(S.prompt.trim()&&!templates.includes(S.prompt)&&!confirm(`Replace your prompt with the ${label} starter? What you typed will be lost.`))return false;
    S.prompt=text; S.promptExpanded=true; renderPrompt(); return true;
  }
  function renderCost(){ const el=$("costtext"); if(el) el.textContent = "· " + costEstimate(); }
  function nearestAspect(w,h,aspects){const options=aspects&&aspects.length?aspects:["1:1"];const r=h?w/h:1;let best=options[0],bd=1e9;for(const a of options){const parts=a.split(":").map(Number),ar=parts[0]/parts[1],d=Math.abs(ar-r);if(d<bd){bd=d;best=a;}}return best;}
  function renderGrid(){
    const g = $("studiogrid");
    if (S.trayCollapsed) g.style.gridTemplateColumns = "1fr 0 36px";
    else g.style.gridTemplateColumns = `minmax(280px,${S.splitPct}%) 14px minmax(220px,1fr)`;
    $("splith").style.display = S.trayCollapsed ? "none" : "flex";
  }
  function renderSrc(){
    const col = $("srccol");
    if (!BOOT.sources.length){ col.style.display="none"; return; }
    col.style.display="flex";
    if (S.srcCollapsed){
      col.innerHTML = `<button class="card srcrail" data-act="toggleSrc" title="Show source images"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="9" y1="3" x2="9" y2="21"/></svg><span>Sources · ${BOOT.sources.length}</span></button>`;
      return;
    }
    const thumbs = BOOT.sources.map(s=>`<div><img class="srcthumb" src="/src/${s.idx}" title="Click to load · drag onto canvas" data-act="srcLoad" data-drag="src" data-idx="${s.idx}" draggable="true"><div style="display:flex;align-items:center;gap:3px;margin-top:2px"><span style="font-size:10px;color:var(--sub);flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(s.name)}</span><button type="button" class="microbtn" data-act="setEx" data-side="Before" data-url="/src/${s.idx}" title="Use as 1-shot Before">B</button><button type="button" class="microbtn" data-act="setEx" data-side="After" data-url="/src/${s.idx}" title="Use as 1-shot After">A</button></div></div>`).join("");
    col.innerHTML = `<div class="srcpanel">
      <div style="display:flex;align-items:center;gap:6px">
        <span style="font-size:13px;font-weight:600;flex:1">Sources</span>
        <button class="icon" data-act="toggleSrc" title="Collapse" style="width:22px;height:22px;color:var(--sub)"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="9" y1="3" x2="9" y2="21"/></svg></button>
      </div>
      <div class="srclist">${thumbs}</div>
    </div>`;
  }
  async function loadHistory(){
    try{ const d=await apiJson("/history"); S.historyItems=d.items||[]; S.historyError=""; }
    catch(e){ S.historyItems=[]; S.historyError=e.message||String(e); }
    renderTray();
  }
  // Items for the Generated panel: session jobs, or (scope=all) in-flight jobs + the whole on-disk
  // history. Disk already holds completed session outputs, so drop done jobs to dedup.
  function trayItems(){
    const jobs=S.jobs.slice().sort((a,b)=>b.createdAt-a.createdAt);
    if(S.trayScope==="session"){
      const out=[];
      for(const j of jobs){
        if(j.status==="done"&&j.layers&&j.layers.length>1){
          j.layers.forEach((lf,idx)=>out.push({
            status:j.status,id:j.id,url:lf.url,fileName:lf.fileName,model:j.model,elapsed:j.elapsed,error:j.error,
            layers:idx===0?j.layers:null,session:true,
          }));
        } else {
          out.push({status:j.status,id:j.id,url:j.resultUrl,fileName:j.fileName,model:j.model,elapsed:j.elapsed,error:j.error,svgUrl:j.svgUrl,svgFiles:j.svgFiles,layers:j.layers,session:true});
        }
      }
      return out;
    }
    const live=jobs.filter(j=>j.status!=="done").map(j=>({status:j.status,id:j.id,model:j.model,elapsed:j.elapsed,error:j.error,session:true}));
    const hist=(S.historyItems||[]).map(h=>({status:"done",url:h.url,fileName:h.name,model:h.model,time:h.time,session:false}));
    return live.concat(hist);
  }
  function statusCard(i){
    if(i.status==="queued") return `<div class="card job" style="padding:10px"><div style="display:flex;align-items:center;gap:10px"><span style="width:18px;height:18px;border-radius:50%;border:2px dashed var(--btnb)"></span><span style="font-size:12px;color:var(--sub)">${esc(i.model||"")} · queued…</span></div></div>`;
    if(i.status==="running") return `<div class="card job" style="padding:10px"><div style="display:flex;align-items:center;gap:10px"><span style="width:18px;height:18px;border-radius:50%;border:2px solid var(--btnb);border-top-color:var(--accent);animation:spin 1s linear infinite"></span><span style="font-size:12px;color:var(--sub)">${esc(i.model||"")} · generating · <span data-elapsed="${i.id}">${Math.round(i.elapsed||0)}s</span></span></div></div>`;
    return `<div class="card job" style="padding:10px;border-color:rgba(255,107,107,.45)"><div style="display:flex;align-items:center;gap:8px"><span style="color:#ff6b6b;font-size:13px">⚠</span><span style="font-size:12px;color:#ff6b6b;font-weight:500;flex:1">generation failed</span><button data-act="retry" data-id="${i.id}" style="background:var(--btn);border:1px solid var(--btnb);color:var(--text);padding:4px 12px;border-radius:6px;font-size:11px;cursor:pointer">Retry</button></div><div style="font-size:11px;color:var(--sub);line-height:1.4;margin-top:6px;max-height:80px;overflow:auto;white-space:pre-wrap">${esc((i.error||"").slice(-240))}</div></div>`;
  }
  function rightMeta(i){
    if(i.session) return esc(i.model||"")+" · "+Math.round(i.elapsed||0)+"s";
    const parts=[]; if(i.model)parts.push(esc(i.model)); if(i.time)parts.push(esc((""+i.time).slice(0,16).replace("T"," ")));
    return parts.join(" · ");
  }
  function thumb(i,grid){ return `<img class="${grid?'g':''}" src="${esc(i.url)}" data-act="open" data-url="${esc(i.url)}" data-drag="img" draggable="true" title="${esc(i.fileName||'')} — click to enlarge · drag onto canvas">`; }
  function tweakBtn(i,compact){ return `<button data-act="tweak" data-url="${esc(i.url)}" title="Put on canvas to annotate" style="background:var(--btn);border:1px solid var(--btnb);color:var(--text);${compact?'width:22px;height:20px;padding:0':'padding:4px 12px'};font-size:11px;border-radius:6px;cursor:pointer;display:flex;align-items:center;justify-content:center;flex-shrink:0">✎${compact?'':' Tweak'}</button>`; }
  function doneListCard(i){
    const extras=[];
    if(i.svgFiles&&i.svgFiles.length>1){
      i.svgFiles.forEach((sf,idx)=>extras.push(`<a class="microbtn" href="${esc(sf.url)}" download="${esc(sf.fileName)}" title="Download SVG layer ${idx}">⬇ SVG ${idx+1}</a>`));
    } else if(i.svgUrl){
      extras.push(`<a class="microbtn" href="${esc(i.svgUrl)}" download="${esc(i.fileName||'diagram.svg')}" title="Download editable layered SVG">⬇ SVG</a>`);
    }
    if(i.layers&&i.layers.length>1) extras.push(`<button type="button" class="microbtn" data-act="loadLayers" data-id="${esc(i.id)}" title="Load all ${i.layers.length} layers stacked onto canvas">⧉ Load ${i.layers.length} layers</button>`);
    if(!isSvgRef(i.url)){
      extras.push(`<button type="button" class="microbtn" data-act="setEx" data-side="Before" data-url="${esc(i.url)}" title="Set as 1-shot Before">B</button>`);
      extras.push(`<button type="button" class="microbtn" data-act="setEx" data-side="After" data-url="${esc(i.url)}" title="Set as 1-shot After">A</button>`);
    }
    return `<div class="card job" style="padding:10px"><div style="display:flex;flex-direction:column;gap:8px">${thumb(i)}<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:11px;color:var(--sub)">${i.session?'<span style="color:var(--accent)">✓ saved</span>':''}<span style="flex:1;min-width:60px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(i.fileName||"")}</span><span style="white-space:nowrap">${rightMeta(i)}</span>${extras.join("")}${tweakBtn(i,false)}</div></div></div>`;
  }
  function doneGridCard(i){
    // Single-line footer — the file names are opaque ids, so we skip them in grid (still on
    // hover via the thumbnail title, and shown in list view). Just model + date/time + Tweak.
    return `<div class="card job" style="padding:6px;display:flex;flex-direction:column;gap:5px">${thumb(i,true)}<div style="display:flex;align-items:center;gap:4px;font-size:10px;color:var(--sub)"><span style="flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${i.session?'<span style="color:var(--accent)">✓ </span>':''}${rightMeta(i)}</span>${tweakBtn(i,true)}</div></div>`;
  }
  function renderTray(){
    const col = $("traycol");
    if (S.trayCollapsed){
      col.innerHTML = `<div class="trayframe"><button class="trayrail" data-act="toggleTray" title="Show generated images" aria-label="Show generated images">${panelRightIcon(false)}<span class="trayraillabel">Generated${S.jobs.length?" · "+S.jobs.length:""}</span></button></div>`;
      return;
    }
    const items=trayItems();
    const statusHtml=items.filter(i=>i.status!=="done").map(statusCard).join("");
    const done=items.filter(i=>i.status==="done");
    let doneHtml="";
    if(done.length){
      doneHtml = S.trayView==="grid"
        ? `<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;align-content:start">${done.map(doneGridCard).join("")}</div>`
        : `<div style="display:flex;flex-direction:column;gap:10px">${done.map(doneListCard).join("")}</div>`;
    }
    const empty = !statusHtml && !done.length;
    const emptyMsg = S.trayScope==="all"
      ? (S.historyError?esc(S.historyError):"No generations yet.<br>Results save to ~/.genimg/generations/.")
      : "Sketch or add an image, then press Generate.<br>Outputs appear here and save automatically.";
    const body = empty
      ? `<div style="flex:1;border:1px dashed var(--btnb);border-radius:12px;display:flex;align-items:center;justify-content:center;padding:24px;font-size:13px;color:var(--faint);text-align:center;line-height:1.6">${emptyMsg}</div>`
      : statusHtml + doneHtml;
    const seg=(label,val)=>`<button data-act="trayScope" data-scope="${val}" style="background:${S.trayScope===val?'var(--btnb)':'transparent'};border:none;color:var(--text);height:24px;padding:0 10px;border-radius:6px;font-size:11px;cursor:pointer;display:flex;align-items:center">${label}</button>`;
    const vbtn=(val,svg,title)=>`<button data-act="trayView" data-view="${val}" title="${title}" style="background:${S.trayView===val?'var(--btnb)':'transparent'};border:none;color:var(--text);width:26px;height:24px;border-radius:6px;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0">${svg}</button>`;
    const listIco='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>';
    const gridIco='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/></svg>';
    col.innerHTML = `<div class="trayframe expanded">
      <div class="traycontent">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:10px">
          <span style="font-size:13px;font-weight:600">Generated</span>
          <span style="font-size:11px;color:var(--sub);flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(BOOT.genDir||'')}">${esc(BOOT.genDir||"~/.genimg/generations/")}</span>
          <div class="grp" style="padding:2px;gap:2px" title="Session = this run · All = your whole ~/.genimg history">${seg("Session","session")}${seg("All","all")}</div>
          <div class="grp" style="padding:2px;gap:2px">${vbtn("list",listIco,"List view")}${vbtn("grid",gridIco,"Grid view")}</div>
        </div>
        <div style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:10px;min-height:0">${body}</div>
      </div>
      <button class="trayrail" data-act="toggleTray" title="Hide generated images" aria-label="Hide generated images">${panelRightIcon(true)}</button>
    </div>`;
  }
  function renderOverlays(){
    const parts=[];
    if (S.toast) parts.push(`<div style="position:fixed;bottom:20px;right:20px;background:var(--accent);color:#fff;padding:12px 24px;border-radius:8px;z-index:1000;font-size:14px;box-shadow:0 8px 24px rgba(0,0,0,.4);animation:toastin .25s ease">✓ ${esc(S.toast)}</div>`);
    if (S.shortcutsOpen){
      const rows=[["V","move / select"],["P","pen"],["M","mask brush (NB3 binary mask)"],["E","eraser"],["D","trace eraser — delete a stroke"],["[ ]","brush size"],["⌘Z","undo"],["delete","remove selected image"],["scroll","pan"],["⌘/ctrl-scroll","zoom at cursor"],["0","reset zoom"],["F","fit content"],["?","this sheet"]];
      parts.push(`<div data-act="closeShortcuts" style="position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:950;display:flex;align-items:center;justify-content:center"><div class="card" style="padding:20px 24px;min-width:340px"><div style="display:flex;align-items:center;gap:10px;margin-bottom:14px"><span style="font-size:14px;font-weight:600;flex:1">Keyboard shortcuts</span><span style="font-size:11px;color:var(--faint)">? toggle · esc close</span></div><div style="display:grid;grid-template-columns:auto 1fr;gap:8px 16px;font-size:13px">${rows.map(r=>`<span style="background:var(--btn);border:1px solid var(--btnb);border-radius:5px;padding:2px 8px;font-family:ui-monospace,Menlo,monospace;text-align:center">${esc(r[0])}</span><span style="color:var(--sub);align-self:center">${esc(r[1])}</span>`).join("")}</div></div></div>`);
    }
    if (S.lightbox) parts.push(`<div data-act="closeLightbox" style="position:fixed;inset:0;background:rgba(0,0,0,.82);z-index:900;display:flex;align-items:center;justify-content:center;cursor:zoom-out"><div style="width:82vw;height:82vh;border-radius:12px;background:#fff url('${S.lightbox}') center/contain no-repeat;box-shadow:0 24px 64px rgba(0,0,0,.6)"></div></div>`);
    $("overlays").innerHTML = parts.join("");
  }
  function toast(m){ S.toast=m; renderOverlays(); clearTimeout(toast._t); toast._t=setTimeout(()=>{S.toast="";renderOverlays();},2800); }

  // ---------- cost (mirrors genimg cost.py) ----------
  function selectedAspect(){
    if(S.aspect!=="auto")return S.aspect;
    const b=contentBounds();
    const aspects=(MM[S.model]||{}).aspectOptions||["1:1"];
    return b?nearestAspect((b[2]-b[0])+PAD*2,(b[3]-b[1])+PAD*2,aspects):"1:1";
  }
  function resolutionOptions(meta=MM[S.model]||{}){
    const all=meta.resolutionOptions||[], byAspect=meta.resolutionOptionsByAspect||{};
    return byAspect[selectedAspect()]||all;
  }
  function sizeControlKey(meta=MM[S.model]||{}){
    const byAspect=meta.resolutionOptionsByAspect||{}, options=resolutionOptions(meta);
    return (Object.keys(byAspect).length?selectedAspect()+"|":"")+options.join(",");
  }
  // S.resolution is the user's pick and is never overwritten. The size sent and priced is derived
  // from it: the pick while this model and aspect allow it, else the nearest allowed size.
  const RES_ORDER=["512","1K","2K","4K","8K"];
  function selectedResolution(){
    const options=resolutionOptions();
    if(!options.length)return null;
    if(options.includes(S.resolution))return S.resolution;
    const want=RES_ORDER.indexOf(S.resolution), gap=r=>Math.abs(RES_ORDER.indexOf(r)-want);
    return options.reduce((best,r)=>gap(r)<=gap(best)?r:best);  // ascending options: a tie goes to the larger
  }
  const providerLabel=(p)=>((BOOT.providers||{})[p]||{}).label;
  function costEstimate(){
    const meta=MM[S.model]||{};
    if (meta.subscription) return (providerLabel(meta.provider)||"Subscription")+" · model/size automatic";
    // prices: quality ("" when n/a) → resolution ("" when n/a) → USD, built server-side per model;
    // a "resolution|aspect" key overrides the default-aspect figure where size changes the price.
    const byQ=meta.prices||{}, row=byQ[(meta.qualityOptions||[]).length?S.quality:""]||{};
    const res=(meta.resolutionOptions||[]).length?selectedResolution():"";
    let usd=row[res+"|"+selectedAspect()]; if(usd==null) usd=row[res]; if(usd==null) usd=row["1K"]; if(usd==null) usd=row[""];
    if(usd==null) return "cost unknown";
    return "~$"+usd.toFixed(3).replace(/0+$/,"").replace(/\.$/,".0");
  }

  // ---------- canvas world ----------
  function sizeCanvas(){
    if(!cv) return;
    // When the canvas grows or shrinks (a panel opens or closes, the iPad rotates): a view the
    // user never panned or zoomed refits its content; otherwise keep the point at its centre
    // where it was, so a centred drawing stays centred.
    const cw=cv.clientWidth, ch=cv.clientHeight;
    const resized=Boolean(cvSize&&cw&&ch&&(cw!==cvSize[0]||ch!==cvSize[1]));
    const refit=resized&&!S.viewTouched&&!drawing&&hasContent();
    if(resized&&!refit) S.view={...S.view,x:S.view.x+(cw-cvSize[0])/2,y:S.view.y+(ch-cvSize[1])/2};
    if(cw&&ch) cvSize=[cw,ch];
    const dpr=window.devicePixelRatio||1;
    const w=Math.max(1,Math.round(cv.clientWidth*dpr)), h=Math.max(1,Math.round(cv.clientHeight*dpr));
    if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h;}
    if(refit) zoomFit(); else redraw();
  }
  // While nothing has been generated and the user has not opened or closed the Generated panel,
  // a portrait window (an upright iPad, a phone) keeps it folded so the canvas gets the width.
  function autoTray(render=true){
    if(!S.trayAuto||S.jobs.length)return;
    const fold=window.innerHeight>window.innerWidth;
    if(fold===S.trayCollapsed)return;
    S.trayCollapsed=fold;
    if(render){renderGrid();renderTray();}
  }
  function onWheel(e){
    e.preventDefault(); const v=S.view; S.viewTouched=true;
    if(e.ctrlKey||e.metaKey){
      const r=cv.getBoundingClientRect(), mx=e.clientX-r.left, my=e.clientY-r.top;
      const ns=Math.min(8,Math.max(.15,v.s*Math.exp(-e.deltaY*.0022))), k=ns/v.s;
      S.view={s:ns,x:mx-(mx-v.x)*k,y:my-(my-v.y)*k};
    } else { S.view={...v,x:v.x-e.deltaX,y:v.y-e.deltaY}; }
    updateZoom(); redraw();
  }
  function zoomAt(f){
    const v=S.view, mx=cv.clientWidth/2, my=cv.clientHeight/2; S.viewTouched=true;
    const ns=Math.min(8,Math.max(.15,v.s*f)), k=ns/v.s;
    S.view={s:ns,x:mx-(mx-v.x)*k,y:my-(my-v.y)*k}; updateZoom(); redraw();
  }
  function contentBounds(){
    let x1=Infinity,y1=Infinity,x2=-Infinity,y2=-Infinity;
    for(const it of S.items){if(it.hidden)continue;x1=Math.min(x1,it.x);y1=Math.min(y1,it.y);x2=Math.max(x2,it.x+it.w);y2=Math.max(y2,it.y+it.h);}
    // Expand strokes by their radius so edge marks aren't clipped and a perfectly
    // vertical/horizontal stroke still has non-zero extent (won't read as empty).
    for(const st of S.strokes) if(!st.erase){const r=Math.max(1,st.size); for(const p of st.pts){x1=Math.min(x1,p[0]-r);y1=Math.min(y1,p[1]-r);x2=Math.max(x2,p[0]+r);y2=Math.max(y2,p[1]+r);}}
    return x1===Infinity?null:[x1,y1,x2,y2];
  }
  function zoomFit(){
    S.viewTouched=false;
    const b=contentBounds();
    if(!b){S.view={x:0,y:0,s:1};updateZoom();redraw();return;}
    const m=48, s=Math.min(8,Math.max(.15,Math.min((cv.clientWidth-m*2)/(b[2]-b[0]),(cv.clientHeight-m*2)/(b[3]-b[1]))));
    S.view={s,x:(cv.clientWidth-(b[0]+b[2])*s)/2,y:(cv.clientHeight-(b[1]+b[3])*s)/2};
    if(cv.clientWidth&&cv.clientHeight) cvSize=[cv.clientWidth,cv.clientHeight]; // fitted to this size: a pending resize callback must not shift it again
    updateZoom(); redraw();
  }
  function updateZoom(){ const z=$("zoompct"); if(z) z.textContent=Math.round(S.view.s*100)+"%"; }
  function toWorld(e){ const r=cv.getBoundingClientRect(), v=S.view; return [((e.clientX-r.left)-v.x)/v.s, ((e.clientY-r.top)-v.y)/v.s]; }
  function selectModel(m){
    S.model=m;
    const sel=$("modelSel"); if(sel)sel.value=m;
    if(!(MM[S.model]||{}).maskEdit&&S.tool==="mask")setTool("move");
    renderTopbar(); renderToolbar(); renderVisionBar(); renderCost();
  }
  function hitItem(p){ for(let i=S.items.length-1;i>=0;i--){const it=S.items[i]; if(!it.hidden&&p[0]>=it.x&&p[0]<=it.x+it.w&&p[1]>=it.y&&p[1]<=it.y+it.h) return it;} return null; }
  function distToStroke(p,st){ let best=Infinity; const pts=st.pts; for(let i=0;i<pts.length-1;i++){const[x1,y1]=pts[i],[x2,y2]=pts[i+1],dx=x2-x1,dy=y2-y1,L2=dx*dx+dy*dy; let t=L2?((p[0]-x1)*dx+(p[1]-y1)*dy)/L2:0; t=Math.max(0,Math.min(1,t)); const ex=x1+dx*t-p[0],ey=y1+dy*t-p[1]; best=Math.min(best,ex*ex+ey*ey);} return Math.sqrt(best); }
  // One trace-eraser drag is one undoable action, however many strokes it deletes.
  function deleteAt(p){ const thr=12/S.view.s; const i=S.strokes.findIndex(st=>!st.erase&&distToStroke(p,st)<=Math.max(thr,st.size*2)); if(i>=0){deleting.removed.push({stroke:S.strokes[i],index:i});S.strokes.splice(i,1);canvasRev++;renderLayers();renderVisionBar();redraw();} }
  // Undo reverses the last stroke action: drawn, mask, or trace-erased strokes.
  function undo(){
    if(S.tool==="mask"&&S.maskStrokes.length){
      const removed=S.maskStrokes.pop();
      for(let k=S.history.length-1;k>=0;k--){if(S.history[k].type==="mask"&&S.history[k].stroke===removed){S.history.splice(k,1);break;}}
      canvasRev++; renderToolbar(); redraw(); return;
    }
    const a=S.history.pop(); if(!a)return;
    if(a.type==="mask"){const i=S.maskStrokes.lastIndexOf(a.stroke); if(i>=0)S.maskStrokes.splice(i,1);}
    else if(a.type==="stroke"){const i=S.strokes.lastIndexOf(a.stroke); if(i>=0)S.strokes.splice(i,1);}
    else for(let k=a.removed.length-1;k>=0;k--){const r=a.removed[k]; S.strokes.splice(Math.min(r.index,S.strokes.length),0,r.stroke);}
    canvasRev++; renderToolbar(); renderLayers(); renderVisionBar(); redraw();
  }
  function pdown(e){
    e.target.setPointerCapture(e.pointerId); const p=toWorld(e), v=S.view;
    if(e.button===1||S.tool==="move"){
      let it=null;
      if(e.button!==1){
        // Honor an explicitly selected visible layer when dragging overlapping aligned layers.
        const sel=S.selectedId!=null?S.items.find(x=>x.id===S.selectedId&&!x.hidden):null;
        if(sel&&p[0]>=sel.x&&p[0]<=sel.x+sel.w&&p[1]>=sel.y&&p[1]<=sel.y+sel.h) it=sel;
        else it=hitItem(p);
      }
      if(it){movingId=it.id;moveOff=[p[0]-it.x,p[1]-it.y]; if(S.selectedId!==it.id){S.selectedId=it.id;renderToolbar();renderLayers();redraw();}}
      else {panning={sx:e.clientX,sy:e.clientY,vx:v.x,vy:v.y}; if(S.selectedId!=null){S.selectedId=null;renderToolbar();renderLayers();redraw();}}
      return;
    }
    if(S.tool==="strokeDel"){deleting={type:"delete",removed:[]};deleteAt(p);return;}
    drawing=true; canvasRev++;
    if(S.tool==="mask"){
      cur={mask:true,size:BRUSH_PX[S.brushLevel]*4,pts:[p]};
    } else {
      cur={color:S.color,size:BRUSH_PX[S.brushLevel],erase:S.tool==="eraser",pts:[p]};
    }
    hideHint();
  }
  function pmove(e){
    if(panning){S.viewTouched=true;S.view={...S.view,x:panning.vx+(e.clientX-panning.sx),y:panning.vy+(e.clientY-panning.sy)};updateZoom();redraw();return;}
    if(movingId!=null){const p=toWorld(e); const it=S.items.find(i=>i.id===movingId); if(it){it.x=p[0]-moveOff[0];it.y=p[1]-moveOff[1];canvasRev++;redraw();} return;}
    if(deleting){deleteAt(toWorld(e));return;}
    if(!drawing||!cur)return; cur.pts.push(toWorld(e)); redraw();
  }
  function pup(){ panning=null;movingId=null; if(deleting){if(deleting.removed.length)S.history.push(deleting);deleting=null;return;} if(!drawing||!cur)return; drawing=false; const c=cur; cur=null; if(c.pts.length<2)c.pts.push([c.pts[0][0]+.5,c.pts[0][1]+.5]); canvasRev++; if(c.mask){S.maskStrokes.push(c);S.history.push({type:"mask",stroke:c});renderToolbar();} else {S.strokes.push(c);S.history.push({type:"stroke",stroke:c});renderLayers();renderVisionBar();} redraw(); }
  function applyStroke(ctx,st){ ctx.globalCompositeOperation=st.erase?"destination-out":"source-over"; ctx.strokeStyle=st.color; ctx.lineWidth=st.erase?st.size*3:st.size; ctx.lineCap="round"; ctx.lineJoin="round"; }
  function strokePath(ctx,st){ ctx.beginPath(); ctx.moveTo(st.pts[0][0],st.pts[0][1]); for(let i=1;i<st.pts.length;i++)ctx.lineTo(st.pts[i][0],st.pts[i][1]); ctx.stroke(); }
  function maskHatchPattern(ctx){
    if(maskPat)return maskPat;
    const p=document.createElement("canvas"); p.width=12; p.height=12;
    const pc=p.getContext("2d");
    pc.fillStyle="rgba(217,119,6,0.34)"; pc.fillRect(0,0,12,12);
    pc.strokeStyle="rgba(180,83,9,0.72)"; pc.lineWidth=2;
    pc.beginPath(); pc.moveTo(0,12); pc.lineTo(12,0); pc.stroke();
    maskPat=ctx.createPattern(p,"repeat");
    return maskPat;
  }
  function redraw(){
    if(!cv)return; const ctx=cv.getContext("2d"), dpr=window.devicePixelRatio||1, v=S.view;
    ctx.setTransform(1,0,0,1,0,0); ctx.fillStyle="#fff"; ctx.fillRect(0,0,cv.width,cv.height);
    const step=28*v.s*dpr;
    if(step>9){ctx.fillStyle="rgba(0,0,0,0.07)"; const ox=((v.x*dpr)%step+step)%step, oy=((v.y*dpr)%step+step)%step; for(let x=ox;x<cv.width;x+=step)for(let y=oy;y<cv.height;y+=step)ctx.fillRect(x,y,2,2);}
    ctx.setTransform(dpr*v.s,0,0,dpr*v.s,dpr*v.x,dpr*v.y);
    for(const it of S.items){if(it.hidden)continue;const img=IMGS[it.id]; if(img)ctx.drawImage(img,it.x,it.y,it.w,it.h);}
    if(!off)off=document.createElement("canvas");
    if(off.width!==cv.width||off.height!==cv.height){off.width=cv.width;off.height=cv.height;}
    const octx=off.getContext("2d"); octx.setTransform(1,0,0,1,0,0); octx.clearRect(0,0,off.width,off.height);
    octx.setTransform(dpr*v.s,0,0,dpr*v.s,dpr*v.x,dpr*v.y);
    const all=(cur&&!cur.mask)?S.strokes.concat([cur]):S.strokes;
    for(const st of all){applyStroke(octx,st);strokePath(octx,st);}
    octx.globalCompositeOperation="source-over";
    ctx.setTransform(1,0,0,1,0,0); ctx.drawImage(off,0,0);
    // Draw hatched binary-mask preview overlay on top of the canvas (never flattened into the base image).
    const allMask=(cur&&cur.mask)?S.maskStrokes.concat([cur]):S.maskStrokes;
    if(allMask.length){
      if(!maskOff)maskOff=document.createElement("canvas");
      if(maskOff.width!==cv.width||maskOff.height!==cv.height){maskOff.width=cv.width;maskOff.height=cv.height;}
      const mctx=maskOff.getContext("2d"); mctx.setTransform(1,0,0,1,0,0); mctx.clearRect(0,0,maskOff.width,maskOff.height);
      mctx.setTransform(dpr*v.s,0,0,dpr*v.s,dpr*v.x,dpr*v.y);
      mctx.strokeStyle="#fff"; mctx.lineCap="round"; mctx.lineJoin="round";
      for(const ms of allMask){mctx.lineWidth=ms.size;strokePath(mctx,ms);}
      mctx.globalCompositeOperation="source-in";
      mctx.setTransform(1,0,0,1,0,0);
      mctx.fillStyle=maskHatchPattern(mctx); mctx.fillRect(0,0,maskOff.width,maskOff.height);
      mctx.globalCompositeOperation="source-over";
      ctx.setTransform(1,0,0,1,0,0); ctx.drawImage(maskOff,0,0);
    }
    const sel=S.items.find(it=>it.id===S.selectedId&&!it.hidden);
    if(sel){const ac=(window.getComputedStyle&&$("app"))?getComputedStyle($("app")).getPropertyValue("--accent").trim():""; ctx.setTransform(dpr*v.s,0,0,dpr*v.s,dpr*v.x,dpr*v.y);ctx.strokeStyle=ac||"#2563eb";ctx.lineWidth=1.5/v.s;ctx.setLineDash([6/v.s,4/v.s]);ctx.strokeRect(sel.x,sel.y,sel.w,sel.h);ctx.setLineDash([]);ctx.setTransform(1,0,0,1,0,0);}
    if(sizeControlKey()!==S.sizeControlKey)renderTopbar();
    renderCost();  // aspect can change the OpenAI estimate and valid size points
  }
  function hideHint(){ const h=$("hint"); if(h&&(S.items.length||S.strokes.length||cur)) h.style.display="none"; }
  // Drawing tools drop the image selection, so Backspace in Pen mode can't delete the photo.
  function setTool(t){ S.tool=t; if(t!=="move")S.selectedId=null; renderToolbar(); renderLayers(); redraw(); }

  // ---------- images ----------
  function addImage(url, at, fit, opts){
    canvasRev++;
    const img=new Image();
    img.onload=()=>{
      canvasRev++;
      const id=++_iid; IMGS[id]=img;
      let w=img.naturalWidth,h=img.naturalHeight; const sc=Math.min(1,640/Math.max(w,h)); w*=sc; h*=sc;
      let cx,cy;
      if(at){cx=at[0];cy=at[1];} else {const v=S.view; cx=cv?(cv.clientWidth/2-v.x)/v.s:0; cy=cv?(cv.clientHeight/2-v.y)/v.s:0;}
      const x=(opts&&opts.x!=null)?opts.x:(cx-w/2), y=(opts&&opts.y!=null)?opts.y:(cy-h/2);
      const iw=(opts&&opts.w!=null)?opts.w:w, ih=(opts&&opts.h!=null)?opts.h:h;
      const name=(opts&&opts.name)||("Image "+id);
      S.items.push({id,url,x,y,w:iw,h:ih,name,hidden:false}); S.selectedId=id; S.tool="move";
      renderToolbar(); renderLayers(); renderVisionBar(); hideHint(); if(fit)zoomFit(); else redraw();
    };
    img.src=url;
  }
  function loadLayeredResult(jobId){
    const job=S.jobs.find(j=>j.id===jobId);
    if(!job||!job.layers||!job.layers.length)return;
    if(hasContent()&&!confirm(`Replace the canvas with ${job.layers.length} decomposed layers? Your current canvas will be replaced.`))return;
    // Stage all layer loads before touching existing canvas state; abort if user edits canvas mid-load.
    const startRev=canvasRev;
    const loaded=new Array(job.layers.length);
    let pending=job.layers.length, failed=false;
    job.layers.forEach((layer,idx)=>{
      const img=new Image();
      img.onload=()=>{
        if(failed)return;
        loaded[idx]={img,layer};
        if(--pending===0){
          if(canvasRev!==startRev){
            toast("Cancelled layer load — canvas changed while loading");
            return;
          }
          canvasRev++;
          S.strokes=[]; S.maskStrokes=[]; S.items=[]; S.history=[]; S.selectedId=null;
          const first=loaded[0].img;
          let w=first.naturalWidth,h=first.naturalHeight; const sc=Math.min(1,640/Math.max(w,h)); w*=sc; h*=sc;
          const x=-w/2, y=-h/2;
          loaded.forEach((entry,i)=>{
            const id=++_iid; IMGS[id]=entry.img;
            S.items.push({id,url:entry.layer.url,x,y,w,h,name:i===0?"L0 Background":"L"+i+" Layer",hidden:false});
          });
          S.selectedId=S.items[S.items.length-1]?.id||null; S.tool="move";
          renderToolbar(); renderLayers(); renderVisionBar(); hideHint(); zoomFit();
          toast("Loaded "+loaded.length+" aligned layers — drag or hide them, then Export PNG");
        }
      };
      img.onerror=()=>{
        if(failed)return;
        failed=true;
        toast("Could not load layer "+(idx+1)+" — existing canvas kept");
      };
      img.src=layer.url;
    });
  }
  function onDrop(e){
    e.preventDefault(); S.dragActive=false; const wrap=$("cvwrap"); wrap.style.borderColor="var(--border)"; wrap.style.borderStyle="solid";
    const at=cv?toWorld(e):null;
    const url=e.dataTransfer&&(e.dataTransfer.getData("text/plain")||e.dataTransfer.getData("text/uri-list"));
    // Only same-origin/data URLs — cross-origin http images would taint the canvas and break toDataURL().
    if(url&&(url.indexOf("data:image/")===0||url.indexOf("/gen/")===0||url.indexOf("/src/")===0)){addImage(url,at);return;}
    addFiles((e.dataTransfer&&e.dataTransfer.files)?Array.from(e.dataTransfer.files):[],at);
  }
  // Image files from a drop, the Add image picker or a paste; each lands 40px further along
  // from `at` (a world point), or from the canvas centre.
  function addFiles(files,at){
    const v=S.view, base=at||(cv?[(cv.clientWidth/2-v.x)/v.s,(cv.clientHeight/2-v.y)/v.s]:[0,0]);
    files.filter(f=>f&&f.type.startsWith("image/")).forEach((f,i)=>{const rd=new FileReader();rd.onload=()=>addImage(rd.result,[base[0]+i*40,base[1]+i*40],false,{name:f.name});rd.readAsDataURL(f);});
  }
  function hasContent(){ return S.items.length>0||S.strokes.length>0||S.maskStrokes.length>0; }
  function hasVisibleContent(){ return S.items.some(it=>!it.hidden)||S.strokes.length>0; }
  function loadSource(idx){
    const name=(BOOT.sources[idx]||{}).name||"this image";
    if(hasContent()&&!confirm(`Replace the canvas with ${name}? Your drawing will be lost.`))return;
    canvasRev++; S.strokes=[]; S.maskStrokes=[]; S.items=[]; S.history=[]; S.selectedId=null; renderToolbar(); renderLayers(); addImage("/src/"+idx,null,true,{name});
  }

  const SERVER_UNREACHABLE = "Draw Studio server is no longer reachable. Relaunch `genimg draw`, then Retry.";
  async function apiJson(url,options){
    let r;
    try{r=await fetch(url,options);}
    catch(e){throw new Error(SERVER_UNREACHABLE);}
    let d;
    try{d=await r.json();}
    catch(e){throw new Error("Draw Studio server returned an invalid response (HTTP "+r.status+").");}
    if(!r.ok)throw new Error(d.error||("Draw Studio request failed (HTTP "+r.status+")."));
    return d;
  }

  // ---------- flatten + generate ----------
  function flatten(opts){
    const b=contentBounds(); if(!b)return null;
    const pad=(opts&&opts.noPad)?0:PAD;
    const x1=b[0]-pad, y1=b[1]-pad;
    const bw=Math.max(1,(b[2]-b[0])+pad*2), bh=Math.max(1,(b[3]-b[1])+pad*2);
    const maxEdge=(opts&&opts.maxEdge)||2048;
    let scale=Math.min(maxEdge,Math.max(bw,bh)*2)/Math.max(bw,bh);
    if(opts&&opts.nativeScale){
      // Preserve full source pixel resolution (e.g. for direct upscale or offline PNG export)
      // instead of shrinking 2K/4K sources to 1280px before upscaling.
      let want=scale;
      for(const it of S.items){
        if(it.hidden)continue;
        const img=IMGS[it.id];
        if(img&&it.w>0&&it.h>0) want=Math.max(want, img.naturalWidth/it.w, img.naturalHeight/it.h);
      }
      scale=Math.min(want, (opts.nativeMaxEdge||8192)/Math.max(bw,bh));
    }
    const c=document.createElement("canvas"); c.width=Math.max(1,Math.round(bw*scale)); c.height=Math.max(1,Math.round(bh*scale));
    const ctx=c.getContext("2d");
    if(!(opts&&opts.transparentBg)){ ctx.fillStyle="#fff"; ctx.fillRect(0,0,c.width,c.height); }
    ctx.setTransform(scale,0,0,scale,-x1*scale,-y1*scale);
    for(const it of S.items){if(it.hidden)continue;const img=IMGS[it.id]; if(img)ctx.drawImage(img,it.x,it.y,it.w,it.h);}
    const o=document.createElement("canvas"); o.width=c.width; o.height=c.height;
    const octx=o.getContext("2d"); octx.setTransform(scale,0,0,scale,-x1*scale,-y1*scale);
    for(const st of S.strokes){applyStroke(octx,st);strokePath(octx,st);}
    octx.globalCompositeOperation="source-over";
    ctx.setTransform(1,0,0,1,0,0); ctx.drawImage(o,0,0);
    let maskUrl=null;
    if(opts&&opts.includeMask&&S.maskStrokes.length){
      const mc=document.createElement("canvas"); mc.width=c.width; mc.height=c.height;
      const mctx=mc.getContext("2d"); mctx.fillStyle="#000"; mctx.fillRect(0,0,mc.width,mc.height);
      mctx.setTransform(scale,0,0,scale,-x1*scale,-y1*scale);
      mctx.strokeStyle="#fff"; mctx.lineCap="round"; mctx.lineJoin="round";
      for(const ms of S.maskStrokes){mctx.lineWidth=ms.size;strokePath(mctx,ms);}
      maskUrl=mc.toDataURL("image/png");
    }
    let hasAlpha=false;
    if(opts&&opts.transparentBg){
      const px=ctx.getImageData(0,0,c.width,c.height).data;
      for(let k=3;k<px.length;k+=4){ if(px[k]<255){ hasAlpha=true; break; } }
    }
    return {url:c.toDataURL("image/png"), maskUrl, w:c.width, h:c.height, hasAlpha};
  }
  function exportCanvasPng(){
    let flat=null;
    try{ flat=flatten({noPad:S.items.length>0&&S.strokes.length===0, transparentBg:true, nativeScale:true}); }
    catch(e){ toast("can't export canvas"); return; }
    if(!flat){ toast("nothing visible on canvas to export"); return; }
    const a=document.createElement("a"); a.href=flat.url; a.download="genimg-canvas.png"; a.click();
    toast("Downloaded recomposed PNG ($0)");
  }
  async function generate(overrides){
    const meta=MM[S.model]||{};
    if(!meta.enabled){toast("Selected model is unavailable");return;}
    const opts=overrides?{...overrides}:{};
    const maskApplicable=Boolean(!opts.upscale&&!opts.svg&&!opts.transparent&&!opts.noMask);
    if(maskApplicable&&S.maskStrokes.length&&!meta.maskEdit){
      toast("Clear the mask (✕) or switch to a mask-capable model (gdm:nb3) before generating");
      return;
    }
    const wantMask=Boolean(maskApplicable&&meta.maskEdit&&S.maskStrokes.length);
    let flat=null;
    try{ flat=flatten({includeMask:wantMask, maxEdge:wantMask?1920:2048, nativeScale:Boolean(opts.upscale), transparentBg:Boolean(opts.upscale), noPad:Boolean(opts.upscale||wantMask||opts.transparent||opts.svg||opts.noPad)}); }
    catch(e){ toast("can't export the canvas (a cross-origin image tainted it)"); return; }
    if(wantMask&&!flat){
      toast("Mask editing requires a visible image or drawing on the canvas"); return;
    }
    const prompt=(opts.prompt!=null)?opts.prompt:S.prompt;
    if(!opts.upscale&&!flat&&(!prompt.trim()||prompt===BOOT.defaultPrompt)){
      S.prompt=""; S.promptExpanded=true; renderPrompt();
      requestAnimationFrame(()=>$("promptta")?.focus());
      toast("Describe the first image to generate"); return;
    }
    if(!opts.upscale&&!opts.noExamples&&((S.exampleBefore&&!S.exampleAfter)||(!S.exampleBefore&&S.exampleAfter))){
      S.exampleOpen=true; renderPrompt();
      toast("1-shot pair needs both Before and After images"); return;
    }
    const payload={
      image:flat?flat.url:null,
      prompt,
      model:S.model,
      quality:(meta.qualityOptions||[]).includes(S.quality)?S.quality:null,
      resolution:(opts.resolution!=null)?opts.resolution:selectedResolution(),
      aspect:S.aspect==="auto"?null:S.aspect,
      thinking:(opts.thinking!=null)?opts.thinking:((meta.thinkingOptions||[]).includes(S.thinking)?S.thinking:null),
      w:flat?flat.w:1024,
      h:flat?flat.h:1024,
    };
    if(wantMask&&flat&&flat.maskUrl) payload.mask=flat.maskUrl;
    if(opts.transparent || (opts.upscale&&flat&&flat.hasAlpha&&meta.transparent)) payload.transparent=true;
    if(opts.svg) payload.svg=true;
    if(opts.upscale) payload.upscale=true;
    if(!opts.upscale&&!opts.noExamples&&S.exampleBefore&&S.exampleAfter){
      payload.exampleBefore=S.exampleBefore;
      payload.exampleAfter=S.exampleAfter;
    }
    try{
      const d=await apiJson("/generate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      S.jobs.push({id:d.job_id,model:S.model,overrides:opts,status:"queued",createdAt:Date.now()});
    }catch(err){ S.jobs.push({id:"e"+(++_jid),model:S.model,overrides:opts,status:"error",error:err.message||String(err),createdAt:Date.now()}); }
    // Open Generated either way: a failed request shows its reason and Retry there.
    if(S.trayCollapsed){S.trayCollapsed=false;renderGrid();}
    renderTray();
  }
  function retry(jid){ const j=S.jobs.find(x=>x.id===jid); const m=j?j.model:S.model; selectModel(m); generate(j&&j.overrides); }

  // ---------- poll loop ----------
  setInterval(async ()=>{
    const live=S.jobs.filter(j=>j.status==="queued"||j.status==="running");
    if(!live.length)return;
    let dirty=false;
    await Promise.all(live.map(async j=>{
      try{
        const s=await apiJson("/status/"+j.id); j.pollFailures=0;
        if(s.status==="running"){ if(j.status!=="running")dirty=true; j.status="running"; j.elapsed=s.elapsed; }
        else if(s.status==="done"){ j.status="done"; j.elapsed=s.elapsed; j.resultUrl=s.resultUrl; j.fileName=s.fileName; j.svgUrl=s.svgUrl||null; j.svgFiles=s.svgFiles||null; j.layers=s.layers||null; dirty=true; toast("Saved → ~/.genimg/generations/"+s.fileName); }
        else if(s.status==="error"){ j.status="error"; j.error=s.error; dirty=true; }
        else if(s.status==="unknown"){ j.status="error"; j.error="job lost"; dirty=true; }
      }catch(e){
        j.pollFailures=(j.pollFailures||0)+1;
        if(j.pollFailures>=2){j.status="error";j.error=e.message||String(e);dirty=true;}
      }
    }));
    if(dirty){ if(S.trayScope==="all")loadHistory(); else renderTray(); }
    else for(const j of live){const el=document.querySelector('[data-elapsed="'+j.id+'"]'); if(el)el.textContent=Math.round(j.elapsed||0)+"s";}
  },1000);

  // ---------- event delegation ----------
  document.addEventListener("click",(e)=>{
    const t=e.target.closest("[data-act]"); if(!t)return;
    const a=t.dataset.act;
    if(a==="tool"){setTool(t.dataset.tool);}
    else if(a==="swatch"){S.color=t.dataset.color;setTool("pen");}
    else if(a==="brushDown"){S.brushLevel=Math.max(0,S.brushLevel-1);renderToolbar();}
    else if(a==="brushUp"){S.brushLevel=Math.min(4,S.brushLevel+1);renderToolbar();}
    else if(a==="undo"){undo();}
    else if(a==="addImage"){$("fileIn").click();}
    else if(a==="clearMask"){S.maskStrokes=[];S.history=S.history.filter(h=>h.type!=="mask");canvasRev++;renderToolbar();redraw();}
    else if(a==="clear"){if(hasContent()&&!confirm("Clear the canvas? Your drawing will be lost."))return;canvasRev++;S.strokes=[];S.maskStrokes=[];S.items=[];S.history=[];S.selectedId=null;renderToolbar();renderLayers();renderVisionBar();redraw();const h=$("hint");if(h)h.style.display="flex";}
    else if(a==="removeSel"){S.items=S.items.filter(it=>it.id!==S.selectedId);S.selectedId=null;canvasRev++;renderToolbar();renderLayers();renderVisionBar();redraw();}
    else if(a==="toggleLayer"){e.stopPropagation();const id=parseInt(t.dataset.id,10);const it=S.items.find(x=>x.id===id);if(it){it.hidden=!it.hidden;canvasRev++;renderLayers();renderVisionBar();redraw();}}
    else if(a==="selectLayer"){const id=parseInt(t.dataset.id,10);S.selectedId=id;S.tool="move";renderToolbar();renderLayers();redraw();}
    else if(a==="exportCanvas"){exportCanvasPng();}
    else if(a==="loadLayers"){loadLayeredResult(t.dataset.id);}
    else if(a==="toggleExample"){S.exampleOpen=!S.exampleOpen;renderPrompt();}
    else if(a==="clearExample"){S.exampleBefore=null;S.exampleAfter=null;renderPrompt();}
    else if(a==="setEx"){setExample(t.dataset.side,t.dataset.url);}
    else if(a==="visionCutout"){generate({transparent:true,noMask:true,noExamples:true,prompt:"Extract ONLY the main subject onto a fully transparent background with clean anti-aliased edges and no background color."});}
    else if(a==="visionLayers"){generate({noMask:true,noExamples:true,thinking:"high",resolution:"2K",prompt:"Decompose this scene into aligned layers in order: Layer 0 = opaque inpainted empty background with all foreground objects cleanly removed; subsequent layers = each distinct foreground object with its soft contact shadow on a transparent background. Preserve exact framing and pixel alignment across every layer."});}
    else if(a==="visionSvg"){generate({svg:true,noMask:true,noExamples:true,prompt:"Convert this graphic into a clean, faithful editable layered SVG with semantic groups and live editable text elements for every label."});}
    else if(a==="visionUpscale"){generate({upscale:true,resolution:t.dataset.res||"4K",prompt:""});}
    else if(a==="zoomIn"){zoomAt(1.25);} else if(a==="zoomOut"){zoomAt(.8);}
    else if(a==="zoomReset"){S.view={x:0,y:0,s:1};S.viewTouched=true;updateZoom();redraw();} else if(a==="zoomFit"){zoomFit();}
    else if(a==="shortcuts"){S.shortcutsOpen=!S.shortcutsOpen;renderOverlays();}
    else if(a==="closeShortcuts"){S.shortcutsOpen=false;renderOverlays();}
    else if(a==="closeLightbox"){S.lightbox=null;renderOverlays();}
    else if(a==="togglePrompt"){S.promptExpanded=!S.promptExpanded;renderPrompt();}
    else if(a==="promptStarter"){
      const p=(BOOT.promptStarters||[])[parseInt(t.dataset.idx,10)];
      if(p&&replacePrompt(p.prompt,p.label)){requestAnimationFrame(()=>{const ta=$("promptta");if(ta){ta.focus();ta.setSelectionRange(ta.value.length,ta.value.length);}});}
    }
    else if(a==="promptDefault"){if(replacePrompt(BOOT.defaultPrompt,"Default"))requestAnimationFrame(()=>$("promptta")?.focus());}
    else if(a==="toggleControls"){S.controlsCollapsed=!S.controlsCollapsed;renderControlsVisibility();}
    else if(a==="generate"){generate();}
    else if(a==="toggleTray"){S.trayAuto=false;S.trayCollapsed=!S.trayCollapsed;renderGrid();renderTray();}
    else if(a==="toggleSrc"){S.srcCollapsed=!S.srcCollapsed;renderSrc();}
    else if(a==="srcLoad"){loadSource(parseInt(t.dataset.idx,10));}
    else if(a==="trayScope"){S.trayScope=t.dataset.scope; if(S.trayScope==="all")loadHistory(); else renderTray();}
    else if(a==="trayView"){S.trayView=t.dataset.view; renderTray();}
    else if(a==="open"){S.lightbox=t.dataset.url;renderOverlays();}
    else if(a==="tweak"){addImage(t.dataset.url);}
    else if(a==="retry"){retry(t.dataset.id);}
    else if(a==="toggleTheme"){applyTheme(S.theme==="dark"?"light":"dark", true);}
  });
  document.addEventListener("pointerover",(e)=>{
    if(e.pointerType==="touch") return;
    const btn=e.target&&e.target.closest&&e.target.closest("[data-vtip]");
    if(btn&&btn!==vpopAnchor) scheduleVisionPop(btn,false);
  });
  document.addEventListener("pointerout",(e)=>{
    const btn=e.target&&e.target.closest&&e.target.closest("[data-vtip]");
    if(btn&&(!e.relatedTarget||!btn.contains(e.relatedTarget))) hideVisionPop();
  });
  document.addEventListener("focusin",(e)=>{
    const btn=e.target&&e.target.closest&&e.target.closest("[data-vtip]");
    if(!btn) return;
    let kb=true; try{ kb=btn.matches(":focus-visible"); }catch(_){}
    if(kb) scheduleVisionPop(btn,true);
  });
  document.addEventListener("focusout",(e)=>{
    if(e.target&&e.target.closest&&e.target.closest("[data-vtip]")) hideVisionPop();
  });
  document.addEventListener("pointerdown",()=>{ hideVisionPop(); });
  window.addEventListener("scroll",()=>{ if(vpopAnchor) hideVisionPop(); }, true);
  document.addEventListener("change",(e)=>{
    if(e.target.dataset&&e.target.dataset.act==="custom"){S.customColor=e.target.value;S.color=e.target.value;setTool("pen");}
    else if(e.target.dataset&&e.target.dataset.act==="exFile"){
      const f=e.target.files&&e.target.files[0]; if(!f)return;
      pickExampleFile(e.target.dataset.side, f);
    }
  });
  document.addEventListener("dragstart",(e)=>{ const t=e.target.closest("[data-drag]"); if(!t)return; const url=t.getAttribute("src")||t.dataset.url; if(url){e.dataTransfer.setData("text/plain",url);e.dataTransfer.effectAllowed="copy";} });
  document.addEventListener("pointerdown",(e)=>{
    const t=e.target.closest&&e.target.closest('[data-act="split"]'); if(!t)return;
    e.preventDefault(); const grid=$("studiogrid"), rect=grid.getBoundingClientRect();
    const mv=(ev)=>{let pct=(ev.clientX-rect.left)/rect.width*100;pct=Math.max(28,Math.min(78,pct));S.splitPct=Math.round(pct*10)/10;renderGrid();};
    const up=()=>{window.removeEventListener("pointermove",mv);window.removeEventListener("pointerup",up);};
    window.addEventListener("pointermove",mv);window.addEventListener("pointerup",up);
  });
  window.addEventListener("keydown",(e)=>{
    const tag=(e.target&&e.target.tagName)||""; if(tag==="TEXTAREA"||tag==="INPUT"||tag==="SELECT")return;
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="z"){e.preventDefault();undo();return;}
    if((e.key==="Delete"||e.key==="Backspace")&&S.selectedId!=null){e.preventDefault();S.items=S.items.filter(it=>it.id!==S.selectedId);S.selectedId=null;canvasRev++;renderToolbar();renderLayers();renderVisionBar();redraw();return;}
    if(e.key==="Escape"){S.shortcutsOpen=false;S.lightbox=null;hideVisionPop();renderOverlays();return;}
    if(e.metaKey||e.ctrlKey||e.altKey)return;
    const k=e.key.toLowerCase();
    if(e.key==="?"){S.shortcutsOpen=!S.shortcutsOpen;renderOverlays();}
    else if(k==="v"){setTool("move");} else if(k==="p"){setTool("pen");}
    else if(k==="m"&&(MM[S.model]||{}).maskEdit){setTool("mask");}
    else if(k==="e"){setTool("eraser");} else if(k==="d"){setTool("strokeDel");}
    else if(k==="["){S.brushLevel=Math.max(0,S.brushLevel-1);renderToolbar();} else if(k==="]"){S.brushLevel=Math.min(4,S.brushLevel+1);renderToolbar();}
    else if(k==="0"){S.view={x:0,y:0,s:1};S.viewTouched=true;updateZoom();redraw();} else if(k==="f"){zoomFit();}
  });
  // ⌘V / Ctrl+V with an image on the clipboard puts it on the canvas; a text paste is left alone.
  document.addEventListener("paste",(e)=>{
    const items=e.clipboardData?Array.from(e.clipboardData.items||[]):[];
    const files=items.filter(i=>i.kind==="file"&&i.type.startsWith("image/")).map(i=>i.getAsFile()).filter(Boolean);
    if(!files.length)return;
    e.preventDefault(); addFiles(files,null);
  });
  window.addEventListener("resize",()=>{hideVisionPop();autoTray();sizeCanvas();});
  // The canvas lives only in this tab: warn before a reload or close discards it.
  window.addEventListener("beforeunload",(e)=>{ if(hasContent()){e.preventDefault();e.returnValue="";} });

  shell();
})();
</script></body></html>"""
