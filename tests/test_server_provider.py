"""End-to-end and unit tests for the self-hosted OpenAI-compatible server provider (#138).

A real threaded local HTTP server (127.0.0.1, ephemeral port) mimics stable-diffusion.cpp's
`sd-server` as observed in the spike:
  - POST /v1/images/generations → {"created", "data": [{"b64_json"}], "generation_info"} (no usage)
  - POST /v1/images/edits       → multipart/form-data with one or more `image` / `image[]` parts
  - GET  /v1/models             → {"data": [{"id": "sd-cpp-local"}]}
  - Bad request                 → HTTP 400 {"error": "prompt required"}

Tests drive genimg's real CLI and provider through the real OpenAI Python SDK against it.
"""
from __future__ import annotations

import base64
import io
import json
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import default as email_default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from PIL import Image
from sdk_http import httpx
from typer.testing import CliRunner

from genimg import cli, config, discovery, history, metadata, registry, setup
from genimg.auth import codex as auth_codex
from genimg.auth import google as auth_google
from genimg.auth import openai as auth_openai
from genimg.auth import server as auth_server
from genimg.history_view import HistoryImage, HistoryViewApp
from genimg.interfaces import GenerateRequest, ProbeResult
from genimg.providers import openai as openai_provider
from genimg.providers import server as server_provider


def _make_png_bytes(color: tuple[int, int, int] = (40, 120, 200), size: tuple[int, int] = (32, 32),
                    *, compress_level: int = 6) -> bytes:
  buf = io.BytesIO()
  Image.new("RGB", size, color).save(buf, format="PNG", compress_level=compress_level)
  return buf.getvalue()


_TINY_PNG = _make_png_bytes()
_TINY_PNG_B64 = base64.b64encode(_TINY_PNG).decode("ascii")
_VARIANT_COLORS = [(40, 120, 200), (200, 60, 40), (50, 180, 90), (180, 140, 30)]


@dataclass
class RecordedRequest:
  method: str
  path: str
  headers: dict[str, str]
  json_body: dict[str, Any] | None = None
  form_fields: dict[str, list[str]] = field(default_factory=dict)
  file_parts: list[tuple[str, str, bytes]] = field(default_factory=list)


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, list[str]], list[tuple[str, str, bytes]]]:
  raw = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + body
  msg = BytesParser(policy=email_default).parsebytes(raw)
  fields: dict[str, list[str]] = {}
  files: list[tuple[str, str, bytes]] = []
  for part in msg.iter_parts():
    name = part.get_param("name", header="content-disposition") or ""
    filename = part.get_filename()
    payload = part.get_payload(decode=True) or b""
    if filename is not None:
      files.append((name, filename, payload))
    else:
      fields.setdefault(name, []).append(payload.decode("utf-8", errors="replace"))
  return fields, files


