"""Gemini's text and thought summaries, kept beside the images they came with (#77)."""
from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from google.genai import types
from PIL import Image
from typer.testing import CliRunner

import genimg.providers.google as gp
from genimg import cli, grid, metadata
from genimg.auth.base import AuthInfo
from genimg.interfaces import (
  GenerateRequest,
  GenerateResult,
  IImageGen,
  ModelText,
  ProbeResult,
)


def _png(colour: str) -> bytes:
  buf = io.BytesIO()
  Image.new("RGB", (2, 2), colour).save(buf, "PNG")
  return buf.getvalue()


def _image(colour: str, thought: bool | None = None) -> types.Part:
  return types.Part(inline_data=types.Blob(data=_png(colour), mime_type="image/png"), thought=thought)


def _text(text: str, thought: bool | None = None) -> types.Part:
  return types.Part(text=text, thought=thought)


def _response(*parts: types.Part) -> types.GenerateContentResponse:
  return types.GenerateContentResponse(
    candidates=[types.Candidate(content=types.Content(parts=list(parts)))])


class _FakeClient:
  """A google-genai client whose generate_content answers from `respond(contents)`."""

  def __init__(self, respond):
    self.calls: list[dict] = []
    outer = self

    class Models:
      def generate_content(self, **kwargs):
        outer.calls.append(kwargs)
        return respond(kwargs["contents"])

    self.models = Models()


def _colour(path: Path) -> tuple:
  with Image.open(path) as img:
    return img.convert("RGB").getpixel((0, 0))


class GeminiSingleImageTextTests(unittest.TestCase):
  def setUp(self) -> None:
    self.out = Path(tempfile.mkdtemp()) / "x.png"

  def _generate(self, response, **req) -> tuple[GenerateResult, _FakeClient, str]:
    client = _FakeClient(lambda contents: response)
    request = GenerateRequest(prompt="a fox", output=self.out, model="gemini-3-pro-image", **req)
    printed = io.StringIO()
    with patch.object(gp, "get_client", return_value=client), redirect_stdout(printed):
      result = gp.GeminiImageGen().generate(request)
    return result, client, printed.getvalue()

  def test_text_before_and_after_the_image_and_thoughts_are_kept_apart(self) -> None:
    response = _response(
      _text("Planning a fox ", thought=True), _text("in profile.", thought=True),
      _text("Here is your fox."), _image("red"), _text("It faces left."),
    )

    result, client, printed = self._generate(response, include_thoughts=True)

    self.assertEqual(result.text, [ModelText(text="Here is your fox.\n\nIt faces left.",
                                             thoughts="Planning a fox in profile.")])
    config = client.calls[0]["config"].model_dump(exclude_none=True, mode="json")
    self.assertEqual(config["thinking_config"], {"include_thoughts": True})
    self.assertEqual(printed, "[genimg/google] model said: Here is your fox.\n\nIt faces left.\n")

  def test_thoughts_and_thinking_level_share_one_thinking_config(self) -> None:
    _, client, _ = self._generate(_response(_image("red")), include_thoughts=True, thinking_level="high")

    config = client.calls[0]["config"].model_dump(exclude_none=True, mode="json")
    self.assertEqual(config["thinking_config"], {"include_thoughts": True, "thinking_level": "HIGH"})

  def test_interim_thought_image_is_not_saved_as_the_output(self) -> None:
    response = _response(_image("blue", thought=True), _image("red"))

    result, _, _ = self._generate(response, include_thoughts=True)

    self.assertEqual(result.paths, [self.out])
    self.assertEqual(_colour(self.out), (255, 0, 0))
    self.assertEqual(result.text, [])

  def test_response_with_no_text_records_no_text(self) -> None:
    result, client, printed = self._generate(_response(_image("red")))

    self.assertEqual(result.text, [])
    self.assertIsNone(client.calls[0]["config"].thinking_config)
    self.assertEqual(printed, "")

  def test_refusal_without_an_image_prints_the_model_text_and_fails(self) -> None:
    client = _FakeClient(lambda contents: _response(_text("I can't draw that.")))
    request = GenerateRequest(prompt="a fox", output=self.out, model="gemini-3-pro-image")
    printed = io.StringIO()
    with patch.object(gp, "get_client", return_value=client), redirect_stdout(printed), \
        self.assertRaisesRegex(RuntimeError, "No image returned"):
      gp.GeminiImageGen().generate(request)

    self.assertEqual(printed.getvalue(), "[genimg/google] model said: I can't draw that.\n")


class GeminiParallelTextTests(unittest.TestCase):
  def test_each_request_keeps_its_own_text(self) -> None:
    def respond(contents):
      prompt = contents[0]
      return _response(_text(f"thinking about {prompt}", thought=True), _image("red"), _text(f"drew {prompt}"))

    out = Path(tempfile.mkdtemp()) / "x.png"
    request = GenerateRequest(prompt="a fox", output=out, model="gemini-3-pro-image", n=2,
                              prompt_variants=["a fox", "a fox, at night"], include_thoughts=True)
    with patch.object(gp, "get_client", return_value=_FakeClient(respond)), redirect_stdout(io.StringIO()):
      result = gp.GeminiImageGen().generate(request)

    self.assertEqual(result.text, [
      ModelText(text="drew a fox", thoughts="thinking about a fox"),
      ModelText(text="drew a fox, at night", thoughts="thinking about a fox, at night"),
    ])


