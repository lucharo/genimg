"""Tests for Nano Banana 3 vision modes (custom WxH, --transparent, multi-layer outputs,
--mask, --svg, --example BEFORE:AFTER, and `genimg upscale`). No paid API calls."""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import typer
from google.genai import types as gtypes
from PIL import Image
from rich.console import Console
from typer.testing import CliRunner

from genimg import cli, grid, metadata, providers
from genimg.generate import generate
from genimg.interfaces import GenerateRequest, GenerateResult
from genimg.providers import base as pbase
from genimg.providers import google as gp
from genimg.providers import openai as oai
from genimg.registry import ModelSpec


def _png_bytes(size: tuple[int, int] = (64, 64), *, mode: str = "RGB", color=(10, 20, 30)) -> bytes:
  buf = io.BytesIO()
  Image.new(mode, size, color).save(buf, format="PNG")
  return buf.getvalue()


def _make_png(path: Path, size: tuple[int, int] = (64, 64), *, mode: str = "RGB", color=(10, 20, 30)) -> Path:
  path.write_bytes(_png_bytes(size, mode=mode, color=color))
  return path


def _gemini_resp(parts: list[gtypes.Part], *, prompt_tokens: int | None = 10,
                 out_image: int = 1680, thoughts: int = 0) -> gtypes.GenerateContentResponse:
  total = (prompt_tokens or 0) + out_image + thoughts
  meta_kwargs = {
    "candidates_token_count": out_image,
    "candidates_tokens_details": [gtypes.ModalityTokenCount(modality="IMAGE", token_count=out_image)],
    "total_token_count": total,
  }
  if prompt_tokens is not None:
    meta_kwargs["prompt_token_count"] = prompt_tokens
    meta_kwargs["prompt_tokens_details"] = [gtypes.ModalityTokenCount(modality="TEXT", token_count=prompt_tokens)]
  if thoughts:
    meta_kwargs["thoughts_token_count"] = thoughts
  return gtypes.GenerateContentResponse(
    candidates=[gtypes.Candidate(content=gtypes.Content(role="model", parts=parts))],
    usage_metadata=gtypes.GenerateContentResponseUsageMetadata(**meta_kwargs),
  )


class _RecordingGeminiClient:
  vertexai = True

  class _ApiClient:
    location = "global"

  _api_client = _ApiClient()

  def __init__(self, responses: list[gtypes.GenerateContentResponse]):
    self.calls: list[dict] = []
    self._responses = list(responses)
    outer = self

    class _Models:
      def generate_content(self, **kw):
        outer.calls.append(kw)
        return outer._responses.pop(0)

    self.models = _Models()