class StandInSDServer:
  """Threaded local HTTP server mimicking sd-server's OpenAI-compatible endpoints."""

  def __init__(self, *, models: list[str] | None = None, required_token: str | None = None,
               force_error: tuple[int, Any] | None = None, response_mode: str = "b64_json",
               compress_level: int = 6) -> None:
    self.models = ["sd-cpp-local"] if models is None else list(models)
    self.required_token = required_token
    self.force_error = force_error
    self.response_mode = response_mode
    self.compress_level = compress_level
    self.requests: list[RecordedRequest] = []
    self._lock = threading.Lock()
    self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
    self.port = self._server.server_address[1]
    self.base_url = f"http://127.0.0.1:{self.port}/v1"
    self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

  def _make_handler(self):
    outer = self

    class Handler(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: Any) -> None:
        return  # quiet during test runs

      def _send_json(self, status: int, payload: Any) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

      def _image_items(self, count: int) -> list[dict[str, str]]:
        if outer.response_mode == "url":
          return [{"url": f"http://127.0.0.1:{outer.port}/files/generated.png"} for _ in range(count)]
        if outer.response_mode == "url_redirect":
          return [{"url": f"http://127.0.0.1:{outer.port}/files/redirect.png"} for _ in range(count)]
        if outer.response_mode == "partial_bad_second":
          first = {"b64_json": base64.b64encode(_make_png_bytes(_VARIANT_COLORS[0])).decode("ascii")}
          bad = {"url": f"http://127.0.0.1:{outer.port}/files/missing.png"}
          return [first, bad][:count]
        items = []
        for idx in range(count):
          color = _VARIANT_COLORS[idx % len(_VARIANT_COLORS)]
          raw = _make_png_bytes(color, compress_level=outer.compress_level)
          if outer.response_mode == "jpeg_b64":
            buf = io.BytesIO()
            Image.new("RGB", (32, 32), color).save(buf, format="JPEG")
            raw = buf.getvalue()
          items.append({"b64_json": base64.b64encode(raw).decode("ascii")})
        return items

      def _check_auth(self) -> bool:
        if not outer.required_token:
          return True
        if self.headers.get("Authorization") != f"Bearer {outer.required_token}":
          self._send_json(401, {"error": "invalid server key"})
          return False
        return True

      def do_GET(self) -> None:  # noqa: N802
        rec = RecordedRequest(method="GET", path=self.path,
                              headers={k.lower(): v for k, v in self.headers.items()})
        with outer._lock:
          outer.requests.append(rec)
        if not self._check_auth():
          return
        if outer.force_error is not None:
          code, body = outer.force_error
          self._send_json(code, body)
          return
        if self.path == "/v1/models":
          self._send_json(200, {"data": [{"id": mid, "object": "model"} for mid in outer.models]})
          return
        if self.path == "/files/redirect.png":
          self.send_response(302)
          self.send_header("Location", "/files/generated.png")
          self.end_headers()
          return
        if self.path == "/files/generated.png":
          self.send_response(200)
          self.send_header("Content-Type", "image/png")
          self.send_header("Content-Length", str(len(_TINY_PNG)))
          self.end_headers()
          self.wfile.write(_TINY_PNG)
          return
        self._send_json(404, {"error": f"not found: {self.path}"})

      def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        rec = RecordedRequest(method="POST", path=self.path,
                              headers={k.lower(): v for k, v in self.headers.items()})
        if ctype.startswith("multipart/form-data"):
          rec.form_fields, rec.file_parts = _parse_multipart(ctype, body)
        elif body:
          rec.json_body = json.loads(body.decode("utf-8"))
        with outer._lock:
          outer.requests.append(rec)
        if not self._check_auth():
          return
        if outer.force_error is not None:
          code, payload = outer.force_error
          self._send_json(code, payload)
          return
        if self.path == "/v1/images/generations":
          prompt = (rec.json_body or {}).get("prompt", "")
          if not str(prompt).strip() or prompt == "TRIGGER_400":
            self._send_json(400, {"error": "prompt required"})
            return
          count = int((rec.json_body or {}).get("n") or 1)
          self._send_json(200, {
            "created": int(time.time()),
            "data": self._image_items(count),
            "generation_info": "steps=12 cfg=1.0 seed=7",
          })
          return
        if self.path == "/v1/images/edits":
          prompts = rec.form_fields.get("prompt", [])
          if not prompts or not prompts[0].strip() or prompts[0] == "TRIGGER_400":
            self._send_json(400, {"error": "prompt required"})
            return
          if not rec.file_parts:
            self._send_json(400, {"error": "image required"})
            return
          count = int((rec.form_fields.get("n") or ["1"])[0])
          self._send_json(200, {
            "created": int(time.time()),
            "data": self._image_items(count),
            "generation_info": "steps=12 cfg=1.0 edit=true",
          })
          return
        self._send_json(404, {"error": f"not found: {self.path}"})

    return Handler

  def __enter__(self) -> StandInSDServer:
    self._thread.start()
    return self

  def __exit__(self, *exc: Any) -> None:
    self._server.shutdown()
    self._server.server_close()
    self._thread.join(timeout=5)


class _RefusingServer:
  """Hold an ephemeral loopback port open while immediately resetting every TCP connection,
  so no other process or test server can claim the port during an unreachable-server test."""

  def __init__(self) -> None:
    self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self._sock.bind(("127.0.0.1", 0))
    self._sock.listen(4)
    self.port = self._sock.getsockname()[1]
    self.base_url = f"http://127.0.0.1:{self.port}/v1"
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._serve, daemon=True)

  def _serve(self) -> None:
    while not self._stop.is_set():
      try:
        conn, _ = self._sock.accept()
      except OSError:
        break
      try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
      finally:
        conn.close()

  def __enter__(self) -> _RefusingServer:
    self._thread.start()
    return self

  def __exit__(self, *exc: Any) -> None:
    self._stop.set()
    self._sock.close()
    self._thread.join(timeout=5)


@pytest.fixture
def isolated_genimg(tmp_path, monkeypatch):
  """Redirect config, metadata, generations, grids and discovery cache into tmp_path."""
  cfg_path = tmp_path / "config.toml"
  meta_dir = tmp_path / "metadata"
  gen_dir = tmp_path / "generations"
  grid_dir = tmp_path / "grids"
  cache_path = tmp_path / "models.json"
  monkeypatch.setattr(config, "CONFIG_PATH", cfg_path)
  monkeypatch.setattr(metadata, "META_DIR", meta_dir)
  monkeypatch.setattr(metadata, "GEN_DIR", gen_dir)
  monkeypatch.setattr(metadata, "GRID_DIR", grid_dir)
  monkeypatch.setattr(discovery, "CACHE_PATH", cache_path)
  return tmp_path


def _write_server_profile(url: str, *, name: str = "gpu", key_env: str | None = None,
                          timeout_seconds: int | float | None = None) -> None:
  table: dict[str, Any] = {
    "provider": auth_server.PROVIDER_NAME,
    "auth": auth_server.AUTH_MODE,
    auth_server.SETTING_URL: url,
  }
  if key_env is not None:
    table[auth_server.SETTING_KEY_ENV] = key_env
  if timeout_seconds is not None:
    table[auth_server.SETTING_TIMEOUT] = timeout_seconds
  config.set_profile(name, table)


