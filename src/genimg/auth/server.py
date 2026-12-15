"""Self-hosted OpenAI-compatible image server auth profile.

Configured as a `[profiles.NAME]` table in config.toml:

  [profiles.gpu]
  provider = "server"
  auth = "server"
  url = "http://gpu-box:1234/v1"     # required
  key_env = "GPU_SERVER_KEY"          # optional: env var holding a key; none sent when unset
  timeout_seconds = 900               # optional

All profile/provider identifiers live here so renaming any of them is a single-place change.
"""
from __future__ import annotations

import math
import os
from typing import Any
from urllib.parse import urlparse

import httpx
from openai import DefaultHttpxClient, OpenAI, Timeout

from .base import AuthInfo, AuthProfile, SettingSpec, _mask

# Single place for provider/mode/setting names (easy to rename if needed).
PROVIDER_NAME = "server"
PROVIDER_LABEL = "Self-hosted server"
ALIAS_PREFIX = "server"
AUTH_MODE = "server"

SETTING_URL = "url"
SETTING_KEY_ENV = "key_env"
SETTING_TIMEOUT = "timeout_seconds"

# A self-hosted server on CPU or Apple Silicon can take several minutes per image (509 s
# measured on an M4 Pro), so OpenAI's 300 s timeout must not apply here.
DEFAULT_TIMEOUT_SECONDS = 900.0
CONNECT_TIMEOUT_SECONDS = 5.0
DISCOVERY_TIMEOUT_SECONDS = 10.0
# No automatic retry: a slow generation runs on the user's own GPU/Mac, and retrying on a
# timeout or transient failure would queue a duplicate multi-minute generation on their
# hardware. Re-run explicitly or raise `timeout_seconds` in the profile instead.
MAX_RETRIES = 0


def _validate_url(url: str) -> str | None:
  try:
    parsed = urlparse(url)
    netloc = parsed.netloc
  except ValueError:
    return f"invalid server {SETTING_URL} {url!r}: expected an http:// or https:// URL (e.g. http://gpu-box:1234/v1)."
  if parsed.scheme not in ("http", "https") or not netloc:
    return f"invalid server {SETTING_URL} {url!r}: expected an http:// or https:// URL (e.g. http://gpu-box:1234/v1)."
  return None


def _parse_timeout(raw: Any, source: str) -> float:
  if raw is None or raw == "":
    return DEFAULT_TIMEOUT_SECONDS
  if isinstance(raw, bool):
    raise RuntimeError(f"{source}: `{SETTING_TIMEOUT}` must be a positive number, got {raw!r}.")
  try:
    value = float(raw)
  except (TypeError, ValueError) as e:
    raise RuntimeError(f"{source}: `{SETTING_TIMEOUT}` must be a positive number, got {raw!r}.") from e
  if not math.isfinite(value) or value <= 0:
    raise RuntimeError(f"{source}: `{SETTING_TIMEOUT}` must be a positive number, got {raw!r}.")
  return value


def _drop_authorization(request: Any) -> None:
  request.headers.pop("Authorization", None)


