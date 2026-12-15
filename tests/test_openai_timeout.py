"""OpenAI and Azure image requests are bounded: 300 s per attempt and one retry (#109).

The real SDK clients come from genimg's own auth profiles; only the HTTP transport is fake.
"""
from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sdk_http import httpx

from genimg.auth import openai as ao
from genimg.auth import resolve
from genimg.interfaces import GenerateRequest
from genimg.providers.openai import OpenAIImageGen

_AUTH_ENV = ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_ENDPOINT", "OPENAI_API_VERSION")
_IMAGE_JSON = {"created": 0, "data": [{"b64_json": base64.b64encode(b"png").decode()}]}


class _Transport:
  """Records each request's timeout and answers from a script: "stall" raises a read timeout."""

  def __init__(self, *script: str) -> None:
    self.script = list(script)
    self.timeouts: list[dict] = []

  def __call__(self, request: httpx.Request) -> httpx.Response:
    self.timeouts.append(request.extensions["timeout"])
    if self.script.pop(0) == "stall":
      raise httpx.ReadTimeout("stalled", request=request)
    return httpx.Response(200, json=_IMAGE_JSON)


class RequestTimeoutTests(unittest.TestCase):
  def setUp(self) -> None:
    env = patch.dict(os.environ, {}, clear=False)
    env.start()
    self.addCleanup(env.stop)
    for k in _AUTH_ENV:
      os.environ.pop(k, None)
    os.environ["OPENAI_API_KEY"] = "k"
    self.req = GenerateRequest(prompt="x", output=Path(tempfile.mkdtemp()) / "o.png", model="gpt-image-2", n=1)

  def _request_through(self, profile: ao.OpenAIDirect | ao.OpenAIAzure, transport: _Transport):
    gen = OpenAIImageGen(profile=profile)
    client = profile.client(http_client=httpx.Client(transport=httpx.MockTransport(transport)))
    with patch.object(gen, "_client", return_value=client):
      return gen._request(self.req)

  def _profiles(self) -> dict[str, ao.OpenAIDirect | ao.OpenAIAzure]:
    direct = resolve.resolve("openai", cfg={})
    os.environ["AZURE_OPENAI_ENDPOINT"] = "https://x.openai.azure.com"
    azure = resolve.resolve("openai", cfg={})
    return {"direct": direct, "azure": azure}

  def test_stalled_request_gives_up_after_two_bounded_attempts(self) -> None:
    for mode, profile in self._profiles().items():
      with self.subTest(mode=mode):
        transport = _Transport("stall", "stall")
        with self.assertRaises(RuntimeError) as caught:
          self._request_through(profile, transport)
        self.assertEqual(str(caught.exception),
                         "OpenAI sent no image within 300s, 2 attempts; the endpoint may be stalled. "
                         "Run the command again, or try a lower -q or -r.")
        self.assertEqual(transport.timeouts, [{"connect": 5.0, "read": 300.0, "write": 300.0, "pool": 300.0}] * 2)

  def test_stall_then_answer_returns_the_image(self) -> None:
    for mode, profile in self._profiles().items():
      with self.subTest(mode=mode):
        transport = _Transport("stall", "ok")
        resp = self._request_through(profile, transport)
        self.assertEqual((resp.data[0].b64_json, len(transport.timeouts)), (_IMAGE_JSON["data"][0]["b64_json"], 2))


if __name__ == "__main__":
  unittest.main()