# ────────────────────── End-to-end stand-in server tests ──────────────────────

def test_generation_end_to_end_against_stand_in_server(isolated_genimg, monkeypatch):
  # Ambient OpenAI creds must never leak into a self-hosted server request when key_env is unset.
  monkeypatch.setenv("OPENAI_API_KEY", "sk-should-never-be-sent")
  monkeypatch.setenv("OPENAI_ORG_ID", "org-should-never-be-sent")
  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    out = isolated_genimg / "fox.png"
    result = CliRunner().invoke(
      cli._app,
      ["a fox in the snow", "-m", "server:sd-cpp-local", "-r", "2K", "-a", "16:9", "-o", str(out)],
    )

  assert result.exit_code == 0, result.output
  assert out.exists() and out.stat().st_size > 0
  assert len(srv.requests) == 1
  req = srv.requests[0]
  assert (req.method, req.path) == ("POST", "/v1/images/generations")
  assert req.json_body == {
    "model": "sd-cpp-local",
    "n": 1,
    "prompt": "a fox in the snow",
    "size": "2048x1152",
  }
  assert "authorization" not in req.headers
  assert "openai-organization" not in req.headers
  assert "Self-hosted server (no API cost)" in result.output
  assert "$0.00" not in result.output
  # Self-hosted servers attach no C2PA manifest; never print `reported generator: unknown`.
  assert "reported generator" not in result.output

  # Metadata records self-hosted billing, no API cost, and clean absence of usage.
  meta_files = list((isolated_genimg / "metadata").glob("*.json"))
  assert len(meta_files) == 1
  saved = json.loads(meta_files[0].read_text())
  assert {k: saved[k] for k in ("provider", "alias", "model_id", "billing",
                                "cost_usd_estimated", "cost_usd_billed", "usage")} == {
    "provider": "server",
    "alias": "server:sd-cpp-local",
    "model_id": "sd-cpp-local",
    "billing": "self-hosted",
    "cost_usd_estimated": None,
    "cost_usd_billed": None,
    "usage": [None],
  }


def test_server_png_answer_for_jpg_output_is_saved_as_jpeg(isolated_genimg):
  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    out = isolated_genimg / "fox.jpg"
    result = CliRunner().invoke(cli._app, ["a fox", "-m", "server:sd-cpp-local", "-o", str(out)])

  assert result.exit_code == 0, result.output
  with Image.open(out) as img:
    assert img.format == "JPEG"


@pytest.mark.parametrize("n", ["1", "2"])  # one request per take, or one n=2 request
def test_server_jpeg_answer_with_no_output_given_stays_jpeg(isolated_genimg, n):
  with StandInSDServer(response_mode="jpeg_b64") as srv:
    _write_server_profile(srv.base_url)
    result = CliRunner().invoke(cli._app, ["a fox", "-m", "server:sd-cpp-local", "-n", n])

  assert result.exit_code == 0, result.output
  written = sorted((isolated_genimg / "generations").glob("*"))
  assert [p.suffix for p in written] == [".jpg"] * int(n)


def test_edit_with_input_and_reference_sends_all_images(isolated_genimg):
  img_in = isolated_genimg / "input.png"
  img_ref = isolated_genimg / "ref.png"
  img_in.write_bytes(_make_png_bytes((255, 0, 0)))
  img_ref.write_bytes(_make_png_bytes((0, 255, 0)))
  out = isolated_genimg / "edited.png"

  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    result = CliRunner().invoke(
      cli._app,
      ["restyle in oil paint", str(img_ref), "-i", str(img_in),
       "-m", "server:sd-cpp-local", "-r", "1K", "-a", "4:3", "-o", str(out)],
    )

  assert result.exit_code == 0, result.output
  assert out.exists()
  assert len(srv.requests) == 1
  req = srv.requests[0]
  assert (req.method, req.path) == ("POST", "/v1/images/edits")
  assert req.form_fields["model"] == ["sd-cpp-local"]
  assert req.form_fields["size"] == ["1024x768"]
  assert req.form_fields["prompt"] == ["restyle in oil paint"]
  assert len(req.file_parts) == 2
  assert [fname for _, fname, _ in req.file_parts] == ["input.png", "ref.png"]
  assert [payload for _, _, payload in req.file_parts] == [img_in.read_bytes(), img_ref.read_bytes()]


def test_optional_key_env_sends_bearer_token_when_set(isolated_genimg, monkeypatch):
  monkeypatch.setenv("GPU_SERVER_KEY", "top-secret-token")
  with StandInSDServer(required_token="top-secret-token") as srv:
    _write_server_profile(srv.base_url, key_env="GPU_SERVER_KEY")
    out = isolated_genimg / "auth.png"
    result = CliRunner().invoke(cli._app, ["a cat", "-m", "server:sd-cpp-local", "-o", str(out)])

  assert result.exit_code == 0, result.output
  assert srv.requests[0].headers.get("authorization") == "Bearer top-secret-token"


