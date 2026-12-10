"""Start a real Draw Studio server on a free loopback port, for the HTTP and browser tests.

Auth and the probe cache are faked and GENIMG_HOME points at a temp folder, so nothing reads
the user's setup or calls a provider. Every patch and the server are undone by the test's
cleanups.
"""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from genimg import draw, metadata
from genimg.auth.base import AuthInfo

READY_AUTH = {
  "google": AuthInfo("vertex", "env", "-", "GOOGLE_APPLICATION_CREDENTIALS", True),
  "openai": AuthInfo("azure", "env", "-", "AZURE_OPENAI_API_KEY", True),
  "codex": AuthInfo("unset", "-", "-", "-", False, "Run `codex login`"),
}


def start_studio(case: unittest.TestCase, sources: list[Path] | None = None,
                 default_model: str = "gdm:nb2",
                 auth: dict[str, AuthInfo] | None = None) -> tuple[draw.Studio, draw._Server]:
  """Serve a Studio for `sources` until `case` ends; returns the studio and its server.
  `auth` replaces READY_AUTH (provider name to AuthInfo)."""
  tmp = Path(tempfile.mkdtemp())
  patches = [
    patch.object(metadata, "GENIMG_HOME", tmp),
    patch.object(metadata, "GEN_DIR", tmp / "generations"),
    patch.object(draw.discovery, "load_fresh_cache", return_value=None),
    patch.object(draw.auth_resolve, "all_info", return_value=dict(READY_AUTH if auth is None else auth)),
  ]
  for p in patches:
    p.start()
    case.addCleanup(p.stop)
  studio = draw.Studio(list(sources or []), default_model)
  httpd = draw._Server(("127.0.0.1", 0), draw._make_handler(studio))
  thread = threading.Thread(target=httpd.serve_forever, daemon=True)
  thread.start()
  case.addCleanup(thread.join, 2)
  case.addCleanup(httpd.server_close)
  case.addCleanup(httpd.shutdown)
  return studio, httpd