class _TextGen(IImageGen):
  """Returns (path, usage, text) and fails for every index in `fail`."""

  def __init__(self, fail: set[int]):
    self.fail = fail

  def _generate_single_image(self, req: GenerateRequest, i: int):
    if i in self.fail:
      raise RuntimeError(f"boom-{i}")
    out = self.numbered_path(req.output, i, req.n)
    out.write_bytes(b"png")
    return out, None, ModelText(text=f"take {i + 1}")

  def probe(self, model: str, region: str | None = None) -> ProbeResult:  # pragma: no cover
    return ProbeResult(model=model, status="working")


class PartialFailureTextTests(unittest.TestCase):
  def test_text_follows_the_surviving_images(self) -> None:
    out = Path(tempfile.mkdtemp()) / "o.png"

    result = _TextGen(fail={1}).generate(GenerateRequest(prompt="x", output=out, model="m", n=3))

    self.assertEqual(result.indices, [0, 2])
    self.assertEqual(result.text, [ModelText(text="take 1"), ModelText(text="take 3")])


class GeminiBatchTextTests(unittest.TestCase):
  def setUp(self) -> None:
    self.out = Path(tempfile.mkdtemp()) / "set.png"

  def _batch(self, response, n: int) -> GenerateResult:
    request = GenerateRequest(prompt="a fox", output=self.out, model="gemini-3-pro-image", n=n,
                              mode="batch", include_thoughts=True)
    with patch.object(gp, "get_client", return_value=_FakeClient(lambda contents: response)), \
        redirect_stdout(io.StringIO()):
      return gp.GeminiImageGen().generate(request)

  def test_interleaved_text_goes_to_the_image_it_precedes_and_the_tail_to_the_last(self) -> None:
    response = _response(
      _text("Two takes: one warm, one cool.", thought=True),
      _text("A warm fox."), _image("red"),
      _text("A cool fox."), _image("blue"),
      _text("Both face left."),
    )

    result = self._batch(response, n=2)

    self.assertEqual([_colour(p) for p in result.paths], [(255, 0, 0), (0, 0, 255)])
    self.assertEqual(result.text, [
      ModelText(text="A warm fox.", thoughts="Two takes: one warm, one cool."),
      ModelText(text="A cool fox.\n\nBoth face left."),
    ])

  def test_text_of_images_past_n_stays_with_the_last_saved_image(self) -> None:
    response = _response(
      _text("One."), _image("red"),
      _text("Two."), _image("blue"),
      _text("An extra."), _image("green"),
    )

    result = self._batch(response, n=2)

    self.assertEqual(len(result.paths), 2)
    self.assertEqual(result.text, [ModelText(text="One."), ModelText(text="Two.\n\nAn extra.")])

  def test_split_parts_skips_thought_images_and_returns_the_tail(self) -> None:
    final = _image("red")
    images, tail = gp.split_parts([_text("sketching", thought=True), _image("grey", thought=True),
                                   _text("refining", thought=True), final, _text("done")])

    self.assertEqual(images, [(final, ModelText(thoughts="sketchingrefining"))])
    self.assertEqual(tail, ModelText(text="done"))


class SidecarTextTests(unittest.TestCase):
  def _build(self, root: Path, **kwargs) -> dict:
    paths = [root / "a_1.png", root / "a_2.png"]
    for p in paths:
      Image.new("RGB", (4, 4), "white").save(p)
    spec = SimpleNamespace(model_id="gemini-3-pro-image", provider="google", region="global")
    return metadata.build(gen_id="t", prompt="a fox", alias="gdm:nbp", spec=spec,
                          paths=paths, n=2, cost_usd=0.1, **kwargs)

  def test_each_output_records_its_text_and_thoughts(self) -> None:
    with tempfile.TemporaryDirectory() as d:
      meta = self._build(Path(d), include_thoughts=True, model_text=[
        ModelText(text="A warm fox.", thoughts="Two takes."), None,
      ])

    said = [{k: out[k] for k in ("text", "thoughts") if k in out} for out in meta["outputs"]]
    self.assertEqual(said, [{"text": "A warm fox.", "thoughts": "Two takes."}, {}])
    self.assertIs(meta["include_thoughts"], True)

  def test_generation_without_text_records_none(self) -> None:
    with tempfile.TemporaryDirectory() as d:
      meta = self._build(Path(d))

    self.assertEqual([k for out in meta["outputs"] for k in ("text", "thoughts") if k in out], [])
    self.assertIs(meta["include_thoughts"], False)


def _google_auth() -> AuthInfo:
  return AuthInfo("vertex", "env", "-", "GOOGLE_APPLICATION_CREDENTIALS", True)