def test_missing_configured_key_env_fails_dry_run_with_hint(isolated_genimg, monkeypatch):
  monkeypatch.delenv("GPU_SERVER_KEY", raising=False)
  _write_server_profile("http://127.0.0.1:1234/v1", key_env="GPU_SERVER_KEY")
  result = CliRunner().invoke(cli._app, ["a cat", "-m", "server:sd-cpp-local", "--dry-run"])

  assert result.exit_code == 1, result.output
  assert "GPU_SERVER_KEY" in result.output


def test_models_listing_shows_live_server_models_and_unreachable_profiles(isolated_genimg):
  with StandInSDServer(models=["sd-cpp-local", "flux-dev"]) as srv, _RefusingServer() as offline:
    _write_server_profile(srv.base_url, name="gpu")
    _write_server_profile(offline.base_url, name="offline")

    static_probes = {a: ProbeResult(model=s.model_id, status="listed")
                     for a, s in registry.all_canonical().items()}
    with patch.object(discovery, "get_or_probe", return_value=(static_probes, 0.0)):
      table_res = CliRunner().invoke(cli._app, ["models"])
      json_res = CliRunner().invoke(cli._app, ["models", "--json"])

  assert table_res.exit_code == 0, table_res.output
  assert "server:sd-cpp-local" in table_res.output
  assert "server:flux-dev" in table_res.output
  assert "server (gpu)" in table_res.output
  assert "server (offline)" in table_res.output
  assert "unreachable" in table_res.output

  assert json_res.exit_code == 0, json_res.output
  rows = json.loads(json_res.stdout)
  server_rows = [r for r in rows if r["provider"] == "server"]
  assert [(r["alias"], r["model_id"], r["profile"], r["status"], r["billing"]) for r in server_rows] == [
    ("server:sd-cpp-local", "sd-cpp-local", "gpu", "listed", "self-hosted"),
    ("server:flux-dev", "flux-dev", "gpu", "listed", "self-hosted"),
    ("server:*", offline.base_url, "offline", "unreachable", "self-hosted"),
  ]
  assert any(r.method == "GET" and r.path == "/v1/models" for r in srv.requests)


def test_generation_against_server_not_listening_fails_cleanly(isolated_genimg):
  with _RefusingServer() as offline:
    _write_server_profile(offline.base_url)
    out = isolated_genimg / "fail.png"
    result = CliRunner().invoke(cli._app, ["a cat", "-m", "server:sd-cpp-local", "-o", str(out)])

  assert result.exit_code == 2, result.output
  assert "Could not reach self-hosted server" in result.output
  assert not out.exists()


def test_server_url_image_response_downloads_png_with_same_origin_auth(isolated_genimg, monkeypatch):
  monkeypatch.setenv("GPU_SERVER_KEY", "url-secret")
  with StandInSDServer(required_token="url-secret", response_mode="url_redirect") as srv:
    _write_server_profile(srv.base_url, key_env="GPU_SERVER_KEY")
    out = isolated_genimg / "from-url.png"
    result = CliRunner().invoke(cli._app, ["a dog", "-m", "server:sd-cpp-local", "-o", str(out)])

  assert result.exit_code == 0, result.output
  assert out.exists()
  with Image.open(out) as img:
    assert img.size == (32, 32)
  assert [(r.method, r.path) for r in srv.requests] == [
    ("POST", "/v1/images/generations"),
    ("GET", "/files/redirect.png"),
    ("GET", "/files/generated.png"),
  ]
  assert srv.requests[1].headers.get("authorization") == "Bearer url-secret"
  assert srv.requests[2].headers.get("authorization") == "Bearer url-secret"


def test_normalized_origin_matches_default_ports_and_case_but_separates_hosts():
  assert (server_provider._normalized_origin("https://GPU-Box:443/v1")
          == server_provider._normalized_origin("https://gpu-box/files/out.png"))
  assert (server_provider._normalized_origin("http://gpu-box:80/v1")
          == server_provider._normalized_origin("http://gpu-box/files/out.png"))
  assert (server_provider._normalized_origin("https://gpu-box/v1")
          != server_provider._normalized_origin("https://other-host/files/out.png"))
  assert server_provider._normalized_origin("file:///etc/passwd") is None


def test_setup_default_picker_restricts_to_first_server_profile(isolated_genimg, monkeypatch):
  with StandInSDServer(models=["primary-model"]) as primary, StandInSDServer(models=["secondary-model"]) as secondary:
    cfg = {
      "profiles": {
        "primary": {"provider": "server", "auth": "server", "url": primary.base_url},
        "secondary": {"provider": "server", "auth": "server", "url": secondary.base_url},
      }
    }
    offered: list[str] = []

    def fake_select(prompt, choices):
      offered.extend(c.value for c in choices)
      return SimpleNamespace(ask=lambda: "\0skip")

    monkeypatch.setattr(setup.questionary, "select", fake_select)
    setup._setup_default_model(cfg)

  assert offered == ["server:primary-model", "\0skip"]


