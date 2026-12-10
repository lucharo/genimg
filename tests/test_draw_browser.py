"""Draw Studio layout checked in a real headless Chromium, not by searching the page's CSS.

These tests serve the real page from a real Studio server (auth faked, no provider call) and
drive it with Playwright. They skip when Playwright or its Chromium is not installed; set
GENIMG_REQUIRE_BROWSER=1 (as CI's browser job does) to make a missing browser fail instead.
Run them alone with `uv run pytest -m browser`.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from _studio_server import start_studio
from PIL import Image, ImageDraw

from genimg import draw

try:
  from playwright.sync_api import Error as PlaywrightError
  from playwright.sync_api import sync_playwright
except ImportError:  # the dev group is not installed
  sync_playwright = None

pytestmark = pytest.mark.browser

REQUIRE_BROWSER = os.environ.get("GENIMG_REQUIRE_BROWSER") == "1"

# Whether Generate is inside the viewport and the card and a click at its centre lands on it
# (nothing covers it); then, with the card scrolled to its end, whether the whole prompt box
# shows above Generate and inside the window (an overlapping Generate would hide its end).
GENERATE_REACH_JS = """() => {
  const gen = document.getElementById("generateBtn");
  const cardEl = document.querySelector("#studiogrid>.card");
  const b = gen.getBoundingClientRect(), card = cardEl.getBoundingClientRect();
  const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
  const reach = {
    inViewport: b.top >= 0 && b.left >= 0 && b.bottom <= innerHeight && b.right <= innerWidth,
    inCard: b.top >= card.top && b.left >= card.left && b.bottom <= card.bottom && b.right <= card.right,
    hitsGenerate: Boolean(hit && hit.closest("#generateBtn")),
  };
  cardEl.scrollTop = cardEl.scrollHeight;
  const ta = document.getElementById("promptta").getBoundingClientRect();
  const g2 = gen.getBoundingClientRect();
  reach.promptAboveGenerate = ta.bottom <= g2.top && ta.bottom <= innerHeight;
  return reach;
}"""


def write_source_png(folder: Path) -> Path:
  """A plain 800x600 picture: grey ground, one dark rectangle."""
  path = folder / "source.png"
  img = Image.new("RGB", (800, 600), (210, 210, 210))
  ImageDraw.Draw(img).rectangle((200, 150, 600, 450), fill=(60, 60, 60))
  img.save(path)
  return path


class StudioBrowserCase(unittest.TestCase):
  """One headless Chromium per class; each test gets its own server and browser context."""

  @classmethod
  def setUpClass(cls) -> None:
    if sync_playwright is None:
      if REQUIRE_BROWSER:
        raise RuntimeError("GENIMG_REQUIRE_BROWSER=1 but Playwright is not installed")
      raise unittest.SkipTest("Playwright is not installed (uv sync installs the dev group)")
    cls._playwright = sync_playwright().start()
    try:
      cls.browser = cls._playwright.chromium.launch(headless=True)
    except PlaywrightError as exc:
      cls._playwright.stop()
      if REQUIRE_BROWSER:
        raise
      first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
      raise unittest.SkipTest(f"no headless Chromium (uv run playwright install chromium): {first}")

  @classmethod
  def tearDownClass(cls) -> None:
    cls.browser.close()
    cls._playwright.stop()

  def open_studio(self, width: int, height: int, sources: list[Path] | None = None,
                  scale: float = 1):
    """Serve a Studio and open it at width x height CSS pixels; returns (studio, page)."""
    studio, httpd = start_studio(self, sources)
    context = self.browser.new_context(viewport={"width": width, "height": height},
                                       device_scale_factor=scale)
    self.addCleanup(context.close)
    page = context.new_page()
    page.goto(f"http://127.0.0.1:{httpd.server_port}/")
    page.wait_for_selector("#generateBtn")
    return studio, page


class GenerateReachabilityTests(StudioBrowserCase):
  """Issue #40: an expanded prompt pushed Generate below a 769 px tall window."""

  def test_generate_stays_visible_and_clickable_with_a_source_and_the_prompt_open(self) -> None:
    folder = Path(tempfile.mkdtemp())
    source = write_source_png(folder)
    # #40's first viewport, and the one a pixel smaller where more controls wrap.
    for width, height in ((1024, 769), (1023, 768)):
      with self.subTest(viewport=f"{width}x{height}"):
        studio, page = self.open_studio(width, height, [source])
        studio.start_job = MagicMock(return_value="draw000000000001")
        page.click('[data-act="srcLoad"]')
        page.wait_for_selector("#hint", state="hidden")
        if page.locator("#promptta").count() == 0:
          page.click('[data-act="togglePrompt"]')
        page.wait_for_selector("#promptta")

        reach = page.evaluate(GENERATE_REACH_JS)
        with page.expect_response("**/generate"):
          page.click("#generateBtn")

        self.assertEqual(reach, {"inViewport": True, "inCard": True, "hitsGenerate": True,
                                 "promptAboveGenerate": True})
        studio.start_job.assert_called_once()
        sent = studio.start_job.call_args.kwargs
        self.assertEqual((sent["model"], sent["prompt"]), ("gdm:nb2", draw.DEFAULT_PROMPT))
        self.assertTrue(sent["image_b64"].startswith("data:image/png;base64,"))


if __name__ == "__main__":
  unittest.main()
