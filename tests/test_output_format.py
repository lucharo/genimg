"""An output file holds the format its suffix names, whatever format the model answered in (#144)."""
from __future__ import annotations

import base64
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from google.genai import types
from PIL import Image, ImageCms
from typer.testing import CliRunner

from genimg import cli, metadata
from genimg.interfaces import GenerateRequest, write_image
from genimg.providers import google, openai

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>'


def _encoded(fmt: str, mode: str = "RGB", color=(200, 40, 40)) -> bytes:
  buf = io.BytesIO()
  Image.new(mode, (12, 8), color).save(buf, format=fmt)
  return buf.getvalue()


def _format_and_size(path: Path) -> tuple[str | None, tuple[int, int]]:
  with Image.open(path) as img:
    return img.format, img.size


def test_jpeg_bytes_saved_to_png_path_become_a_real_png(tmp_path):
  out = write_image(_encoded("JPEG"), tmp_path / "out.png")

  assert out.read_bytes()[:8] == PNG_MAGIC
  assert _format_and_size(out) == ("PNG", (12, 8))


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".JPG"])
def test_transparent_png_saved_to_jpeg_path_is_flattened_onto_white(tmp_path, suffix):
  out = write_image(_encoded("PNG", "RGBA", (0, 0, 0, 0)), tmp_path / f"out{suffix}")

  assert _format_and_size(out) == ("JPEG", (12, 8))
  with Image.open(out) as img:
    assert img.mode == "RGB"
    assert img.getpixel((0, 0)) == (255, 255, 255)


def test_cmyk_jpeg_saved_to_png_path_becomes_an_rgb_png_without_its_cmyk_profile(tmp_path):
  buf = io.BytesIO()
  Image.new("CMYK", (12, 8), (0, 255, 255, 0)).save(buf, format="JPEG", icc_profile=b"a CMYK profile")

  out = write_image(buf.getvalue(), tmp_path / "out.png")

  with Image.open(out) as img:
    assert (img.format, img.mode, img.info.get("icc_profile")) == ("PNG", "RGB", None)


def test_colour_keyed_png_saved_to_jpeg_path_is_flattened_onto_white(tmp_path):
  # An RGB PNG with a tRNS chunk: transparent without an alpha channel.
  buf = io.BytesIO()
  Image.new("RGB", (12, 8), (0, 0, 0)).save(buf, format="PNG", transparency=(0, 0, 0))

  out = write_image(buf.getvalue(), tmp_path / "out.jpg")

  with Image.open(out) as img:
    assert img.getpixel((0, 0)) == (255, 255, 255)


def test_colour_keyed_png_saved_to_webp_path_keeps_its_transparency(tmp_path):
  buf = io.BytesIO()
  Image.new("RGB", (12, 8), (0, 0, 0)).save(buf, format="PNG", transparency=(0, 0, 0))

  out = write_image(buf.getvalue(), tmp_path / "out.webp")

  with Image.open(out) as img:
    assert (img.format, img.convert("RGBA").getpixel((0, 0))[3]) == ("WEBP", 0)


def test_exif_rotated_jpeg_saved_to_webp_path_is_turned_upright(tmp_path):
  exif = Image.Exif()
  exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise to display
  buf = io.BytesIO()
  Image.new("RGB", (12, 8), (200, 40, 40)).save(buf, format="JPEG", exif=exif)

  out = write_image(buf.getvalue(), tmp_path / "out.webp")

  assert _format_and_size(out) == ("WEBP", (8, 12))


@pytest.mark.parametrize("name", ["out.jpg", "out.webp"])
def test_converted_image_keeps_its_colour_profile(tmp_path, name):
  profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
  buf = io.BytesIO()
  Image.new("RGBA", (12, 8), (200, 40, 40, 255)).save(buf, format="PNG", icc_profile=profile)

  out = write_image(buf.getvalue(), tmp_path / name)

  with Image.open(out) as img:
    assert img.info.get("icc_profile") == profile


@pytest.mark.parametrize("raw,name", [
  (_encoded("PNG", "RGBA", (10, 20, 30, 128)), "out.png"),
  (_encoded("JPEG"), "out.jpg"),
  (_encoded("JPEG"), "out.jpeg"),
  (_encoded("WEBP"), "out.webp"),
  (SVG, "out.svg"),
  (SVG, "out.png"),  # nothing Pillow can read, so nothing to convert
])
def test_bytes_already_matching_or_unreadable_are_written_untouched(tmp_path, raw, name):
  out = write_image(raw, tmp_path / "nested" / name)

  assert out.read_bytes() == raw


@pytest.mark.parametrize("name,expected", [("out.png", "out.jpg"), ("out.jpeg", "out.jpeg")])
def test_kept_format_writes_mismatched_bytes_untouched_under_their_own_suffix(tmp_path, name, expected):
  raw = _encoded("JPEG")

  req = GenerateRequest(prompt="x", output=tmp_path / name, model="m", keep_model_format=True)

  out = write_image(raw, tmp_path / name, req)

  assert (out.name, out.read_bytes()) == (expected, raw)
  assert [p.name for p in tmp_path.iterdir()] == [expected]