class ServerAuth(AuthProfile):
  provider = PROVIDER_NAME
  mode = AUTH_MODE
  label = f"{PROVIDER_LABEL} (OpenAI-compatible URL)"
  env_vars = ()
  settings_spec = (
    SettingSpec(SETTING_URL, "Server base URL (e.g. http://gpu-box:1234/v1):", required=True),
    SettingSpec(SETTING_KEY_ENV, "Env var holding an optional API key (leave blank for none):", required=False),
    SettingSpec(SETTING_TIMEOUT, f"Request timeout in seconds (default {int(DEFAULT_TIMEOUT_SECONDS)}):", required=False),
  )

  def url(self) -> str | None:
    raw = self.settings.get(SETTING_URL)
    if not isinstance(raw, str):
      return None
    cleaned = raw.strip().rstrip("/")
    return cleaned or None

  def key_env(self) -> str | None:
    raw = self.settings.get(SETTING_KEY_ENV)
    if not isinstance(raw, str):
      return None
    cleaned = raw.strip()
    return cleaned or None

  def timeout_seconds(self) -> float:
    return _parse_timeout(self.settings.get(SETTING_TIMEOUT), self.source)

  def detect(self) -> bool:
    url = self.url()
    if not url or _validate_url(url) is not None:
      return False
    try:
      self.timeout_seconds()
    except RuntimeError:
      return False
    key_var = self.key_env()
    return True if not key_var else bool(os.getenv(key_var))

  def client(self, *, http_client: httpx.Client | None = None,
             timeout_seconds: float | None = None, **kw: Any) -> OpenAI:
    url = self.url()
    if not url:
      raise RuntimeError(
        f"{self.source}: self-hosted server profile needs `{SETTING_URL}` "
        '(e.g. url = "http://gpu-box:1234/v1").'
      )
    url_err = _validate_url(url)
    if url_err:
      raise RuntimeError(f"{self.source}: {url_err}")

    key_var = self.key_env()
    if key_var:
      api_key = os.getenv(key_var)
      if not api_key:
        raise RuntimeError(
          f"{self.source}: `{SETTING_KEY_ENV}` is set to {key_var!r}, but {key_var} is not in env."
        )
    else:
      # openai 3 refuses to build a client without a key, so it gets a placeholder (which also stops
      # it reading OPENAI_API_KEY), and the Authorization header is dropped before the request goes out.
      api_key = "no-key"
      http_client = http_client or DefaultHttpxClient()
      http_client.event_hooks["request"].append(_drop_authorization)

    timeout_val = self.timeout_seconds() if timeout_seconds is None else _parse_timeout(timeout_seconds, self.source)
    timeout = Timeout(timeout_val, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_val))
    client = OpenAI(
      api_key=api_key,
      base_url=url,
      timeout=timeout,
      max_retries=MAX_RETRIES,
      http_client=http_client,
    )
    # Never forward ambient OpenAI org/project headers to a self-hosted server.
    client.organization = None
    client.project = None
    return client

  def validate(self) -> tuple[bool, str]:
    info = self.info()
    if not info.ok:
      return False, info.hint
    try:
      next(iter(self.client(timeout_seconds=DISCOVERY_TIMEOUT_SECONDS).models.list()), None)
      return True, ""
    except Exception as e:
      return False, f"{type(e).__name__}: {str(e)[:300]}"

  def detail(self) -> str:
    url = self.url()
    if not url:
      return f"configure [profiles.<name>] with `{SETTING_URL}`"
    key_var = self.key_env()
    if key_var:
      val = os.getenv(key_var)
      if val:
        return f"{url} ({key_var}={_mask(val)})"
      return f"{url} ({key_var} missing in env)"
    return f"{url} (no key)"

  def info(self) -> AuthInfo:
    url = self.url()
    if not url:
      return AuthInfo(
        mode=self.mode, source=self.source, endpoint="-", credential="-", ok=False, profile=self.name,
        hint=(f"Add a [profiles.<name>] table with provider = {PROVIDER_NAME!r}, "
              f"auth = {AUTH_MODE!r} and {SETTING_URL} = \"http://host:port/v1\" in config.toml, "
              "or run `genimg setup`."),
      )
    url_err = _validate_url(url)
    if url_err:
      return AuthInfo(
        mode=self.mode, source=self.source, endpoint=url, credential="-", ok=False, profile=self.name,
        hint=f"{self.source}: {url_err}",
      )
    endpoint = url
    try:
      self.timeout_seconds()
    except RuntimeError as e:
      return AuthInfo(
        mode=self.mode, source=self.source, endpoint=endpoint, credential="-", ok=False, profile=self.name,
        hint=str(e),
      )
    key_var = self.key_env()
    if key_var and not os.getenv(key_var):
      return AuthInfo(
        mode=self.mode, source=self.source, endpoint=endpoint, credential="-", ok=False, profile=self.name,
        hint=(f"{self.source}: {key_var} is not set in env "
              f"(or remove `{SETTING_KEY_ENV}` from the profile if the server needs no key)."),
      )
    return AuthInfo(
      mode=self.mode, source=self.source, endpoint=endpoint,
      credential=key_var if key_var else "none",
      ok=True, profile=self.name,
    )


MODES: tuple[type[AuthProfile], ...] = (ServerAuth,)


def get_client(*, profile: AuthProfile | None = None, timeout_seconds: float | None = None) -> OpenAI:
  """Build an OpenAI SDK client for the resolved self-hosted server profile."""
  from .resolve import resolve
  if profile is None:
    profile = resolve(PROVIDER_NAME)
  return profile.client(timeout_seconds=timeout_seconds)
