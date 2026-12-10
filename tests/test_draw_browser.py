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
from genimg.auth.base import AuthInfo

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


# Bounding box (CSS px, relative to the canvas) and count of canvas pixels of one kind: the
# test source picture (bluish), a red pen stroke or a blue pen stroke. Every other pixel is
# the white ground, its grey dot grid or the green selection outline.
INK_JS = """(kind) => {
  const cv = document.getElementById("cv"), w = cv.width, h = cv.height;
  const d = cv.getContext("2d").getImageData(0, 0, w, h).data, dpr = w / cv.clientWidth;
  const match = {
    source: (r, g, b) => b - r > 12 && b > 140 && !(b > 200 && r < 120),
    red: (r, g, b) => r > 200 && g < 120 && b < 120,
    blue: (r, g, b) => b > 200 && r < 120,
  }[kind];
  let n = 0, x1 = Infinity, y1 = Infinity, x2 = -1, y2 = -1;
  for (let y = 0; y < h; y += 2) for (let x = 0; x < w; x += 2) {
    const i = (y * w + x) * 4;
    if (!match(d[i], d[i + 1], d[i + 2])) continue;
    n++; x1 = Math.min(x1, x); y1 = Math.min(y1, y); x2 = Math.max(x2, x); y2 = Math.max(y2, y);
  }
  return {n, box: n ? [x1 / dpr, y1 / dpr, x2 / dpr, y2 / dpr] : null,
          canvas: [cv.clientWidth, cv.clientHeight]};
}"""


def write_source_png(folder: Path) -> Path:
  """A plain 800x600 picture: pale blue-grey ground, one darker blue rectangle (INK_JS's
  "source" colours)."""
  path = folder / "source.png"
  img = Image.new("RGB", (800, 600), (214, 222, 230))
  ImageDraw.Draw(img).rectangle((200, 150, 600, 450), fill=(70, 110, 150))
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
                  scale: float = 1, auth: dict | None = None,
                  default_model: str = "gdm:nb2", color_scheme: str = "light"):
    """Serve a Studio and open it at width x height CSS pixels; returns (studio, page)."""
    studio, httpd = start_studio(self, sources, default_model=default_model, auth=auth)
    context = self.browser.new_context(viewport={"width": width, "height": height},
                                       device_scale_factor=scale,
                                       color_scheme=color_scheme)
    self.addCleanup(context.close)
    context.set_default_timeout(5000)  # a missing control fails in seconds, not Playwright's 30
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
        page.wait_for_selector("#promptta")  # the prompt starts expanded (#95 row 9)

        reach = page.evaluate(GENERATE_REACH_JS)
        with page.expect_response("**/generate"):
          page.click("#generateBtn")

        self.assertEqual(reach, {"inViewport": True, "inCard": True, "hitsGenerate": True,
                                 "promptAboveGenerate": True})
        studio.start_job.assert_called_once()
        sent = studio.start_job.call_args.kwargs
        self.assertEqual((sent["model"], sent["prompt"]), ("gdm:nb2", draw.DEFAULT_PROMPT))
        self.assertTrue(sent["image_b64"].startswith("data:image/png;base64,"))



def drag(page, points: list[tuple[float, float]]) -> None:
  """Press, move through `points` (page CSS px) and release, as one pointer stroke."""
  page.mouse.move(*points[0])
  page.mouse.down()
  for x, y in points[1:]:
    page.mouse.move(x, y, steps=8)
  page.mouse.up()