def test_kept_format_never_overwrites_an_input_with_the_new_suffix(tmp_path):
  photo = tmp_path / "photo.jpg"
  photo.write_bytes(b"the input")
  req = GenerateRequest(prompt="x", output=tmp_path / "photo.png", model="m", input=photo, keep_model_format=True)

  out = write_image(_encoded("JPEG"), tmp_path / "photo.png", req)

  assert (out.name, photo.read_bytes()) == ("photo_out1.jpg", b"the input")


def _gemini_client(raw: bytes, mime: str) -> SimpleNamespace:
  part = types.Part.from_bytes(data=raw, mime_type=mime)
  return SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_: SimpleNamespace(parts=[part])))


@pytest.mark.parametrize("output,keep,expected", [
  ("desk.webp", False, [("desk_layer0.webp", "WEBP"), ("desk_layer1.webp", "WEBP")]),  # -o suffix wins
  ("desk.png", True, [("desk_layer0.jpg", "JPEG"), ("desk_layer1.jpg", "JPEG")]),     # no -o: as sent
])
def test_gemini_layers_follow_the_same_format_rule_as_one_image(tmp_path, output, keep, expected):
  parts = [types.Part.from_bytes(data=_encoded("JPEG"), mime_type="image/jpeg") for _ in range(2)]
  client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_: SimpleNamespace(parts=parts)))
  req = GenerateRequest(prompt="x", output=tmp_path / output, model="gemini-nano-banana-3", n=1,
                        keep_model_format=keep)

  with patch.object(google, "get_client", return_value=client):
    saved, _, _ = google.GeminiImageGen()._generate_single_image(req, 0)

  assert [(p.name, _format_and_size(p)[0]) for p in saved] == expected


def test_gemini_jpeg_answer_for_png_output_is_saved_as_png(tmp_path):
  # The #144 route: gdm:nb3 answers image/jpeg; google-genai's own Image.save would write it verbatim.
  client = _gemini_client(_encoded("JPEG"), "image/jpeg")
  out = tmp_path / "x.png"
  req = GenerateRequest(prompt="x", output=out, model="gemini-nano-banana-3", n=1)

  with patch.object(google, "get_client", return_value=client):
    saved, _, _ = google.GeminiImageGen()._generate_single_image(req, 0)

  assert saved == out
  assert out.read_bytes()[:8] == PNG_MAGIC


@pytest.mark.parametrize("sent,output,expected", [
  ("PNG", "out.jpg", "out.jpg"),  # an explicit suffix wins: converted
  ("JPEG", None, ".jpg"),         # no -o: kept as sent
])
def test_openai_answer_lands_in_the_expected_format(tmp_path, sent, output, expected):
  client = MagicMock()
  client.images.generate.return_value = SimpleNamespace(
    data=[SimpleNamespace(b64_json=base64.b64encode(_encoded(sent)).decode())])
  args = ["a circle", "-m", "oai:gi2"] + (["-o", str(tmp_path / output)] if output else [])

  with (
    patch.object(openai, "get_client", return_value=client),
    patch.object(cli.config, "load", return_value={}),
    patch.object(metadata, "META_DIR", tmp_path / "meta"),
    patch.object(metadata, "GEN_DIR", tmp_path / "gen"),
  ):
    result = CliRunner().invoke(cli._app, args)

  assert result.exit_code == 0, result.output
  out = tmp_path / output if output else next((tmp_path / "gen").iterdir())
  assert (out.name if output else out.suffix, _format_and_size(out)[0]) == (expected, "JPEG")


@pytest.mark.parametrize("command", [
  ["an apple"],
  ["an apple", "-n", "2", "--mode", "batch"],  # one call asked for two; the fake sends one
  ["upscale", "INPUT"],
], ids=["generate", "batch", "upscale"])
def test_default_output_keeps_the_jpeg_gdm_nb3_sent(tmp_path, command):
  # No -o: the .png suffix is only genimg's default, so the JPEG and its Content Credentials stay as sent.
  raw = _encoded("JPEG")
  source = tmp_path / "in.png"
  Image.new("RGB", (12, 8)).save(source)
  args = [str(source) if a == "INPUT" else a for a in command] + ["-m", "gdm:nb3"]

  with (
    patch.object(google, "get_client", return_value=_gemini_client(raw, "image/jpeg")),
    patch.object(cli.config, "load", return_value={}),
    patch.object(metadata, "META_DIR", tmp_path / "meta"),
    patch.object(metadata, "GEN_DIR", tmp_path / "gen"),
  ):
    result = CliRunner().invoke(cli._app, args)

  assert result.exit_code == 0, result.output
  written = list((tmp_path / "gen").iterdir())
  assert [p.suffix for p in written] == [".jpg"]
  assert written[0].read_bytes() == raw