def test_malformed_bracketed_url_does_not_crash_auth_or_models(isolated_genimg):
  _write_server_profile("http://[::1:1234/v1", name="broken")
  prof = auth_server.ServerAuth({auth_server.SETTING_URL: "http://[::1:1234/v1"},
                                name="broken", source="profile:broken")
  assert prof.detect() is False
  assert prof.info().ok is False
  assert "invalid server url" in prof.info().hint

  auth_res = CliRunner().invoke(cli._app, ["auth"])
  assert auth_res.exit_code == 0, auth_res.output
  assert "invalid server url" in auth_res.output

  static_probes = {a: ProbeResult(model=s.model_id, status="listed")
                   for a, s in registry.all_canonical().items()}
  with patch.object(discovery, "get_or_probe", return_value=(static_probes, 0.0)):
    models_res = CliRunner().invoke(cli._app, ["models", "--json"])
  assert models_res.exit_code == 0, models_res.output
  server_rows = [r for r in json.loads(models_res.stdout) if r["provider"] == "server"]
  assert len(server_rows) == 1
  assert server_rows[0]["status"] == "unreachable"
  assert "invalid server url" in server_rows[0]["detail"]


def test_interactive_setup_offers_discovered_server_models_and_server_test_hint(isolated_genimg, monkeypatch):
  monkeypatch.setattr(setup, "_interactive", lambda: True)
  monkeypatch.setattr(auth_google, "adc_token_present", lambda: False)
  monkeypatch.setattr(auth_codex, "login_status", lambda: (False, "log in"))
  with StandInSDServer(models=["sd-cpp-local"]) as srv:
    select_prompts: list[tuple[str, list[Any]]] = []

    def fake_select(prompt, choices):
      select_prompts.append((prompt, choices))
      if "Self-hosted server" in prompt:
        return SimpleNamespace(ask=lambda: "server")
      if "Default model" in prompt:
        return SimpleNamespace(ask=lambda: "\0skip")  # skip default to verify closing hint
      return SimpleNamespace(ask=lambda: "skip")

    text_answers = iter([srv.base_url, "", "600"])
    monkeypatch.setattr(setup.questionary, "select", fake_select)
    monkeypatch.setattr(setup.questionary, "text", lambda prompt, default="": SimpleNamespace(ask=lambda: next(text_answers)))

    res = CliRunner().invoke(cli._app, ["setup"])

  assert res.exit_code == 0, res.output
  saved = config.load()
  assert saved == {
    "profiles": {
      "server": {
        "provider": "server",
        "auth": "server",
        "url": srv.base_url,
        "timeout_seconds": 600,
      }
    }
  }
  default_choices = [c.value for prompt, choices in select_prompts if "Default model" in prompt for c in choices]
  assert "server:sd-cpp-local" in default_choices
  assert "-m server:sd-cpp-local" in res.output
  assert "-m oai:gi2" not in res.output


def test_sd_server_400_error_surfaces_reason_from_body(isolated_genimg):
  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    out = isolated_genimg / "err.png"
    result = CliRunner().invoke(cli._app, ["TRIGGER_400", "-m", "server:sd-cpp-local", "-o", str(out)])

  assert result.exit_code == 2, result.output
  assert "Self-hosted server error 400: prompt required" in result.output


# ────────────────────── Error extraction across providers ──────────────────────