class PhoneLayoutTests(StudioBrowserCase):
  """#95 row 5: at 390x844 the columns were 752 px wide and the Generated panel off-screen."""

  def test_phone_width_shows_one_column_with_every_control_reachable(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    _, page = self.open_studio(390, 844, [source])
    page.click('[data-act="srcLoad"]')
    page.wait_for_selector("#hint", state="hidden")
    page.click('[data-act="toggleControls"]')
    page.select_option("#modelSel", "oai:gpt-image-2")  # four quality options, the widest row

    reach = page.evaluate("""() => {
      const sel = {model: "#modelSel", quality: '[data-seg-key="quality"]', aspect: "#aspectSel",
        source: '[data-act="srcLoad"]', tools: '[data-act="tool"]', undo: '[data-act="undo"]',
        addImage: '[data-act="addImage"]', canvas: "#cvwrap", prompt: "#promptta",
        generate: "#generateBtn", generated: '[data-act="toggleTray"]'};
      const out = {noSideScroll: document.documentElement.scrollWidth <= innerWidth};
      for (const [name, s] of Object.entries(sel)) {
        out[name] = [...document.querySelectorAll(s)].every(el => {
          el.scrollIntoView({block: "center", inline: "nearest"});
          const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
          const hit = document.elementFromPoint(x, y);
          return r.left >= 0 && r.right <= innerWidth && Boolean(hit && (hit === el || el.contains(hit)));
        });
      }
      const card = document.querySelector("#studiogrid>.card").getBoundingClientRect();
      const tray = document.getElementById("traycol").getBoundingClientRect();
      out.oneColumn = tray.top >= card.bottom && tray.left < card.right;
      return out;
    }""")

    names = ["noSideScroll", "model", "quality", "aspect", "source", "tools", "undo", "addImage",
             "canvas", "prompt", "generate", "generated", "oneColumn"]
    self.assertEqual(reach, {name: True for name in names})


class PromptTests(StudioBrowserCase):
  """#95 row 9: the prompt that will be sent is visible from the first load."""

  def test_prompt_shows_expanded_on_first_load(self) -> None:
    _, page = self.open_studio(1280, 800)

    shown = page.locator("#promptta")

    self.assertTrue(shown.is_visible())
    self.assertEqual(shown.input_value(), draw.DEFAULT_PROMPT)


class AddImageTests(StudioBrowserCase):
  """#95 row 11: drag-and-drop was the only way to put an image on the canvas."""

  def test_add_image_button_puts_the_chosen_file_on_the_canvas(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    _, page = self.open_studio(1280, 800)

    with page.expect_file_chooser() as chooser:
      page.click('[data-act="addImage"]')
    chooser.value.set_files(str(source))
    page.wait_for_selector("#hint", state="hidden")

    self.assertGreater(page.evaluate(INK_JS, "source")["n"], 0)

  def test_pasting_an_image_puts_it_on_the_canvas(self) -> None:
    png = write_source_png(Path(tempfile.mkdtemp())).read_bytes()
    _, page = self.open_studio(1280, 800)

    prevented = page.evaluate("""(bytes) => {
      const dt = new DataTransfer();
      dt.items.add(new File([new Uint8Array(bytes)], "pasted.png", {type: "image/png"}));
      return !document.body.dispatchEvent(new ClipboardEvent("paste", {clipboardData: dt, bubbles: true, cancelable: true}));
    }""", list(png))
    page.wait_for_selector("#hint", state="hidden")

    self.assertTrue(prevented)
    self.assertGreater(page.evaluate(INK_JS, "source")["n"], 0)

  def test_pasting_text_is_left_to_the_browser(self) -> None:
    _, page = self.open_studio(1280, 800)

    prevented = page.evaluate("""() => {
      const dt = new DataTransfer();
      dt.setData("text/plain", "a fox");
      return !document.body.dispatchEvent(new ClipboardEvent("paste", {clipboardData: dt, bubbles: true, cancelable: true}));
    }""")

    self.assertEqual((prevented, page.locator("#hint").is_visible()), (False, True))


class UndoTests(StudioBrowserCase):
  """#95 row 7: Undo after a trace-erase popped the eraser stroke and lost the deleted one."""

  def test_undo_brings_back_a_stroke_the_trace_eraser_deleted(self) -> None:
    _, page = self.open_studio(1280, 800)
    box = page.locator("#cv").bounding_box()
    left, top = box["x"] + 60, box["y"] + 60
    drag(page, [(left, top + 40), (left + 200, top + 40)])           # red, the pen's default
    page.click('[data-act="swatch"][data-color="#2979FF"]')
    drag(page, [(left, top + 140), (left + 200, top + 140)])         # blue
    page.keyboard.press("e")
    drag(page, [(left + 100, top + 10), (left + 100, top + 70)])     # erase across red
    page.keyboard.press("d")
    drag(page, [(left + 50, top + 140), (left + 52, top + 140)])     # trace-erase blue
    red_erased = page.evaluate(INK_JS, "red")["n"]
    blue_deleted = page.evaluate(INK_JS, "blue")["n"]

    page.click('[data-act="undo"]')
    after_first = (page.evaluate(INK_JS, "red")["n"], page.evaluate(INK_JS, "blue")["n"] > 0)
    page.keyboard.press("Control+z")
    red_restored = page.evaluate(INK_JS, "red")["n"]

    self.assertEqual(blue_deleted, 0)
    self.assertEqual(after_first, (red_erased, True))  # blue is back; red still erased
    self.assertGreater(red_restored, red_erased)       # the next undo removes the erasing


class CanvasPositionTests(StudioBrowserCase):
  """#95 row 16: "remove selected image" wrapped onto its own row and moved the canvas."""

  def test_canvas_stays_put_when_the_image_selection_toggles(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    for width, height in ((1440, 900), (1024, 769)):
      with self.subTest(viewport=f"{width}x{height}"):
        _, page = self.open_studio(width, height, [source])
        page.click('[data-act="srcLoad"]')
        page.wait_for_selector("#hint", state="hidden")
        state = """() => { const remove = document.querySelector('[data-act="removeSel"]');
          return [document.getElementById("cvwrap").getBoundingClientRect().top,
                  remove ? remove.disabled : null]; }"""
        selected = page.evaluate(state)

        page.keyboard.press("p")  # a drawing tool drops the selection
        drawing = page.evaluate(state)

        # Same canvas top; Remove image is there in both states, enabled only with a selection.
        self.assertEqual((selected, drawing), ([selected[0], False], [selected[0], True]))


class RotateTests(StudioBrowserCase):
  """#95 row 17: an upright iPad gave the empty Generated panel half the width, and rotating
  left the picture off-centre."""

  def _load_upright_ipad(self):
    source = write_source_png(Path(tempfile.mkdtemp()))
    _, page = self.open_studio(1024, 1366, [source])
    page.click('[data-act="srcLoad"]')
    page.wait_for_selector("#hint", state="hidden")
    return page

  def test_upright_ipad_folds_the_empty_tray_and_refits_on_rotate(self) -> None:
    page = self._load_upright_ipad()
    upright = (page.locator("#traycol").bounding_box()["width"], page.evaluate(INK_JS, "source"))

    page.set_viewport_size({"width": 1366, "height": 1024})
    page.wait_for_timeout(300)
    turned = (page.locator("#traycol").bounding_box()["width"], page.evaluate(INK_JS, "source"))

    self.assertEqual(upright[0], 36)  # only the rail
    self.assertGreater(upright[1]["canvas"][0], 700)
    self.assertGreater(turned[0], 200)  # landscape has room for the panel again
    (x1, y1, x2, y2), (cw, ch) = turned[1]["box"], turned[1]["canvas"]
    self.assertAlmostEqual((x1 + x2) / 2, cw / 2, delta=3)  # centred
    self.assertAlmostEqual((y1 + y2) / 2, ch / 2, delta=3)
    # Fitted: the picture spans the canvas less the 48 px fit margin on its tighter side.
    self.assertAlmostEqual(min(cw - (x2 - x1), ch - (y2 - y1)), 96, delta=4)

  def test_a_failed_first_request_opens_the_folded_panel_with_retry(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    studio, page = self.open_studio(1024, 1366, [source])
    studio.start_job = MagicMock(side_effect=OSError("spawn failed"))
    page.click('[data-act="srcLoad"]')
    page.wait_for_selector("#hint", state="hidden")

    with page.expect_response("**/generate"):
      page.click("#generateBtn")
    page.wait_for_selector('[data-act="retry"]')

    self.assertGreater(page.locator("#traycol").bounding_box()["width"], 200)
    self.assertIn("OSError: spawn failed", page.inner_text("#traycol"))

  def test_rotating_keeps_a_zoom_the_user_chose(self) -> None:
    page = self._load_upright_ipad()
    page.click('[data-act="zoomIn"]')
    zoom = page.inner_text("#zoompct")

    page.set_viewport_size({"width": 1366, "height": 1024})
    page.wait_for_timeout(300)

    self.assertEqual(page.inner_text("#zoompct"), zoom)


class ModelNoteTests(StudioBrowserCase):
  """#95 row 19: a model's caveat (Codex picks the size; aspect ratio is only asked for) was
  never shown."""

  AUTH = {
    "google": AuthInfo("vertex", "env", "-", "GOOGLE_APPLICATION_CREDENTIALS", True),
    "openai": AuthInfo("unset", "-", "-", "-", False, "Run genimg setup"),
    "codex": AuthInfo("subscription", "login", "-", "-", True),
  }

  def test_note_under_the_model_shows_caveats_and_hides_probe_status(self) -> None:
    _, page = self.open_studio(1280, 800, auth=self.AUTH)
    notes = {}
    for alias in ("codex:image", "oai:gpt-image-2", "gdm:nb2"):
      # The OpenAI entry is disabled, so set it the way a default model would arrive.
      page.evaluate("""(alias) => { const s = document.getElementById("modelSel");
        s.value = alias; s.dispatchEvent(new Event("change")); }""", alias)
      note = page.locator("#modelNote")
      notes[alias] = note.inner_text() if note.is_visible() else None

    self.assertEqual(notes, {
      "codex:image": "The provider selects the image model and size; aspect ratio is a prompt request",
      "oai:gpt-image-2": "Run genimg setup",
      "gdm:nb2": None,  # "not probed yet" is bookkeeping, not a caveat
    })


class ThemeToggleTests(StudioBrowserCase):
  """Light/Dark theme toggle respects OS default and persists user overrides across reloads."""

  def test_theme_toggle_switches_and_persists_across_reload(self) -> None:
    _, page = self.open_studio(1280, 800, color_scheme="light")
    theme = lambda: page.evaluate("document.documentElement.getAttribute('data-theme')")
    btn = page.locator('[data-act="toggleTheme"]')

    self.assertEqual(theme(), "light")
    self.assertEqual(btn.get_attribute("aria-label"), "Switch to dark theme")

    btn.click()
    self.assertEqual(theme(), "dark")
    self.assertEqual(btn.get_attribute("aria-label"), "Switch to light theme")

    page.reload()
    page.wait_for_selector("#generateBtn")
    self.assertEqual(theme(), "dark")

    btn.click()
    self.assertEqual(theme(), "light")

  def test_defaults_to_dark_when_os_prefers_dark(self) -> None:
    _, page = self.open_studio(1280, 800, color_scheme="dark")
    self.assertEqual(page.evaluate("document.documentElement.getAttribute('data-theme')"), "dark")


class VisionPopoverTests(StudioBrowserCase):
  """Delayed visual Before -> After hover & focus cards on Vision buttons and Mask brush."""

  def test_hover_and_keyboard_focus_show_clamped_preview_and_dismiss_cleanly(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    _, page = self.open_studio(1440, 900, [source], default_model="gdm:nb3")
    page.click('[data-act="srcLoad"]')
    page.wait_for_selector("#hint", state="hidden")

    # 1. Hover Cutout -> popover appears after the delay, carries SVG art, links aria-describedby,
    #    and stays clamped within the viewport.
    cutout = page.locator('[data-vtip="cutout"]')
    cutout.hover()
    pop = page.locator("#visionPop")
    pop.wait_for(state="visible")
    box = pop.bounding_box()
    self.assertEqual(cutout.get_attribute("aria-describedby"), "visionPop")
    self.assertIn("Transparent cutout", pop.inner_text())
    self.assertGreater(pop.locator("svg").count(), 0)
    self.assertGreaterEqual(box["x"], 0)
    self.assertGreaterEqual(box["y"], 0)
    self.assertLessEqual(box["x"] + box["width"], 1440)
    self.assertLessEqual(box["y"] + box["height"], 900)

    # 2. Moving pointer away hides the popover and clears aria-describedby.
    page.locator("#cv").hover()
    pop.wait_for(state="detached")
    self.assertIsNone(cutout.get_attribute("aria-describedby"))

    # 3. Mask brush button also exposes its visual Before -> After preview card.
    page.locator('[data-vtip="mask"]').hover()
    pop.wait_for(state="visible")
    self.assertIn("Binary mask brush (M)", pop.inner_text())

    # 4. Escape dismisses the popover immediately.
    page.keyboard.press("Escape")
    pop.wait_for(state="detached")

    # 5. Keyboard Tab focus onto a Vision button shows its card; mouse click keeps it dismissed.
    layers = page.locator('[data-vtip="layers"]')
    layers.focus()
    # Dispatch keyboard navigation so :focus-visible activates on the Split layers button.
    page.keyboard.press("Tab")
    pop.wait_for(state="visible")
    self.assertIn("Editable layered SVG", pop.inner_text())
    page.locator('[data-vtip="mask"]').click()
    pop.wait_for(state="detached")

  def test_export_png_stays_available_on_non_vision_model_with_single_image(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    _, page = self.open_studio(1280, 800, [source], default_model="gdm:nb2")
    export_btn = page.locator('#toolbar [data-act="exportCanvas"]')
    export_btn.wait_for(state="visible")
    self.assertTrue(export_btn.is_disabled())

    page.click('[data-act="srcLoad"]')
    page.wait_for_selector("#hint", state="hidden")
    self.assertTrue(export_btn.is_enabled())

  def test_short_desktop_window_with_example_drawer_and_tall_prompt_keeps_layout_clean(self) -> None:
    source = write_source_png(Path(tempfile.mkdtemp()))
    _, page = self.open_studio(1280, 600, [source], default_model="gdm:nb3")
    page.click('[data-act="srcLoad"]')
    page.wait_for_selector("#hint", state="hidden")
    page.click('[data-act="toggleExample"]')
    page.wait_for_selector(".exdrawer", state="visible")
    # Enlarge the prompt textarea so the composer exceeds the short card height and scrolls.
    page.evaluate("""() => {
      const ta = document.getElementById("promptta");
      ta.style.height = "360px";
    }""")

    # At scrollTop=0: Generate stays sticky and clickable inside the card, and rows never overlap.
    layout = page.evaluate("""() => {
      const cv = document.getElementById("cvwrap").getBoundingClientRect();
      const vb = document.getElementById("visionbar").getBoundingClientRect();
      const comp = document.querySelector(".composer").getBoundingClientRect();
      return {
        cvAboveVision: cv.bottom <= vb.top + 1,
        visionAboveComposer: vb.bottom <= comp.top + 1,
      };
    }""")
    reach = page.evaluate(GENERATE_REACH_JS)

    self.assertEqual(layout, {"cvAboveVision": True, "visionAboveComposer": True})
    self.assertEqual(reach, {"inViewport": True, "inCard": True, "hitsGenerate": True,
                             "promptAboveGenerate": True})

  def test_narrow_tablet_header_wraps_without_overflow_or_theme_button_overlap(self) -> None:
    _, page = self.open_studio(720, 800, default_model="gdm:nb2")
    metrics = page.evaluate("""() => {
      const cp = document.getElementById("generationControls").getBoundingClientRect();
      const th = document.querySelector(".headutil").getBoundingClientRect();
      const overlap = !(cp.right <= th.left + 1 || th.right <= cp.left + 1 ||
                        cp.bottom <= th.top + 1 || th.bottom <= cp.top + 1);
      return {
        overflow: document.documentElement.scrollWidth - window.innerWidth,
        overlap,
        themeInViewport: th.right <= window.innerWidth + 1,
        controlsInViewport: cp.right <= window.innerWidth + 1,
      };
    }""")
    self.assertEqual(metrics, {"overflow": 0, "overlap": False,
                               "themeInViewport": True, "controlsInViewport": True})


if __name__ == "__main__":
  unittest.main()
