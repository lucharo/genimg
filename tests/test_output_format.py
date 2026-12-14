"""An output file holds the format its suffix names, whatever format the model answered in (#144)."""
from __future__ import annotations

import base64
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from google.genai import types
from PIL import Image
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


def test_gemini_jpeg_answer_for_png_output_is_saved_as_png(tmp_path):
  # The #144 route: gdm:nb3 answers image/jpeg; google-genai's own Image.save would write it verbatim.
  part = types.Part.from_bytes(data=_encoded("JPEG"), mime_type="image/jpeg")
  client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_: SimpleNamespace(parts=[part])))
  out = tmp_path / "x.png"
  req = GenerateRequest(prompt="x", output=out, model="gemini-nano-banana-3", n=1)

  with patch.object(google, "get_client", return_value=client):
    saved, _, _ = google.GeminiImageGen()._generate_single_image(req, 0)

  assert saved == out
  assert out.read_bytes()[:8] == PNG_MAGIC


def test_openai_png_answer_for_jpg_output_is_saved_as_jpeg(tmp_path):
  client = MagicMock()
  client.images.generate.return_value = SimpleNamespace(
    data=[SimpleNamespace(b64_json=base64.b64encode(_encoded("PNG")).decode())])
  out = tmp_path / "out.jpg"

  with (
    patch.object(openai, "get_client", return_value=client),
    patch.object(cli.config, "load", return_value={}),
    patch.object(metadata, "META_DIR", tmp_path / "meta"),
  ):
    result = CliRunner().invoke(cli._app, ["a circle", "-m", "oai:gi2", "-o", str(out)])

  assert result.exit_code == 0, result.output
  assert _format_and_size(out) == ("JPEG", (12, 8))