class CustomSizeAndPricingTests(unittest.TestCase):
  def test_parse_and_bounds(self) -> None:
    self.assertEqual(pbase.parse_custom_size("1440X900"), (1440, 900))
    self.assertEqual(pbase.normalize_resolution("1440X900"), "1440x900")
    self.assertIsNone(pbase.custom_size_error(1440, 900))
    self.assertIsNotNone(pbase.custom_size_error(100, 100))     # < 0.26 MP
    self.assertIsNotNone(pbase.custom_size_error(3000, 3000))   # > 4.2 MP
    self.assertIsNotNone(pbase.custom_size_error(4000, 400))    # > 8:1 ratio

  def test_nb3_capabilities_and_pricing_for_custom_wxh(self) -> None:
    google = providers.get("google")
    caps = google.capabilities("gemini-nano-banana-3")
    self.assertTrue(caps.custom_size and caps.transparent and caps.mask_edit and caps.svg_layering)
    self.assertEqual(caps.upscale_resolutions, frozenset({"2K", "4K", "8K"}))
    self.assertTrue(caps.supports_size("1440x900", None))
    self.assertFalse(caps.supports_size("1440x900", "16:9"))
    # <= 1 MP bills at 1K ($0.034), > 1 MP bills at 2K ($0.05).
    self.assertEqual(google.price("gemini-nano-banana-3", resolution="1024x1024"), 0.034)
    self.assertEqual(google.price("gemini-nano-banana-3", resolution="1440x900"), 0.05)

  def test_non_nb3_rejects_nb3_only_options_via_library(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    img = _make_png(tmp / "in.png")
    msk = _make_png(tmp / "m.png")
    out = tmp / "out.png"
    for kwargs in (
      {"transparent": True},
      {"task": "svg_layering"},
      {"task": "upscale", "input": img},
      {"mask": msk, "input": img},
      {"resolution": "1440x900"},
    ):
      with self.subTest(**kwargs):
        req = GenerateRequest(prompt="x", output=out, model="gemini-3.1-flash-image", **kwargs)
        with self.assertRaises(RuntimeError):
          gp.GeminiImageGen().generate(req)
    # OpenAI also refuses NB3-only modes via library callers.
    with self.assertRaises(RuntimeError):
      oai.OpenAIImageGen()._request(GenerateRequest(prompt="x", output=out, model="gpt-image-2", transparent=True))


class GeminiVisionModesTests(unittest.TestCase):
  def setUp(self) -> None:
    self.tmp = Path(tempfile.mkdtemp())

  def test_transparent_preserves_rgba_and_survives_metadata_embed(self) -> None:
    rgba_bytes = _png_bytes((64, 64), mode="RGBA", color=(255, 0, 0, 0))
    resp = _gemini_resp([gtypes.Part.from_bytes(data=rgba_bytes, mime_type="image/png")])
    client = _RecordingGeminiClient([resp])
    out = self.tmp / "cutout.png"
    req = GenerateRequest(prompt="cut out fox", output=out, model="gdm:nb3", transparent=True, resolution="1440x900")
    with patch.object(gp, "get_client", return_value=client):
      res = generate(req)
    self.assertEqual(res.paths, [out])
    cfg = client.calls[0]["config"]
    self.assertEqual(cfg.image_config.background, gtypes.Background.TRANSPARENT)
    self.assertEqual(cfg.image_config.image_output_options.mime_type, "image/png")
    self.assertEqual(cfg.image_config.image_size, "1440x900")
    with Image.open(out) as im:
      self.assertEqual(im.mode, "RGBA")
      self.assertEqual(im.getpixel((0, 0))[3], 0)
    # Metadata PNG chunk embedding keeps RGBA alpha intact.
    meta = metadata.build(
      gen_id="g1", prompt="cut out fox", alias="gdm:nb3",
      spec=ModelSpec("google", "gemini-nano-banana-3", "global", 10),
      paths=res.paths, n=1, cost_usd=0.05, transparent=True,
    )
    metadata.embed_into_images(meta)
    with Image.open(out) as im:
      self.assertEqual(im.mode, "RGBA")
      self.assertEqual(im.getpixel((0, 0))[3], 0)

  def test_multilayer_single_call_writes_all_layers(self) -> None:
    parts = [
      gtypes.Part.from_bytes(data=_png_bytes((64, 64), mode="RGB"), mime_type="image/png"),
      gtypes.Part.from_bytes(data=_png_bytes((64, 64), mode="RGBA", color=(0, 0, 0, 0)), mime_type="image/png"),
      gtypes.Part.from_bytes(data=_png_bytes((64, 64), mode="RGBA", color=(0, 0, 0, 0)), mime_type="image/png"),
    ]
    client = _RecordingGeminiClient([_gemini_resp(parts)])
    out = self.tmp / "desk.png"
    req = GenerateRequest(prompt="decompose layers", output=out, model="gdm:nb3")
    with patch.object(gp, "get_client", return_value=client):
      res = generate(req)
    expected = [self.tmp / f"desk_layer{i}.png" for i in range(3)]
    self.assertEqual(res.paths, expected)
    for p in expected:
      self.assertTrue(p.exists())
    with Image.open(expected[1]) as im:
      self.assertEqual(im.mode, "RGBA")

  def test_svg_layering_writes_svg_and_preview_without_overwriting_input(self) -> None:
    svg_xml = b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><text>Hello</text></svg>'
    png_bytes = _png_bytes((100, 100))
    parts = [
      gtypes.Part.from_bytes(data=svg_xml, mime_type="image/svg+xml"),
      gtypes.Part.from_bytes(data=png_bytes, mime_type="image/png"),
    ]
    client = _RecordingGeminiClient([_gemini_resp(parts)])
    src = _make_png(self.tmp / "diagram.png", (100, 100))
    src_before = src.read_bytes()
    out = self.tmp / "diagram.svg"
    req = GenerateRequest(prompt="convert to svg", output=out, model="gdm:nb3", input=src, task="svg_layering")
    with patch.object(gp, "get_client", return_value=client):
      res = generate(req)
    self.assertEqual(res.paths, [out, self.tmp / "diagram_preview.png"])
    self.assertEqual(out.read_bytes(), svg_xml)
    self.assertEqual(src.read_bytes(), src_before)  # input PNG never clobbered
    cfg = client.calls[0]["config"]
    self.assertEqual(cfg.image_config.task, gtypes.ImageTask.SVG_LAYERING)
    self.assertEqual(cfg.http_options.timeout, gp._LONG_CALL_TIMEOUT_MS)
    # Metadata + provenance handle .svg outputs cleanly.
    meta = metadata.build(
      gen_id="g_svg", prompt="convert to svg", alias="gdm:nb3",
      spec=ModelSpec("google", "gemini-nano-banana-3", "global", 10),
      paths=res.paths, n=1, cost_usd=0.05, input=src, task="svg_layering",
    )
    metadata.embed_into_images(meta)
    self.assertEqual(meta["task"], "svg_layering")
    self.assertEqual(meta["outputs"][0]["format"], "svg")
    self.assertTrue(grid._data_uri(out).startswith("data:image/svg+xml;base64,"))

  def test_svg_fallback_without_svg_part_does_not_overwrite_input_png(self) -> None:
    png_bytes = _png_bytes((100, 100), color=(99, 88, 77))
    client = _RecordingGeminiClient([_gemini_resp([gtypes.Part.from_bytes(data=png_bytes, mime_type="image/png")])])
    src = _make_png(self.tmp / "diagram.png", (100, 100), color=(1, 2, 3))
    src_before = src.read_bytes()
    out = self.tmp / "diagram.svg"
    req = GenerateRequest(prompt="convert", output=out, model="gdm:nb3", input=src, task="svg_layering")
    with patch.object(gp, "get_client", return_value=client):
      res = generate(req)
    self.assertEqual(res.paths, [self.tmp / "diagram_preview.png"])
    self.assertEqual(src.read_bytes(), src_before)

  def test_svg_preview_collision_with_input_and_multi_svg_layers(self) -> None:
    # Input literally named diagram_preview.png must not be overwritten when output is diagram.svg.
    src = _make_png(self.tmp / "diagram_preview.png", (64, 64), color=(1, 2, 3))
    src_before = src.read_bytes()
    svg1 = b'<svg xmlns="http://www.w3.org/2000/svg"><g id="bg"/></svg>'
    svg2 = b'<svg xmlns="http://www.w3.org/2000/svg"><text>Top</text></svg>'
    prev = _png_bytes((64, 64), color=(44, 55, 66))
    client = _RecordingGeminiClient([_gemini_resp([
      gtypes.Part.from_bytes(data=svg1, mime_type="image/svg+xml"),
      gtypes.Part.from_bytes(data=svg2, mime_type="image/svg+xml"),
      gtypes.Part.from_bytes(data=prev, mime_type="image/png"),
    ])])
    out = self.tmp / "diagram.svg"
    req = GenerateRequest(prompt="layers", output=out, model="gdm:nb3", input=src, task="svg_layering")
    with patch.object(gp, "get_client", return_value=client):
      res = generate(req)
    self.assertEqual(res.paths, [
      self.tmp / "diagram_layer0.svg",
      self.tmp / "diagram_layer1.svg",
      self.tmp / "diagram_preview_out1.png",
    ])
    self.assertEqual((self.tmp / "diagram_layer0.svg").read_bytes(), svg1)
    self.assertEqual((self.tmp / "diagram_layer1.svg").read_bytes(), svg2)
    self.assertEqual(src.read_bytes(), src_before)

  def test_upscale_forwards_req_project_to_vertex_client(self) -> None:
    small = _make_png(self.tmp / "u.png", (64, 64))
    out = self.tmp / "u_4k.png"
    resp = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((64, 64)), mime_type="image/png")],
                        prompt_tokens=None, out_image=3780)
    client = _RecordingGeminiClient([resp])
    captured: dict = {}

    def fake_get_client(*, region=None, project=None, profile=None):
      captured["region"] = region
      captured["project"] = project
      return client

    with patch.object(gp, "get_client", side_effect=fake_get_client):
      generate(GenerateRequest(prompt="", output=out, model="gdm:nb3",
                               input=small, resolution="4K", task="upscale", project="proj-b"))
    self.assertEqual(captured, {"region": "global", "project": "proj-b"})

  def test_transparent_omits_image_output_options_on_direct_api(self) -> None:
    from google.genai import models as gmodels

    req = GenerateRequest(prompt="cutout", output=self.tmp / "c.png", model="gemini-nano-banana-3", transparent=True)
    direct_cfg = gp.GeminiImageGen._config(req, vertex=False)
    self.assertEqual(direct_cfg.image_config.background, gtypes.Background.TRANSPARENT)
    self.assertIsNone(direct_cfg.image_config.image_output_options)
    # Must serialize through google-genai's Developer API (mldev) transformer without ValueError.
    mldev_wire = gmodels._ImageConfig_to_mldev(direct_cfg.image_config)
    self.assertEqual(mldev_wire["background"], gtypes.Background.TRANSPARENT)

    vertex_cfg = gp.GeminiImageGen._config(req, vertex=True)
    self.assertEqual(vertex_cfg.image_config.image_output_options.mime_type, "image/png")

  def test_mask_combined_with_examples_includes_both(self) -> None:
    ex_b = _make_png(self.tmp / "eb.png")
    ex_a = _make_png(self.tmp / "ea.png")
    base = _make_png(self.tmp / "base.png", (128, 96))
    msk = _make_png(self.tmp / "msk.png", (128, 96), mode="L", color=255)
    req = GenerateRequest(prompt="swap", output=self.tmp / "out.png", model="gdm:nb3",
                          input=base, mask=msk, examples=[(ex_b, ex_a)])
    contents = gp.GeminiImageGen._contents("swap", req)
    self.assertEqual(contents[0], "Example 1 input:")
    self.assertEqual(contents[2], "Example 1 output:")
    self.assertEqual(contents[4].image_metadata.reference_type, gtypes.ImageReferenceType.BASE_IMAGE)
    self.assertEqual(contents[5].image_metadata.reference_type, gtypes.ImageReferenceType.MASK)
    self.assertEqual(contents[6], "swap")

  def test_binary_mask_tags_base_and_mask_and_checks_dimensions(self) -> None:
    base = _make_png(self.tmp / "base.png", (128, 96), mode="RGBA")
    good_mask = _make_png(self.tmp / "mask.png", (128, 96), mode="L", color=255)
    bad_mask = _make_png(self.tmp / "bad_mask.png", (64, 64), mode="L", color=255)
    out = self.tmp / "edited.png"

    # Dimension mismatch fails before any API call.
    client = _RecordingGeminiClient([])
    req_bad = GenerateRequest(prompt="swap", output=out, model="gdm:nb3", input=base, mask=bad_mask)
    with patch.object(gp, "get_client", return_value=client):
      with self.assertRaisesRegex(RuntimeError, "must match"):
        generate(req_bad)
    self.assertEqual(client.calls, [])

    # Matching dimensions send BASE_IMAGE + MASK parts and omit image_size/aspect_ratio.
    resp = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((128, 96)), mime_type="image/png")])
    client = _RecordingGeminiClient([resp])
    req = GenerateRequest(prompt="swap cup", output=out, model="gdm:nb3", input=base, mask=good_mask,
                          resolution="2K", aspect_ratio="16:9")
    with patch.object(gp, "get_client", return_value=client):
      res = generate(req)
    self.assertEqual(res.paths, [out])
    contents = client.calls[0]["contents"]
    self.assertEqual(contents[0].image_metadata.reference_type, gtypes.ImageReferenceType.BASE_IMAGE)
    self.assertEqual(contents[1].image_metadata.reference_type, gtypes.ImageReferenceType.MASK)
    self.assertEqual(contents[2], "swap cup")
    # image_config omitted so saved defaults never trigger 400 on masked edits.
    self.assertIsNone(client.calls[0]["config"].image_config)

  def test_examples_interleave_separate_parts_on_google_and_order_on_openai(self) -> None:
    ex_b = _make_png(self.tmp / "ex_before.png")
    ex_a = _make_png(self.tmp / "ex_after.png")
    query = _make_png(self.tmp / "query.png")
    out = self.tmp / "out.png"

    req_g = GenerateRequest(prompt="apply callouts", output=out, model="gdm:nb3",
                            input=query, examples=[(ex_b, ex_a)])
    contents = gp.GeminiImageGen._contents(req_g.prompt, req_g)
    self.assertEqual(contents[0], "Example 1 input:")
    self.assertIsInstance(contents[1], Image.Image)
    self.assertEqual(contents[2], "Example 1 output:")
    self.assertIsInstance(contents[3], Image.Image)
    self.assertEqual(contents[4], "Query input:")
    self.assertIsInstance(contents[5], Image.Image)
    self.assertEqual(contents[6], "apply callouts")

    # OpenAI passes [before, after, query] in order with explicit 1-based legend.
    recorded: dict = {}

    class _FakeOpenAI:
      class images:
        @staticmethod
        def edit(**kw):
          recorded["image_names"] = [Path(h.name).name for h in kw["image"]]
          recorded["prompt"] = kw["prompt"]
          return "ok"

    req_o = GenerateRequest(prompt="apply style", output=out, model="gpt-image-2.5-sunburst",
                            input=query, examples=[(ex_b, ex_a)])
    with patch.object(oai, "get_client", return_value=_FakeOpenAI()):
      oai.OpenAIImageGen()._request(req_o)
    self.assertEqual(recorded["image_names"], ["ex_before.png", "ex_after.png", "query.png"])
    self.assertIn("Images 1 and 2 are Example 1", recorded["prompt"])
    self.assertIn("Image 3 is the query input", recorded["prompt"])

  def test_upscale_zero_prompt_tokens_and_auto_two_step_8k(self) -> None:
    small = _make_png(self.tmp / "small.png", (512, 512))
    large = _make_png(self.tmp / "large.png", (2048, 1200))
    self.assertTrue(gp.needs_two_step_8k([small]))
    self.assertFalse(gp.needs_two_step_8k([large]))

    # 1-step 4K with omitted prompt_token_count (real Vertex UPSCALE shape).
    resp_4k = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((128, 128)), mime_type="image/png")],
                           prompt_tokens=None, out_image=3780, thoughts=0)
    client_4k = _RecordingGeminiClient([resp_4k])
    out_4k = self.tmp / "up4k.png"
    with patch.object(gp, "get_client", return_value=client_4k):
      res = generate(GenerateRequest(prompt="", output=out_4k, model="gdm:nb3",
                                     input=small, resolution="4K", task="upscale"))
    self.assertEqual(res.paths, [out_4k])
    self.assertEqual(len(client_4k.calls), 1)
    call = client_4k.calls[0]
    self.assertEqual(call["config"].response_modalities, ["IMAGE"])
    self.assertEqual(call["config"].image_config.task, gtypes.ImageTask.UPSCALE)
    self.assertEqual(call["config"].image_config.image_size, "4K")
    self.assertIsNone(call["config"].thinking_config)
    self.assertTrue(all(isinstance(p, gtypes.Part) and p.inline_data is not None for p in call["contents"]))
    self.assertAlmostEqual(res.cost_usd, 3780 * 30.0 / 1_000_000)

    # Auto 2-step 2K -> 8K on sub-2K input makes two calls and sums both usages.
    resp_2k = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((128, 128)), mime_type="image/png")],
                           prompt_tokens=None, out_image=1680)
    resp_8k = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((128, 128)), mime_type="image/png")],
                           prompt_tokens=None, out_image=11340)
    client_8k = _RecordingGeminiClient([resp_2k, resp_8k])
    out_8k = self.tmp / "up8k.png"
    with patch.object(gp, "get_client", return_value=client_8k):
      res_8k = generate(GenerateRequest(prompt="", output=out_8k, model="gdm:nb3",
                                        input=small, resolution="8K", task="upscale"))
    self.assertEqual(len(client_8k.calls), 2)
    self.assertEqual(client_8k.calls[0]["config"].image_config.image_size, "2K")
    self.assertEqual(client_8k.calls[1]["config"].image_config.image_size, "8K")
    self.assertEqual(client_8k.calls[1]["config"].http_options.timeout, gp._LONG_CALL_TIMEOUT_MS)
    self.assertAlmostEqual(res_8k.cost_usd, (1680 + 11340) * 30.0 / 1_000_000)

  def test_mixed_8k_upscale_only_preprocesses_sub_2k_inputs_and_rejects_n_gt_1(self) -> None:
    small = _make_png(self.tmp / "small.png", (512, 512), color=(10, 10, 10))
    big = _make_png(self.tmp / "big.png", (2048, 1200), color=(200, 100, 50))
    big_bytes = big.read_bytes()
    out = self.tmp / "mix.png"

    # n > 1 on upscale is rejected cleanly before any API call.
    with self.assertRaisesRegex(RuntimeError, "n=1"):
      gp.GeminiImageGen().generate(
        GenerateRequest(prompt="", output=out, model="gemini-nano-banana-3",
                        input=small, resolution="4K", task="upscale", n=2)
      )

    # Mixed [big, small]: step 1 receives ONLY small (1 image); step 2 receives [original big, 2K small].
    mid_small = _png_bytes((128, 128), color=(33, 44, 55))
    resp_2k = _gemini_resp([gtypes.Part.from_bytes(data=mid_small, mime_type="image/png")],
                           prompt_tokens=None, out_image=1680)
    resp_8k = _gemini_resp([
      gtypes.Part.from_bytes(data=_png_bytes((64, 64)), mime_type="image/png"),
      gtypes.Part.from_bytes(data=_png_bytes((64, 64)), mime_type="image/png"),
    ], prompt_tokens=None, out_image=22680)
    client = _RecordingGeminiClient([resp_2k, resp_8k])
    with patch.object(gp, "get_client", return_value=client):
      res = generate(GenerateRequest(prompt="", output=out, model="gdm:nb3",
                                     input=big, refs=[small], resolution="8K", task="upscale"))
    self.assertEqual(res.paths, [self.tmp / "mix_1.png", self.tmp / "mix_2.png"])
    self.assertEqual(len(client.calls[0]["contents"]), 1)  # only the sub-2K image went through 2K
    self.assertEqual(len(client.calls[1]["contents"]), 2)
    self.assertEqual(client.calls[1]["contents"][0].inline_data.data, big_bytes)  # untouched original 4K/2K
    self.assertEqual(client.calls[1]["contents"][1].inline_data.data, mid_small)  # 2K intermediate in original slot

  def test_two_step_8k_preserves_jpeg_mime_from_first_pass(self) -> None:
    small = _make_png(self.tmp / "s.png", (512, 512))
    out = self.tmp / "s_8k.png"
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (12, 34, 56)).save(buf, format="JPEG")
    mid_jpeg = buf.getvalue()
    resp_2k = _gemini_resp([gtypes.Part.from_bytes(data=mid_jpeg, mime_type="image/jpeg")],
                           prompt_tokens=None, out_image=1680)
    resp_8k = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((64, 64)), mime_type="image/png")],
                           prompt_tokens=None, out_image=11340)
    client = _RecordingGeminiClient([resp_2k, resp_8k])
    with patch.object(gp, "get_client", return_value=client):
      generate(GenerateRequest(prompt="", output=out, model="gdm:nb3",
                               input=small, resolution="8K", task="upscale"))
    step2_part = client.calls[1]["contents"][0]
    self.assertEqual(step2_part.inline_data.mime_type, "image/jpeg")
    self.assertEqual(step2_part.inline_data.data, mid_jpeg)

  def test_upscale_detects_jpeg_bytes_under_png_filename(self) -> None:
    fake_png = self.tmp / "misnamed.png"
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (77, 88, 99)).save(buf, format="JPEG")
    fake_png.write_bytes(buf.getvalue())
    part = gp._image_part_from_path(fake_png)
    self.assertEqual(part.inline_data.mime_type, "image/jpeg")
    self.assertEqual(part.inline_data.data, buf.getvalue())

  def test_single_and_case_insensitive_collision_guards(self) -> None:
    # Single-raster -n 2 with input image_1.png and -o image.png must not overwrite image_1.png.
    src = _make_png(self.tmp / "image_1.png", (64, 64), color=(1, 2, 3))
    src_bytes = src.read_bytes()
    r1 = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((64, 64), color=(9, 9, 9)), mime_type="image/png")])
    r2 = _gemini_resp([gtypes.Part.from_bytes(data=_png_bytes((64, 64), color=(8, 8, 8)), mime_type="image/png")])
    client = _RecordingGeminiClient([r1, r2])
    with patch.object(gp, "get_client", return_value=client):
      res = generate(GenerateRequest(prompt="edit", output=self.tmp / "image.png", model="gdm:nb3",
                                     input=src, n=2))
    self.assertEqual(src.read_bytes(), src_bytes)
    self.assertIn(self.tmp / "image_1_out1.png", res.paths)

    # Case-insensitive filesystem identity check via samefile().
    from genimg.interfaces import IImageGen, avoid_input_collision

    upper = _make_png(self.tmp / "Photo_preview.PNG", (32, 32), color=(4, 5, 6))
    reserved = {upper.resolve()}
    lower = self.tmp / "Photo_preview.png"
    picked = avoid_input_collision(lower, reserved)
    if lower.exists() and lower.samefile(upper):
      self.assertEqual(picked.name, "Photo_preview_out1.png")

    # OpenAI & Codex shared safe_numbered_paths never overwrite example before/after files.
    ex_before = _make_png(self.tmp / "before.png", (32, 32), color=(1, 1, 1))
    ex_after = _make_png(self.tmp / "result_1.png", (32, 32), color=(2, 2, 2))
    ex_req = GenerateRequest(prompt="style", output=self.tmp / "result.png", model="gpt-image-2",
                             n=2, examples=[(ex_before, ex_after)])
    safe = IImageGen.safe_numbered_paths(ex_req)
    self.assertEqual(safe[0].name, "result_1_out1.png")
    self.assertEqual(safe[1].name, "result_2.png")

  def test_draw_studio_status_recognizes_multilayer_outputs(self) -> None:
    from unittest.mock import MagicMock

    from genimg import draw
    with (patch.object(metadata, "GENIMG_HOME", self.tmp),
          patch.object(metadata, "GEN_DIR", self.tmp / "generations")):
      studio = draw.Studio([], "gdm:nb3")
      base_out = studio.gen_dir / "draw_m1.png"
      for idx in (1, 0):
        (studio.gen_dir / f"draw_m1_layer{idx}.png").write_bytes(b"png")
      proc = MagicMock()
      proc.poll.return_value = 0
      log = studio.workdir / "m1.log"
      log.write_text("")
      studio.jobs["m1"] = draw._Job("m1", "gdm:nb3", proc, base_out, log)
      st = studio.status("m1")
    self.assertEqual(st["status"], "done")
    self.assertEqual([x["fileName"] for x in st["layers"]], ["draw_m1_layer0.png", "draw_m1_layer1.png"])

  def test_history_view_handles_svg_outputs_without_crashing(self) -> None:
    from genimg import history_view

    spec = ModelSpec("google", "gemini-nano-banana-3", region="global", quality_rank=11)
    svg_path = self.tmp / "diagram.svg"
    svg_path.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    preview_path = _make_png(self.tmp / "diagram_preview.png", (32, 32))

    # Case 1: SVG + companion PNG preview built through real metadata.build() (dict outputs)
    entry_with_preview = metadata.build(
      gen_id="gen-svg-1",
      prompt="diagram",
      alias="gdm:nb3",
      spec=spec,
      paths=[svg_path, preview_path],
      n=1,
      cost_usd=0.04,
      task="svg_layering",
    )
    items = history_view.flatten_entries([entry_with_preview])
    self.assertEqual(history_view._preview_source(items[0]), preview_path.resolve())

    # Case 1b: Collision-renamed preview (diagram_preview_out1.png) with layered SVG (diagram_layer0.svg)
    layer_svg = self.tmp / "diagram_layer0.svg"
    layer_svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    renamed_preview = _make_png(self.tmp / "diagram_preview_out1.png", (32, 32))
    entry_renamed = metadata.build(
      gen_id="gen-svg-1b",
      prompt="diagram",
      alias="gdm:nb3",
      spec=spec,
      paths=[layer_svg, renamed_preview],
      n=1,
      cost_usd=0.04,
      task="svg_layering",
    )
    renamed_items = history_view.flatten_entries([entry_renamed])
    self.assertEqual(history_view._preview_source(renamed_items[0]), renamed_preview.resolve())

    # Case 1c: Stem containing "_layer" with -n 2 variants matches variant 2 to its own preview, not variant 1.
    v1_svg = self.tmp / "architecture_layers_1.svg"
    v2_svg = self.tmp / "architecture_layers_2.svg"
    v1_svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    v2_svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    v1_prev = _make_png(self.tmp / "architecture_layers_1_preview.png", (32, 32))
    v2_prev = _make_png(self.tmp / "architecture_layers_2_preview.png", (32, 32))
    entry_n2 = metadata.build(
      gen_id="gen-svg-n2",
      prompt="diagram",
      alias="gdm:nb3",
      spec=spec,
      paths=[v1_svg, v1_prev, v2_svg, v2_prev],
      n=2,
      cost_usd=0.08,
      task="svg_layering",
    )
    n2_items = history_view.flatten_entries([entry_n2])
    self.assertEqual(history_view._preview_source(n2_items[2]), v2_prev.resolve())
    # If variant 2's preview is removed, never fall back to variant 1's unrelated preview.
    v2_prev.unlink()
    self.assertIsNone(history_view._preview_source(n2_items[2]))

    # Case 1d: User-named diagram_layer0.svg with literal companion diagram_layer0_preview.png still matches.
    lit_svg = self.tmp / "custom_layer0.svg"
    lit_svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    lit_prev = _make_png(self.tmp / "custom_layer0_preview.png", (32, 32))
    entry_lit = metadata.build(
      gen_id="gen-svg-lit",
      prompt="diagram",
      alias="gdm:nb3",
      spec=spec,
      paths=[lit_svg, lit_prev],
      n=1,
      cost_usd=0.04,
      task="svg_layering",
    )
    lit_items = history_view.flatten_entries([entry_lit])
    self.assertEqual(history_view._preview_source(lit_items[0]), lit_prev.resolve())

    # Case 2: Standalone SVG without any raster preview -> returns None instead of passing SVG to Pillow
    svg_only = self.tmp / "vector_only.svg"
    svg_only.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    entry_only = {"id": "gen-svg-2", "time": "2026-12-09T12:00:00Z", "outputs": [str(svg_only)]}
    only_items = history_view.flatten_entries([entry_only])
    self.assertIsNone(history_view._preview_source(only_items[0]))

    # Case 3: Protocol widget raising on unsupported bytes is caught cleanly
    class _FailingPreview:
      def __init__(self) -> None:
        self.values: list[object] = []

      @property
      def image(self) -> object:
        return self.values[-1] if self.values else None

      @image.setter
      def image(self, val: object) -> None:
        if val is not None:
          raise ValueError("cannot identify image file")
        self.values.append(val)

    fake_widget = _FailingPreview()
    app = history_view.HistoryViewApp(entries=[entry_with_preview])
    with patch.object(app, "query_one", return_value=fake_widget):
      app._set_protocol_preview(items[0])
      self.assertIn("Preview unavailable", app.preview_text)
      self.assertEqual(fake_widget.values, [None])
      app._set_protocol_preview(only_items[0])
      self.assertIn("SVG without raster preview", app.preview_text)