@pytest.mark.parametrize("body,expected", [
  ({"error": "prompt required"}, "prompt required"),
  ({"error": {"message": "safety filter blocked"}}, "safety filter blocked"),
  ({"message": "bad parameter"}, "bad parameter"),
  ("plain upstream failure", "plain upstream failure"),
])
def test_openai_provider_extracts_reason_from_status_error_body(tmp_path, monkeypatch, body, expected):
  monkeypatch.setenv("OPENAI_API_KEY", "k")

  def handler(request: httpx.Request) -> httpx.Response:
    if isinstance(body, str):
      return httpx.Response(400, text=body)
    return httpx.Response(400, json=body)

  profile = auth_openai.OpenAIDirect(source="env")
  client = profile.client(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
  gen = openai_provider.OpenAIImageGen(profile=profile)
  req = GenerateRequest(prompt="a fox", output=tmp_path / "o.png", model="gpt-image-2")
  with patch.object(gen, "_client", return_value=client):
    with pytest.raises(RuntimeError) as exc:
      gen._request(req)
  assert str(exc.value) == f"OpenAI API error 400: {expected}"


def test_api_error_detail_handles_wrapped_and_empty_bodies():
  req = httpx.Request("POST", "http://localhost/v1/images/generations")
  resp = httpx.Response(400, content=b"", request=req)
  err_str = openai_provider.APIStatusError("Error code: 400", response=resp, body={"error": "prompt required"})
  err_nested = openai_provider.APIStatusError("Error code: 400", response=resp, body={"error": {"message": "bad size"}})
  err_empty = openai_provider.APIStatusError("Error code: 400", response=resp, body=None)

  assert openai_provider.api_error_detail(err_str) == "prompt required"
  assert openai_provider.api_error_detail(err_nested) == "bad size"
  assert openai_provider.api_error_detail(err_empty) == "Error code: 400"


# ────────────────────── Timeout & retry configuration ──────────────────────

def test_server_timeout_reaches_client_and_does_not_retry(tmp_path):
  timeouts: list[dict[str, Any]] = []

  def stall(request: httpx.Request) -> httpx.Response:
    timeouts.append(request.extensions["timeout"])
    raise httpx.ReadTimeout("slow GPU", request=request)

  profile = auth_server.ServerAuth(
    {auth_server.SETTING_URL: "http://gpu-box:1234/v1", auth_server.SETTING_TIMEOUT: 1234},
    name="gpu", source="profile:gpu",
  )
  client = profile.client(http_client=httpx.Client(transport=httpx.MockTransport(stall)))
  gen = server_provider.ServerImageGen(profile=profile)
  req = GenerateRequest(prompt="a mountain", output=tmp_path / "o.png", model="sd-cpp-local")

  with patch.object(gen, "_client", return_value=client):
    with pytest.raises(RuntimeError) as exc:
      gen._request(req)

  assert str(exc.value) == (
    "Self-hosted server sent no image within 1234s (no automatic retry). "
    "Raise `timeout_seconds` in your profile if the server needs longer."
  )
  # Exactly 1 attempt (MAX_RETRIES == 0), with 1234s timeout (not OpenAI's 300s).
  assert timeouts == [{"connect": 5.0, "read": 1234.0, "write": 1234.0, "pool": 1234.0}]


def test_server_default_timeout_is_900_seconds():
  profile = auth_server.ServerAuth({auth_server.SETTING_URL: "http://gpu-box:1234/v1"},
                                   name="gpu", source="profile:gpu")
  client = profile.client()
  assert client.timeout == httpx.Timeout(900.0, connect=5.0)
  assert client.max_retries == 0


def test_batched_multi_image_scales_timeout_by_n(tmp_path):
  timeouts: list[dict[str, Any]] = []

  def stall(request: httpx.Request) -> httpx.Response:
    timeouts.append(request.extensions["timeout"])
    raise httpx.ReadTimeout("slow GPU", request=request)

  profile = auth_server.ServerAuth(
    {auth_server.SETTING_URL: "http://gpu-box:1234/v1", auth_server.SETTING_TIMEOUT: 600},
    name="gpu", source="profile:gpu",
  )
  gen = server_provider.ServerImageGen(profile=profile)
  req = GenerateRequest(prompt="two mountains", output=tmp_path / "o.png", model="sd-cpp-local", n=2)

  def fake_client(*, timeout_seconds=None):
    return profile.client(
      http_client=httpx.Client(transport=httpx.MockTransport(stall)),
      timeout_seconds=timeout_seconds,
    )

  with patch.object(gen, "_client", side_effect=fake_client):
    with pytest.raises(RuntimeError) as exc:
      gen.generate(req)

  assert "within 1200s (no automatic retry)" in str(exc.value)
  assert timeouts == [{"connect": 5.0, "read": 1200.0, "write": 1200.0, "pool": 1200.0}]


def test_batched_multi_image_keeps_surviving_images_on_partial_item_failure(isolated_genimg):
  with StandInSDServer(response_mode="partial_bad_second") as srv:
    _write_server_profile(srv.base_url)
    out = isolated_genimg / "partial.png"
    res = CliRunner().invoke(cli._app, ["two foxes", "-m", "server:sd-cpp-local", "-n", "2", "-o", str(out)])

  assert res.exit_code == 0, res.output
  assert (isolated_genimg / "partial_1.png").exists()
  assert not (isolated_genimg / "partial_2.png").exists()
  assert "skipped #2:" in " ".join(res.output.split())
  saved = json.loads(next((isolated_genimg / "metadata").glob("*.json")).read_text())
  assert len(saved["outputs"]) == 1


# ────────────────────── Sizes & dry-run ──────────────────────

def test_server_size_map_honours_sd_server_bounds_and_multiples_of_16():
  for (res, aspect), wh in server_provider.SIZE_MAP.items():
    w, h = (int(v) for v in wh.split("x"))
    assert w % 16 == 0 and h % 16 == 0, (res, aspect, wh)
    assert 256 <= w <= 8192 and 256 <= h <= 8192, (res, aspect, wh)
    assert w * h <= 4096 * 4096, (res, aspect, wh)

  assert server_provider.SIZE_MAP[("1K", "1:1")] == "1024x1024"
  assert server_provider.SIZE_MAP[("512", "1:1")] == "512x512"
  assert server_provider.SIZE_MAP[("1K", "16:9")] == "1024x576"
  assert server_provider.SIZE_MAP[("2K", "16:9")] == "2048x1152"
  assert server_provider.SIZE_MAP[("4K", "1:1")] == "4096x4096"
  # OpenAI's own table stays untouched (still excludes 1K + 16:9).
  assert ("1K", "16:9") not in openai_provider._SIZE_MAP


def test_dry_run_prints_resolved_size_and_self_hosted_cost(isolated_genimg):
  _write_server_profile("http://gpu-box:1234/v1")
  res = CliRunner().invoke(
    cli._app, ["a lighthouse", "-m", "server:sd-cpp-local", "-r", "2K", "-a", "4:3", "--dry-run"],
  )
  assert res.exit_code == 0, res.output
  assert "→ 2048x1536" in res.output
  assert "Self-hosted server (no API cost)" in res.output
  assert "$0.00" not in res.output

  json_res = CliRunner().invoke(
    cli._app, ["a lighthouse", "-m", "server:sd-cpp-local", "-r", "1440x960", "--dry-run", "--json"],
  )
  assert json_res.exit_code == 0, json_res.output
  plan = json.loads(json_res.stdout)
  assert (plan["size"], plan["billing"], plan["estimated_cost_usd"]) == ("1440x960", "self-hosted", None)


@pytest.mark.parametrize("bad_size,fragment", [
  ("1000x1000", "multiples of 16"),
  ("128x512", "minimum side is 256px"),
  ("4096x4112", "area limit"),
  ("8K", "4096x4096"),
])
def test_server_rejects_invalid_sizes(isolated_genimg, bad_size, fragment):
  _write_server_profile("http://gpu-box:1234/v1")
  res = CliRunner().invoke(cli._app, ["a fox", "-m", "server:sd-cpp-local", "-r", bad_size, "--dry-run"])
  assert res.exit_code == 1, res.output
  assert fragment in res.output


# ────────────────────── Refused flags ──────────────────────

@pytest.mark.parametrize("extra_args,expected", [
  (["-q", "high"], "--quality is not supported on provider 'server'; drop the flag"),
  (["--thinking", "high"], "--thinking is supported only by Nano Banana"),
  (["--thoughts"], "--thoughts is not supported on provider 'server'; drop the flag"),
  (["--mode", "batch"], "does not support --mode batch"),
  (["--region", "global"], "--region/--project are not supported on provider 'server'; drop the flag"),
  (["--project", "my-gcp"], "--region/--project are not supported on provider 'server'; drop the flag"),
  (["--auth", "direct"], "--auth is not supported on provider 'server'; drop the flag"),
  (["--auth", "azure"], "--auth is not supported on provider 'server'; drop the flag"),
])
def test_refused_flags_fail_before_calling_server(isolated_genimg, extra_args, expected):
  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    res = CliRunner().invoke(cli._app, ["a fox", "-m", "server:sd-cpp-local", *extra_args])

  assert res.exit_code == 1, res.output
  assert expected in res.output
  assert srv.requests == []


# ────────────────────── Cost, history, grid & metadata wording ──────────────────────

def test_cost_history_and_grid_wording_for_self_hosted_runs(isolated_genimg):
  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    out = isolated_genimg / "pair.png"
    gen = CliRunner().invoke(
      cli._app, ["two foxes", "-m", "server:sd-cpp-local", "-n", "2", "-g", "-o", str(out)],
    )

  assert gen.exit_code == 0, gen.output
  # Plain -n 2 sends a single n=2 request so servers with a fixed seed produce distinct images.
  assert len(srv.requests) == 1
  assert srv.requests[0].json_body["n"] == 2
  with Image.open(isolated_genimg / "pair_1.png") as im1, Image.open(isolated_genimg / "pair_2.png") as im2:
    assert im1.getpixel((0, 0)) != im2.getpixel((0, 0))

  # `genimg cost` says self-hosted rather than showing $0.00 as if priced.
  cost_res = CliRunner().invoke(cli._app, ["cost"])
  assert cost_res.exit_code == 0, cost_res.output
  assert "no API spend" in cost_res.output
  assert "1 self-hosted server generation(s), no API cost" in cost_res.output
  assert "$0.00" not in cost_res.output

  # `genimg history` shows self-hosted / no API cost.
  hist_res = CliRunner().invoke(cli._app, ["history"])
  assert hist_res.exit_code == 0, hist_res.output
  assert "self-hosted" in hist_res.output
  assert "no API cost" in hist_res.output
  assert "$0.00" not in hist_res.output

  # Grid HTML shows self-hosted server (no API cost), never a guessed dollar cost or absent C2PA.
  grids = list((isolated_genimg / "grids").glob("*.html"))
  assert len(grids) == 1
  html = grids[0].read_text()
  assert "self-hosted server (no API cost)" in html
  assert "reported generator" not in html
  assert "est. cost" not in html
  assert "$0.00" not in html

  # Interactive history detail formatter shows self-hosted wording and omits absent C2PA.
  entries = history.recent(limit=5)
  assert len(entries) == 1
  item = HistoryImage(generation=entries[0], generation_id=entries[0]["id"],
                      output_index=0, output_count=2, path=isolated_genimg / "pair_1.png")
  details = HistoryViewApp(entries=entries)._format_details(item).plain
  assert "billing: self-hosted" in details
  assert "cost: self-hosted server (no API cost)" in details
  assert "reported generator" not in details
  assert "$0.00" not in details


def test_multi_image_edit_sends_single_n_request_and_diverse_sends_separate_requests(isolated_genimg):
  img_in = isolated_genimg / "in.png"
  img_in.write_bytes(_make_png_bytes((10, 20, 30)))

  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url)
    edit_res = CliRunner().invoke(
      cli._app, ["restyle", "-i", str(img_in), "-m", "server:sd-cpp-local",
                 "-n", "2", "-o", str(isolated_genimg / "edit.png")],
    )
    assert edit_res.exit_code == 0, edit_res.output
    assert len(srv.requests) == 1
    assert srv.requests[0].path == "/v1/images/edits"
    assert srv.requests[0].form_fields["n"] == ["2"]
    with Image.open(isolated_genimg / "edit_1.png") as im1, Image.open(isolated_genimg / "edit_2.png") as im2:
      assert im1.getpixel((0, 0)) != im2.getpixel((0, 0))

    srv.requests.clear()
    div_res = CliRunner().invoke(
      cli._app, ["a fox", "-m", "server:sd-cpp-local", "-n", "2",
                 "--deltas", "watercolor", "-o", str(isolated_genimg / "div.png")],
    )
    assert div_res.exit_code == 0, div_res.output
    assert len(srv.requests) == 2
    assert [r.json_body["n"] for r in srv.requests] == [1, 1]
    assert srv.requests[0].json_body["prompt"] == "a fox"
    assert "watercolor" in srv.requests[1].json_body["prompt"]


