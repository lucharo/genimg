"""The recorded cost comes from the usage each API response reports (issue #113).

Fixtures in tests/fixtures/usage are API responses in each SDK's wire shape; their `_note`
says which counts were returned by a real deployment and which are constructed. No test
here calls a paid API.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from google.genai import types as gtypes
from openai.types import ImagesResponse

from genimg import cost, metadata
from genimg.generate import generate
from genimg.interfaces import GenerateRequest, Usage
from genimg.providers import get
from genimg.providers import google as gp
from genimg.providers import openai as oai
from genimg.registry import ModelSpec

FIXTURES = Path(__file__).parent / "fixtures" / "usage"


def _load(name: str) -> dict:
  data = json.loads((FIXTURES / name).read_text())
  data.pop("_note", None)
  return data


def openai_response(name: str) -> ImagesResponse:
  return ImagesResponse.model_validate(_load(name))


def gemini_response(name: str) -> gtypes.GenerateContentResponse:
  return gtypes.GenerateContentResponse.model_validate(_load(name))


class _OpenAIClient:
  """Answers every images call with one saved response."""

  def __init__(self, resp: ImagesResponse):
    self.resp = resp
    outer = self

    class _Images:
      def generate(self, **_kw):
        return outer.resp

      def edit(self, **_kw):
        return outer.resp

    self.images = _Images()


class _GeminiClient:
  def __init__(self, resp: gtypes.GenerateContentResponse):
    class _Models:
      def generate_content(self, **_kw):
        return resp

    self.models = _Models()


class OpenAIUsageTests(unittest.TestCase):
  def test_reads_the_usage_an_azure_deployment_returned(self) -> None:
    usage = oai.usage_from(openai_response("openai-gpt-image-2.5-sunburst-generate.json"))
    self.assertEqual(usage, Usage(input_text=9, output_image=196))
    # 9 text tokens at $5/M plus 196 image tokens at $30/M.
    self.assertAlmostEqual(oai.price_usage("gpt-image-2.5-sunburst", usage), 0.005925)

  def test_an_edit_prices_its_reference_image_tokens(self) -> None:
    usage = oai.usage_from(openai_response("openai-gpt-image-2.6-sunburst-edit.json"))
    self.assertEqual(usage, Usage(input_text=24, input_image=1323, output_image=1449))
    # $5/M text, $8/M image input, $30/M image output.
    self.assertAlmostEqual(oai.price_usage("gpt-image-2.6-sunburst", usage),
                           (24 * 5 + 1323 * 8 + 1449 * 30) / 1_000_000)

  def test_a_token_kind_without_a_published_rate_leaves_the_usage_unpriced(self) -> None:
    usage = oai.usage_from(openai_response("openai-gpt-image-2-edit.json"))
    self.assertEqual(usage.input_image, 1323)
    self.assertIsNone(oai.price_usage("gpt-image-2", usage))

  def test_a_breakdown_short_of_its_total_is_unpriced(self) -> None:
    for field, value in (("output_tokens", 1500), ("input_tokens", 1400), ("total_tokens", 3000)):
      with self.subTest(field=field):
        data = _load("openai-gpt-image-2.6-sunburst-edit.json")
        data["usage"][field] = value
        self.assertIsNone(oai.usage_from(ImagesResponse.model_validate(data)))

  def test_a_response_without_usage_reports_none(self) -> None:
    self.assertIsNone(oai.usage_from(openai_response("openai-no-usage.json")))


class GeminiUsageTests(unittest.TestCase):
  def test_image_and_reasoning_tokens_are_priced_separately(self) -> None:
    usage = gp.usage_from(gemini_response("gemini-3.1-flash-image-generate.json"))
    self.assertEqual(usage, Usage(input_text=14, output_text=212, output_image=1120))
    google = get("google")
    # Vertex global: $0.50/M input, $3/M text and reasoning output, $60/M image output.
    self.assertAlmostEqual(google.price_usage("gemini-3.1-flash-image", usage, "global"),
                           (14 * 0.5 + 212 * 3 + 1120 * 60) / 1_000_000)
    # Non-global regions bill 10% more.
    self.assertAlmostEqual(google.price_usage("gemini-3.1-flash-image", usage, "us-central1"),
                           (14 * 0.55 + 212 * 3.3 + 1120 * 66) / 1_000_000)

  def test_nano_banana_3_prices_image_and_thinking_tokens(self) -> None:
    # Token counts from a real 2K generation on 2026-12-09.
    usage = Usage(input_text=14, output_text=1077, output_image=1680, endpoint="vertex:global")
    # Vertex global: $1.50/M input, $7.50/M text and thinking output, $30/M image output.
    self.assertAlmostEqual(get("google").price_usage("gemini-nano-banana-3", usage),
                           (14 * 1.5 + 1077 * 7.5 + 1680 * 30) / 1_000_000)

  def test_an_edit_splits_its_input_image_tokens_out(self) -> None:
    usage = gp.usage_from(gemini_response("gemini-3-pro-image-edit.json"))
    self.assertEqual(usage, Usage(input_text=20, input_image=560, output_text=4, output_image=1120))
    self.assertAlmostEqual(get("google").price_usage("gemini-3-pro-image-preview", usage),
                           (580 * 2 + 4 * 12 + 1120 * 120) / 1_000_000)


class GeminiCacheAndEndpointTests(unittest.TestCase):
  def test_cached_image_tokens_are_billed_once_at_the_cached_rate(self) -> None:
    usage = gp.usage_from(gemini_response("gemini-3-pro-image-edit-cached.json"))
    self.assertEqual(usage, Usage(input_text=20, input_cached=560, output_text=4, output_image=1120))
    self.assertAlmostEqual(get("google").price_usage("gemini-3-pro-image", usage),
                           (20 * 2 + 560 * 0.2 + 4 * 12 + 1120 * 120) / 1_000_000)

  def test_a_cache_count_without_its_breakdown_is_unpriced(self) -> None:
    data = _load("gemini-3-pro-image-edit-cached.json")
    del data["usageMetadata"]["cacheTokensDetails"]
    self.assertIsNone(gp.usage_from(gtypes.GenerateContentResponse.model_validate(data)))

  def test_the_endpoint_decides_the_regional_rate_not_the_region_flag(self) -> None:
    google = get("google")
    tokens = dict(input_text=14, output_image=1120)
    global_usd = (14 * 0.5 + 1120 * 60) / 1_000_000
    # The direct route goes to the Gemini API whatever --region says: global rates.
    self.assertAlmostEqual(google.price_usage("gemini-3.1-flash-image", Usage(**tokens, endpoint="gemini-api"),
                                              "us-central1"), global_usd)
    self.assertAlmostEqual(google.price_usage("gemini-3.1-flash-image", Usage(**tokens, endpoint="vertex:global"),
                                              "us-central1"), global_usd)
    self.assertAlmostEqual(google.price_usage("gemini-3.1-flash-image", Usage(**tokens, endpoint="vertex:us-central1")),
                           (14 * 0.55 + 1120 * 66) / 1_000_000)

  def test_endpoint_is_read_from_the_client(self) -> None:
    from google import genai
    with patch.dict("os.environ", {}, clear=True):
      direct = genai.Client(api_key="not-a-key")  # builds a client; makes no request
    self.assertEqual(gp.endpoint_of(direct), "gemini-api")

    class Api:
      vertexai, location = True, "europe-west4"

    class VertexClient:
      _api_client, vertexai = Api(), True

    self.assertEqual(gp.endpoint_of(VertexClient()), "vertex:europe-west4")
    self.assertIsNone(gp.endpoint_of(object()))

  def test_a_missing_reasoning_or_prompt_count_is_unpriced(self) -> None:
    for field in ("thoughtsTokenCount", "promptTokenCount"):
      with self.subTest(missing=field):
        data = _load("gemini-3.1-flash-image-generate.json")
        del data["usageMetadata"][field]
        self.assertIsNone(gp.usage_from(gtypes.GenerateContentResponse.model_validate(data)))

  def test_tool_use_input_is_unpriced(self) -> None:
    data = _load("gemini-3.1-flash-image-generate.json")
    data["usageMetadata"]["toolUsePromptTokenCount"] = 30
    data["usageMetadata"]["totalTokenCount"] += 30
    self.assertIsNone(gp.usage_from(gtypes.GenerateContentResponse.model_validate(data)))

  def test_an_output_breakdown_short_of_the_total_is_unpriced(self) -> None:
    data = _load("gemini-3-pro-image-edit.json")
    data["usageMetadata"]["candidatesTokensDetails"] = [{"modality": "TEXT", "tokenCount": 4}]
    self.assertIsNone(gp.usage_from(gtypes.GenerateContentResponse.model_validate(data)))


class RecordedCostTests(unittest.TestCase):
  def _generate(self, provider: str, model: str, client, n: int = 1):
    out = Path(tempfile.mkdtemp()) / "x.png"
    req = GenerateRequest(prompt="a red square", output=out, model=model, n=n)
    target = oai if provider == "openai" else gp
    with patch.object(target, "get_client", return_value=client):
      return generate(req), out

  def test_generation_records_the_cost_its_usage_priced(self) -> None:
    resp = openai_response("openai-gpt-image-2.5-sunburst-generate.json")
    result, _ = self._generate("openai", "gpt-image-2.5-sunburst", _OpenAIClient(resp), n=2)
    self.assertEqual(result.usage, [Usage(input_text=9, output_image=196)] * 2)
    self.assertAlmostEqual(result.cost_usd, 2 * 0.005925)

  def test_gemini_generation_records_its_usage_cost(self) -> None:
    resp = gemini_response("gemini-3.1-flash-image-generate.json")
    result, out = self._generate("google", "gemini-3.1-flash-image", _GeminiClient(resp))
    self.assertTrue(out.exists())
    self.assertAlmostEqual(result.cost_usd, (14 * 0.5 + 212 * 3 + 1120 * 60) / 1_000_000)

  def test_a_failed_variant_leaves_the_usage_cost_unknown(self) -> None:
    import itertools
    import threading
    resp = openai_response("openai-gpt-image-2.5-sunburst-generate.json")
    counter, lock = itertools.count(1), threading.Lock()

    class _Flaky(_OpenAIClient):
      def __init__(self):
        super().__init__(resp)
        outer, ok = self, self.images.generate

        class _Images:
          def generate(self, **kw):
            with lock:
              seq = next(counter)
            if seq == 2:
              raise RuntimeError("lost after billing")
            return ok(**kw)

        outer.images = _Images()

    result, _ = self._generate("openai", "gpt-image-2.5-sunburst", _Flaky(), n=3)
    self.assertEqual(len(result.paths), 2)
    self.assertEqual(result.usage.count(None), 1)
    self.assertIsNone(result.cost_usd)

  def test_missing_usage_leaves_the_cost_unrecorded(self) -> None:
    resp = openai_response("openai-no-usage.json")
    result, _ = self._generate("openai", "gpt-image-2.5-sunburst", _OpenAIClient(resp))
    self.assertEqual(result.usage, [None])
    self.assertIsNone(result.cost_usd)

  def test_metadata_labels_only_the_pre_call_figure_an_estimate(self) -> None:
    spec = ModelSpec("openai", "gpt-image-2.5-sunburst", region=None, quality_rank=0)
    resp = openai_response("openai-gpt-image-2.5-sunburst-generate.json")
    result, out = self._generate("openai", "gpt-image-2.5-sunburst", _OpenAIClient(resp))
    common = dict(gen_id="g1", prompt="a red square", alias="oai:gi25", spec=spec, paths=[out],
                  n=1, cost_usd=0.0059, quality="low")

    billed = metadata.build(**common, cost_usd_billed=result.cost_usd, usage=result.usage)
    self.assertEqual(billed["cost_usd_billed"], 0.005925)
    self.assertEqual(billed["usage"][0]["output_image"], 196)
    self.assertEqual(cost.format_recorded(billed), "$0.0059")

    estimated = metadata.build(**common, cost_usd_billed=None, usage=[None])
    self.assertIsNone(estimated["cost_usd_billed"])
    self.assertEqual(cost.format_recorded(estimated), "$0.0059 (estimate)")

  def test_history_totals_prefer_the_usage_cost(self) -> None:
    with tempfile.TemporaryDirectory() as d, patch.object(metadata, "META_DIR", Path(d)):
      Path(d, "a.json").write_text(json.dumps({"provider": "openai", "billing": "api",
                                               "cost_usd_estimated": 0.0059, "cost_usd_billed": 0.005925}))
      Path(d, "b.json").write_text(json.dumps({"provider": "openai", "billing": "api",
                                               "cost_usd_estimated": 0.04}))
      from genimg import history
      total, count = history.total_spent()
    self.assertAlmostEqual(total, 0.045925)
    self.assertEqual(count, 2)


if __name__ == "__main__":
  unittest.main()