class ThoughtsFlagCliTests(unittest.TestCase):
  def test_text_and_thoughts_reach_the_sidecar_history_json_and_grid(self) -> None:
    runner = CliRunner()
    requests: list[GenerateRequest] = []
    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      out_path = root / "fox.png"

      def fake_generate(req, **kwargs) -> GenerateResult:
        requests.append(req)
        paths = [out_path.with_name("fox_1.png"), out_path.with_name("fox_2.png")]
        for p in paths:
          Image.new("RGB", (4, 4), "white").save(p)
        return GenerateResult(paths=paths, model_used=req.model, text=[
          ModelText(text="A warm fox.", thoughts="Two takes: <warm> & cool."), ModelText(text="A cool fox."),
        ])

      with (
        patch.object(cli.config, "load", return_value={}),
        patch.object(cli.auth_resolve, "info", return_value=_google_auth()),
        patch.object(metadata, "META_DIR", root / "metadata"),
        patch.object(metadata, "GRID_DIR", root / "grids"),
        patch.object(metadata, "make_id", return_value="fox-gen"),
        patch.object(cli, "run_generate", side_effect=fake_generate),
      ):
        result = runner.invoke(cli._app, ["a fox", "-m", "gdm:nbp", "-n", "2", "-g", "--thoughts",
                                          "-o", str(out_path)])
        listed = runner.invoke(cli._app, ["history", "--json"])

      self.assertEqual(result.exit_code, 0, result.output)
      self.assertIs(requests[0].include_thoughts, True)
      sidecar = json.loads((root / "metadata" / "fox-gen.json").read_text())
      expected = [{"text": "A warm fox.", "thoughts": "Two takes: <warm> & cool."}, {"text": "A cool fox."}]
      said = [{k: out[k] for k in ("text", "thoughts") if k in out} for out in sidecar["outputs"]]
      self.assertEqual(said, expected)
      self.assertIs(sidecar["include_thoughts"], True)

      self.assertEqual(listed.exit_code, 0, listed.output)
      history_outputs = json.loads(listed.output)[0]["outputs"]
      self.assertEqual([{k: out[k] for k in ("text", "thoughts") if k in out} for out in history_outputs],
                       expected)

      html = (root / "grids" / "fox-gen.html").read_text()
      rows = re.findall(r'<div class="row said"><span class="k">([^<]*)</span><span class="v">([^<]*)</span>', html)
      self.assertEqual(rows, [
        ("thoughts #1", "Two takes: &lt;warm&gt; &amp; cool."),
        ("model text #1", "A warm fox."),
        ("model text #2", "A cool fox."),
      ])

  def test_dry_run_lists_thoughts_in_params(self) -> None:
    with (
      patch.object(cli.config, "load", return_value={}),
      patch.object(cli.auth_resolve, "info", return_value=_google_auth()),
    ):
      result = CliRunner().invoke(cli._app, ["a fox", "-m", "gdm:nb2", "--thoughts", "--dry-run"])

    self.assertEqual(result.exit_code, 0, result.output)
    params = next(line for line in result.output.splitlines() if "params" in line)
    self.assertEqual(params.split(), ["params", "n=1", "r=1K", "(provider", "default)", "thoughts",
                                      "region=global", "(default)"])

  def test_json_dry_run_plan_records_thoughts(self) -> None:
    with (
      patch.object(cli.config, "load", return_value={}),
      patch.object(cli.auth_resolve, "info", return_value=_google_auth()),
    ):
      result = CliRunner().invoke(cli._app, ["a fox", "-m", "gdm:nb2", "--thoughts", "--json", "--dry-run"])

    self.assertEqual(result.exit_code, 0, result.output)
    self.assertIs(json.loads(result.stdout)["thoughts"], True)

  def test_thoughts_on_openai_is_rejected_before_any_call(self) -> None:
    with (
      patch.object(cli.config, "load", return_value={}),
      patch.object(cli, "run_generate") as run_generate,
    ):
      result = CliRunner().invoke(cli._app, ["a fox", "-m", "oai:gi2", "--thoughts", "--dry-run"])

    self.assertEqual(result.exit_code, 1)
    self.assertIn("--thoughts is not supported on provider 'openai'; drop the flag, or use a Gemini model (-m gdm:nb2).",
                  " ".join(result.output.split()))
    run_generate.assert_not_called()


class GridPanelTextTests(unittest.TestCase):
  def test_panel_shows_no_text_rows_when_outputs_carry_none(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      imgs = [root / "a_1.png", root / "a_2.png"]
      for p in imgs:
        Image.new("RGB", (4, 4), "white").save(p)
      meta = {"model_id": "gemini-3-pro-image", "provider": "google",
              "outputs": [{"path": str(p)} for p in imgs]}
      out, _ = grid.render(imgs, root / "g.html", meta=meta)
      html = out.read_text()

    self.assertIn('class="info"', html)
    self.assertNotIn('class="row said"', html)


if __name__ == "__main__":
  unittest.main()