def test_wrote_line_reports_final_on_disk_bytes_after_png_embedding(isolated_genimg):
  # Uncompressed PNG from server shrinks significantly when Pillow re-saves with metadata chunks.
  raw_uncompressed = _make_png_bytes(_VARIANT_COLORS[0], compress_level=0)
  with StandInSDServer(compress_level=0) as srv:
    _write_server_profile(srv.base_url)
    out = isolated_genimg / "sized.png"
    res = CliRunner().invoke(cli._app, ["a fox", "-m", "server:sd-cpp-local", "-o", str(out)])

  assert res.exit_code == 0, res.output
  disk_bytes = out.stat().st_size
  assert disk_bytes != len(raw_uncompressed)
  assert f"({disk_bytes:,}B)" in res.output
  assert f"({len(raw_uncompressed):,}B)" not in res.output
  saved_meta = json.loads(next((isolated_genimg / "metadata").glob("*.json")).read_text())
  assert saved_meta["outputs"][0]["bytes"] == disk_bytes


def test_auth_table_and_modes_include_server(isolated_genimg):
  _write_server_profile("http://gpu-box:1234/v1", name="gpu")
  modes = CliRunner().invoke(cli._app, ["auth", "--modes"])
  assert modes.exit_code == 0, modes.output
  assert "server" in modes.output
  assert "url, key_env, timeout_seconds" in modes.output

  auth_res = CliRunner().invoke(cli._app, ["auth"])
  assert auth_res.exit_code == 0, auth_res.output
  assert "profile:gpu" in auth_res.output
  # URL is shown exactly as configured (including /v1).
  assert "http://gpu-box:1234/v1" in auth_res.output
  assert "server-defined" in auth_res.output

  auth_json = CliRunner().invoke(cli._app, ["auth", "--json"])
  assert auth_json.exit_code == 0, auth_json.output
  assert json.loads(auth_json.stdout)["server"]["endpoint"] == "http://gpu-box:1234/v1"