class CLIVisionValidationAndSubcommandTests(unittest.TestCase):
  def setUp(self) -> None:
    self._buf = io.StringIO()
    self._patch = patch.object(cli, "console", Console(file=self._buf, width=200))
    self._patch.start()
    self.addCleanup(self._patch.stop)
    self.tmp = Path(tempfile.mkdtemp())
    self.a = _make_png(self.tmp / "a.png", (512, 512))
    self.b = _make_png(self.tmp / "b.png", (512, 512))
    self.runner = CliRunner()

  def _validate(self, **overrides) -> None:
    defaults = dict(
      provider="google", quality=None, region=None, project=None, auth=None,
      resolution=None, aspect_ratio=None, refs=[], input=None, model_id="gemini-nano-banana-3",
    )
    defaults.update(overrides)
    prov = providers.get(defaults.pop("provider"))
    caps = prov.capabilities(defaults["model_id"])
    cli._validate_provider_flags(prov, caps, **defaults)

  def test_validation_matrix_for_nb3_flags(self) -> None:
    self._validate(resolution="1440x900")
    self._validate(transparent=True)
    self._validate(svg=True, resolution="2K")
    self._validate(input=self.a, mask=self.b)
    self._validate(input=self.a, examples=[(self.a, self.b)])

    # Invalid combos must raise typer.Exit.
    for kwargs in (
      {"resolution": "1440x900", "aspect_ratio": "16:9"},
      {"model_id": "gemini-3.1-flash-image", "resolution": "1440x900"},
      {"model_id": "gemini-3.1-flash-image", "transparent": True},
      {"model_id": "gemini-3.1-flash-image", "svg": True},
      {"mask": self.b},                              # missing --input
      {"input": self.a, "mask": self.b, "svg": True},
      {"input": self.a, "mask": self.b, "resolution": "4K"},
      {"input": self.a, "mask": self.b, "mode": "batch"},
      {"svg": True, "resolution": "4K"},
      {"svg": True, "mode": "batch"},
    ):
      with self.subTest(**kwargs):
        with self.assertRaises(typer.Exit):
          self._validate(**kwargs)

  def test_parse_examples_validation(self) -> None:
    self.assertEqual(cli._parse_examples([f"{self.a}:{self.b}"]), [(self.a, self.b)])
    self.assertEqual(
      cli._split_example_pair(r"C:\images\before.png:D:\images\after.png"),
      (r"C:\images\before.png", r"D:\images\after.png"),
    )
    self.assertEqual(
      cli._split_example_pair("C:/images/before.png:C:/images/after.png"),
      ("C:/images/before.png", "C:/images/after.png"),
    )
    for bad in ("no-colon", ":only-after", "only-before:", r"C:\only-one-path.png"):
      with self.subTest(bad=bad):
        with self.assertRaises(typer.Exit):
          cli._parse_examples([bad])

  def test_upscale_dry_run_and_validation(self) -> None:
    with patch.dict("os.environ", {"GEMINI_API_KEY": "k"}, clear=False):
      res = self.runner.invoke(cli._app, ["upscale", str(self.a), "-r", "8K", "--dry-run"])
    out = self._buf.getvalue()
    self.assertEqual(res.exit_code, 0, out)
    self.assertIn("2-step=2K→8K", out)
    self.assertIn("gdm:nb3", out)

    # Custom WxH rejected on upscale.
    bad = self.runner.invoke(cli._app, ["upscale", str(self.a), "-r", "1440x900", "--dry-run"])
    self.assertNotEqual(bad.exit_code, 0)

  def test_upscale_success_prints_provenance_and_exits_zero(self) -> None:
    out_file = self.tmp / "up_out.png"
    meta_dir = self.tmp / "meta"
    def fake_gen(req, **_kwargs):
      _make_png(out_file, (64, 64))
      return GenerateResult(paths=[out_file], model_used=req.model, cost_usd=0.05)

    with (
      patch.dict("os.environ", {"GEMINI_API_KEY": "k"}, clear=False),
      patch.object(metadata, "META_DIR", meta_dir),
      patch.object(cli, "run_generate", side_effect=fake_gen),
      patch.object(cli.grid_module, "open_in_browser") as mock_open,
    ):
      res = self.runner.invoke(cli._app, ["upscale", str(self.a), "-r", "2K", "-o", str(out_file), "--open"])
    self.assertEqual(res.exit_code, 0, self._buf.getvalue() + (res.output or ""))
    mock_open.assert_called_once_with(out_file)
    self.assertEqual(len(list(meta_dir.glob("*.json"))), 1)

  def test_json_dry_run_with_mask_and_example_emits_valid_json_only(self) -> None:
    import json
    with patch.dict("os.environ", {"GEMINI_API_KEY": "k"}, clear=False):
      res_mask = self.runner.invoke(
        cli._app, ["edit", "-m", "gdm:nb3", "-i", str(self.a), "--mask", str(self.b), "--dry-run", "--json"],
      )
      res_ex = self.runner.invoke(
        cli._app, ["edit", "-m", "gdm:nb3", "-i", str(self.a), "-e", f"{self.a}:{self.b}", "--dry-run", "--json"],
      )
    self.assertEqual(res_mask.exit_code, 0, res_mask.output)
    self.assertEqual(res_ex.exit_code, 0, res_ex.output)
    parsed_mask = json.loads(res_mask.stdout)
    parsed_ex = json.loads(res_ex.stdout)
    self.assertEqual(parsed_mask["model"]["model_id"], "gemini-nano-banana-3")
    self.assertEqual(parsed_ex["model"]["model_id"], "gemini-nano-banana-3")

  def test_metadata_normalizes_mask_and_examples(self) -> None:
    rel = {
      "workdir": str(self.tmp),
      "input": "a.png",
      "mask": "b.png",
      "examples": [{"before": "a.png", "after": "b.png"}],
      "refs": [],
      "outputs": [{"path": "out.png"}],
    }
    norm = metadata.normalize_paths(rel)
    self.assertEqual(norm["mask"], str((self.tmp / "b.png").resolve()))
    self.assertEqual(norm["examples"], [{"before": str((self.tmp / "a.png").resolve()),
                                         "after": str((self.tmp / "b.png").resolve())}])


if __name__ == "__main__":
  unittest.main()