def test_auth_check_probes_server_models_and_marks_stopped_server_not_ready(isolated_genimg, monkeypatch):
  for var in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_BASE_URL",
              "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "CLAUDE_GCP_CRED"):
    monkeypatch.delenv(var, raising=False)
  monkeypatch.setattr(auth_google, "adc_token_present", lambda: False)
  monkeypatch.setattr(auth_codex, "login_status", lambda: (False, "log in"))

  # Running server: `auth --check` hits /v1/models once and shows ready (✓) + listed.
  with StandInSDServer() as srv:
    _write_server_profile(srv.base_url, name="gpu")
    up = CliRunner().invoke(cli._app, ["auth", "--check"])
    assert up.exit_code == 0, up.output
    assert len(srv.requests) == 1
    assert (srv.requests[0].method, srv.requests[0].path) == ("GET", "/v1/models")
    server_row = next(line for line in up.output.splitlines() if "profile:gpu" in line)
    assert "✓" in server_row and "✗" not in server_row
    assert "listed (/v1/models)" in up.output

  # Stopped server: plain `auth` stays offline; `auth --check` probes /v1/models and marks not ready (✗).
  with _RefusingServer() as offline:
    _write_server_profile(offline.base_url, name="gpu")
    plain = CliRunner().invoke(cli._app, ["auth"])
    assert plain.exit_code == 0, plain.output
    assert offline.base_url in plain.output

    down = CliRunner().invoke(cli._app, ["auth", "--check"])
    assert down.exit_code == 0, down.output
    server_row = next(line for line in down.output.splitlines() if "profile:gpu" in line)
    assert "✗" in server_row
    assert "unreachable (/v1/models)" in down.output


def test_models_set_default_accepts_server_model_without_force(isolated_genimg):
  res = CliRunner().invoke(cli._app, ["models", "set-default", "server:sd-cpp-local"])
  assert res.exit_code == 0, res.output
  assert config.get_default_model() == "server:sd-cpp-local"
