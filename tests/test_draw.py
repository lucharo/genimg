from __future__ import annotations

import base64
import contextlib
import errno
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from _studio_server import start_studio
from typer.testing import CliRunner

from genimg import cli, draw, metadata
from genimg.auth.base import AuthInfo

_IMG_DATAURL = "data:image/png;base64," + base64.b64encode(b"not-a-real-png").decode()


class DiscoverImagesTests(unittest.TestCase):
  def setUp(self) -> None:
    self.tmp = Path(tempfile.mkdtemp())
    (self.tmp / "a.png").write_bytes(b"x")
    (self.tmp / "b.JPG").write_bytes(b"x")   # case-insensitive ext
    (self.tmp / "notes.txt").write_bytes(b"x")

  def test_directory_globs_images_only_sorted(self) -> None:
    got = [p.name for p in draw.discover_images([self.tmp])]
    self.assertEqual(got, ["a.png", "b.JPG"])

  def test_file_arg_and_dedup_against_dir(self) -> None:
    # Passing the dir AND a file already inside it must not duplicate that file.
    got = [p.name for p in draw.discover_images([self.tmp, self.tmp / "a.png"])]
    self.assertEqual(got, ["a.png", "b.JPG"])

  def test_non_image_and_missing_paths_yield_empty(self) -> None:
    self.assertEqual(draw.discover_images([self.tmp / "notes.txt", self.tmp / "gone.png"]), [])


class PickSizeTests(unittest.TestCase):
  def test_openai_wide_forces_2k(self) -> None:
    self.assertEqual(draw.pick_size("openai", 1920, 1080, None), ("16:9", "2K"))

  def test_openai_square_stays_1k(self) -> None:
    self.assertEqual(draw.pick_size("openai", 1024, 1024, None), ("1:1", "1K"))

  def test_gemini_passes_image_size_through(self) -> None:
    self.assertEqual(draw.pick_size("google", 1000, 1400, "2K"), ("3:4", "2K"))

  def test_gemini_auto_aspect_uses_selected_models_full_ratio_set(self) -> None:
    self.assertEqual(
      draw.pick_size("google", 1000, 1500, "1K", aspect_options=["1:1", "2:3", "3:2"]),
      ("2:3", "1K"),
    )

  def test_manual_aspect_overrides_canvas_ratio(self) -> None:
    self.assertEqual(draw.pick_size("google", 1024, 1024, "4K", "16:9"), ("16:9", "4K"))

  def test_manual_gemini_extreme_aspects_are_preserved(self) -> None:
    for aspect in ("1:4", "1:8", "4:1", "8:1", "21:9"):
      self.assertEqual(draw.pick_size("google", 1024, 1024, "1K", aspect), (aspect, "1K"))

  def test_gpt_image_1_snaps_to_its_only_size(self) -> None:
    self.assertEqual(draw.pick_size("openai", 1920, 1080, "2K", model_id="gpt-image-1"), ("1:1", "1K"))

  def test_openai_snaps_resolution_to_valid_aspect_pair(self) -> None:
    self.assertEqual(draw.pick_size("openai", 1920, 1080, "1K"), ("16:9", "2K"))
    self.assertEqual(draw.pick_size("openai", 1200, 900, "4K"), ("4:3", "2K"))


class StartJobArgvTests(unittest.TestCase):
  def setUp(self) -> None:
    self.tmp = Path(tempfile.mkdtemp())
    self._patches = [
      patch.object(metadata, "GENIMG_HOME", self.tmp),
      patch.object(metadata, "GEN_DIR", self.tmp / "generations"),
      patch.object(draw, "_genimg_cmd", return_value=["genimg"]),
    ]
    for p in self._patches:
      p.start()
      self.addCleanup(p.stop)
    self.studio = draw.Studio([], default_model="gdm:nb2")

  def _argv(self, **kw) -> list[str]:
    with patch.object(draw.subprocess, "Popen", return_value=MagicMock()) as popen:
      self.studio.start_job(image_b64=_IMG_DATAURL, **kw)
    return popen.call_args.args[0]

  def test_gemini_uses_resolution_not_quality(self) -> None:
    argv = self._argv(
      prompt="p", model="gdm:nb2", quality="medium", resolution="2K",
      aspect="1:8", thinking="high", w=1000, h=1000,
    )
    self.assertIn("-r", argv)
    self.assertEqual(argv[argv.index("-r") + 1], "2K")
    self.assertNotIn("-q", argv)
    self.assertEqual(argv[argv.index("-a") + 1], "1:8")
    self.assertEqual(argv[argv.index("--thinking") + 1], "high")
    self.assertEqual(argv[argv.index("-m") + 1], "gdm:nb2")
    self.assertIn("-i", argv)
    self.assertIn("-a", argv)

  def test_gemini_auto_aspect_uses_model_specific_ratios(self) -> None:
    argv = self._argv(
      prompt="p", model="gdm:nb2", quality=None, resolution="1K",
      w=1000, h=1500,
    )
    self.assertEqual(argv[argv.index("-a") + 1], "2:3")

  def test_openai_uses_quality(self) -> None:
    argv = self._argv(prompt="p", model="oai:gpt-image-2", quality="high", resolution="1K", w=1024, h=1024)
    self.assertIn("-q", argv)
    self.assertEqual(argv[argv.index("-q") + 1], "high")

  def test_openai_honors_manual_aspect_and_compatible_resolution(self) -> None:
    argv = self._argv(
      prompt="p", model="oai:gpt-image-2", quality="high", resolution="4K",
      aspect="16:9", w=1024, h=1024,
    )
    self.assertEqual(argv[argv.index("-a") + 1], "16:9")
    self.assertEqual(argv[argv.index("-r") + 1], "4K")

  def test_prompt_only_generation_omits_edit_input(self) -> None:
    with patch.object(draw.subprocess, "Popen", return_value=MagicMock()) as popen:
      self.studio.start_job(
        image_b64=None,
        prompt="a clean diagram of a feedback loop",
        model="gdm:nb2",
        quality="medium",
        resolution="1K",
        aspect="16:9",
        w=1024,
        h=1024,
      )
    argv = popen.call_args.args[0]
    self.assertNotIn("-i", argv)
    self.assertEqual(argv[-1], "a clean diagram of a feedback loop")
    self.assertEqual(argv[argv.index("-a") + 1], "16:9")
    self.assertEqual(list(self.studio.workdir.glob("*_in.png")), [])

  def test_leading_dash_prompt_passed_after_double_dash(self) -> None:
    # The default prompt starts with "-"; it must be routed through `_run … -- <prompt>` so
    # click parses it as a positional, not an unknown option.
    argv = self._argv(prompt="- edit marks", model="gdm:nb2", quality="medium", resolution="1K", w=1000, h=1000)
    self.assertEqual(argv[1], "_run")
    self.assertEqual(argv[-1], "- edit marks")
    self.assertEqual(argv.index("--"), len(argv) - 2)  # prompt is the sole token after --


class StudioCliParityTests(unittest.TestCase):
  """Every argv the Studio can spawn must pass the CLI's own validation (`--dry-run`)."""

  # Canvas shapes that make "Auto" land on wide, square and tall aspects.
  CANVASES = ((1920, 1080), (1000, 1000), (1080, 1920))

  def setUp(self) -> None:
    self.tmp = Path(tempfile.mkdtemp())
    self._patches = [
      patch.object(metadata, "GENIMG_HOME", self.tmp),
      patch.object(metadata, "GEN_DIR", self.tmp / "generations"),
      patch.object(draw, "_genimg_cmd", return_value=["genimg"]),
      patch.object(cli.config, "load", return_value={}),  # an empty GENIMG_CONFIG_HOME
      patch.object(cli.auth_resolve, "info", return_value=AuthInfo("direct", "env", "-", "KEY", True)),
    ]
    for p in self._patches:
      p.start()
      self.addCleanup(p.stop)
    self.studio = draw.Studio([], default_model="gdm:nb2")

  def _argv(self, model: str, *, image: bool = True, w: int = 1000, h: int = 1000, **kw) -> list[str]:
    kw = {"quality": None, "resolution": None, "aspect": None, "thinking": None, **kw}
    with patch.object(draw.subprocess, "Popen", return_value=MagicMock()) as popen:
      self.studio.start_job(image_b64=_IMG_DATAURL if image else None, prompt="p", model=model,
                            w=w, h=h, **kw)
    return popen.call_args.args[0]

  def _cli_error(self, argv: list[str]) -> str | None:
    """None when `genimg <argv> --dry-run` is accepted, else the CLI's error output."""
    args = argv[1:]  # drop the interpreter prefix
    args = args[:args.index("--")] + ["--dry-run"] + args[args.index("--"):]
    result = CliRunner().invoke(cli._app, args)
    if result.exit_code == 0 and "dry-run: no API call made" in result.output:
      return None
    return result.output.strip() or repr(result.exception)

  def _studio_requests(self, m: dict) -> list[dict]:
    """One request per option the Studio offers for `m`, varying one control at a time."""
    reqs = [{"quality": q} for q in m["qualityOptions"]]
    reqs += [{"thinking": t} for t in m["thinkingOptions"]]
    for aspect in m["aspectOptions"]:
      for res in m["resolutionOptionsByAspect"].get(aspect, m["resolutionOptions"]) or [None]:
        reqs.append({"aspect": aspect, "resolution": res})
    for w, h in self.CANVASES:  # "Auto" aspect with each offered size
      reqs += [{"w": w, "h": h, "resolution": res} for res in m["resolutionOptions"] or [None]]
    reqs.append({"image": False})  # prompt-only first image
    return reqs

  def test_every_studio_option_passes_cli_validation(self) -> None:
    rejected = []
    for m in draw.STUDIO_MODELS:
      for req in self._studio_requests(m):
        argv = self._argv(m["alias"], **req)
        error = self._cli_error(argv)
        if error is not None:
          rejected.append((m["alias"], req, error))
    self.assertEqual(rejected, [])

  def test_quality_left_over_from_another_model_is_not_sent(self) -> None:
    # Retry re-targets an older job's model without re-rendering the controls, so the page can
    # post GPT Image 2.5's xhigh for gpt-image-2, which the CLI rejects.
    argv = self._argv("oai:gpt-image-2", quality="xhigh")
    self.assertNotIn("-q", argv)
    self.assertIsNone(self._cli_error(argv))

  def test_thinking_level_the_model_lacks_is_not_sent(self) -> None:
    argv = self._argv("gdm:nb2", thinking="max")
    self.assertNotIn("--thinking", argv)
    self.assertIsNone(self._cli_error(argv))

  def test_codex_auto_aspect_sends_no_aspect_request(self) -> None:
    # The CLI's codex default is no aspect request; Auto must reach it rather than asking for
    # the canvas's nearest ratio in the prompt.
    for image in (True, False):
      argv = self._argv("codex:image", image=image, w=1920, h=1080)
      self.assertNotIn("-a", argv)
      self.assertIsNone(self._cli_error(argv))

  def test_codex_chosen_aspect_is_sent_as_a_request(self) -> None:
    argv = self._argv("codex:image", aspect="16:9")
    self.assertEqual(argv[argv.index("-a") + 1], "16:9")
    self.assertIsNone(self._cli_error(argv))


class StatusTests(unittest.TestCase):
  def setUp(self) -> None:
    self.tmp = Path(tempfile.mkdtemp())
    for p in (patch.object(metadata, "GENIMG_HOME", self.tmp),
              patch.object(metadata, "GEN_DIR", self.tmp / "generations")):
      p.start()
      self.addCleanup(p.stop)
    self.studio = draw.Studio([], default_model="gdm:nb2")

  def _job(self, rc, *, out_exists: bool, log_text: str = "") -> str:
    proc = MagicMock()
    proc.poll.return_value = rc
    out = self.studio.gen_dir / "draw_x.png"
    if out_exists:
      out.write_bytes(b"png")
    log = self.studio.workdir / "x.log"
    log.write_text(log_text)
    with patch.object(draw.time, "time", return_value=1000.0):
      self.studio.jobs["x"] = draw._Job("x", "gdm:nb2", proc, out, log)
    return "x"

  def test_unknown_job(self) -> None:
    self.assertEqual(self.studio.status("nope"), {"status": "unknown"})

  def test_running_reports_elapsed(self) -> None:
    self._job(None, out_exists=False)
    with patch.object(draw.time, "time", return_value=1000.0):
      self.assertEqual(self.studio.status("x"), {"status": "running", "elapsed": 0.0})

  def test_done_returns_result_url(self) -> None:
    self._job(0, out_exists=True)
    with patch.object(draw.time, "time", return_value=1000.0):
      self.assertEqual(
        self.studio.status("x"),
        {"status": "done", "elapsed": 0.0, "resultUrl": "/gen/draw_x.png?t=1000", "fileName": "draw_x.png"},
      )

  def test_nonzero_exit_is_error_with_log_tail(self) -> None:
    self._job(2, out_exists=False, log_text="boom: safety filter")
    self.assertEqual(self.studio.status("x"), {"status": "error", "error": "boom: safety filter"})


class SafeNameTests(unittest.TestCase):
  def test_path_traversal_is_stripped_to_basename(self) -> None:
    self.assertEqual(draw._safe_name("../../etc/passwd"), "passwd")


class OriginGuardTests(unittest.TestCase):
  def test_missing_origin_allowed(self) -> None:  # curl/tests — not a CSRF vector
    self.assertTrue(draw._origin_allowed(None, "localhost:8788"))

  def test_same_origin_allowed(self) -> None:
    self.assertTrue(draw._origin_allowed("http://localhost:8788", "localhost:8788"))

  def test_cross_origin_refused(self) -> None:
    self.assertFalse(draw._origin_allowed("https://evil.example", "localhost:8788"))


class StudioServerHelperTests(unittest.TestCase):
  def test_an_empty_auth_means_no_provider_is_configured(self) -> None:
    studio, _ = start_studio(self, auth={})

    self.assertEqual(studio.boot_data()["providers"], {})


class GenerateHttpTests(unittest.TestCase):
  def setUp(self) -> None:
    self.studio, self.httpd = start_studio(self)

  def test_prompt_only_request_starts_generation_without_image(self) -> None:
    self.studio.start_job = MagicMock(return_value="draw123")
    body = json.dumps({"prompt": "a clean diagram", "model": "gdm:nb2"})
    conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=2)
    self.addCleanup(conn.close)
    conn.request("POST", "/generate", body=body, headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    payload = json.loads(response.read())

    self.assertEqual(response.status, 200)
    self.assertEqual(payload, {"job_id": "draw123"})
    self.studio.start_job.assert_called_once_with(
      image_b64=None,
      prompt="a clean diagram",
      model="gdm:nb2",
      quality=None,
      resolution=None,
      aspect=None,
      thinking=None,
      w=1024,
      h=1024,
    )

  def test_blank_prompt_with_an_image_uses_the_default_prompt(self) -> None:
    self.studio.start_job = MagicMock(return_value="draw124")
    body = json.dumps({"prompt": "   ", "image": _IMG_DATAURL, "model": "gdm:nb2"})
    conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=2)
    self.addCleanup(conn.close)
    conn.request("POST", "/generate", body=body, headers={"Content-Type": "application/json"})
    response = conn.getresponse()

    self.assertEqual(response.status, 200, response.read())
    self.assertEqual(self.studio.start_job.call_args.kwargs["prompt"], draw.DEFAULT_PROMPT.strip())

  def test_disabled_model_is_rejected_server_side(self) -> None:
    boot = self.studio.boot_data()
    disabled = next(model for model in boot["models"] if model["alias"] == "oai:gpt-image-2")
    disabled.update(enabled=False, availability="unavailable", reason="not on this endpoint")
    studio = draw.Studio([], "gdm:nb2")
    studio.boot_data = MagicMock(return_value=boot)
    studio.start_job = MagicMock(return_value="must-not-run")
    httpd = draw._Server(("127.0.0.1", 0), draw._make_handler(studio))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(thread.join, 2)
    self.addCleanup(httpd.server_close)
    self.addCleanup(httpd.shutdown)

    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
    self.addCleanup(conn.close)
    conn.request(
      "POST", "/generate",
      body=json.dumps({"prompt": "a clean diagram", "model": "oai:gpt-image-2"}),
      headers={"Content-Type": "application/json"},
    )
    response = conn.getresponse()

    self.assertEqual(response.status, 400)
    self.assertEqual(json.loads(response.read()), {"error": "not on this endpoint"})
    studio.start_job.assert_not_called()


class HostGuardTests(unittest.TestCase):
  def test_loopback_hosts_allowed(self) -> None:
    for h in ("localhost:8788", "127.0.0.1:8788", "[::1]:8788", "localhost"):
      self.assertTrue(draw._host_allowed(h), h)

  def test_rebinding_host_and_missing_host_refused(self) -> None:  # DNS-rebinding defense
    self.assertFalse(draw._host_allowed("attacker.example:8788"))
    self.assertFalse(draw._host_allowed(None))

  def test_bound_address_allows_exactly_that_address_and_port(self) -> None:
    bound = ("100.101.102.103", 8788)
    verdicts = {h: draw._host_allowed(h, bound) for h in (
      "100.101.102.103:8788", "localhost:8788", "100.101.102.103:9999", "100.101.102.103",
      "attacker.example:8788")}

    self.assertEqual(verdicts, {
      "100.101.102.103:8788": True, "localhost:8788": True, "100.101.102.103:9999": False,
      "100.101.102.103": False, "attacker.example:8788": False})

  def test_bound_port_80_accepts_the_host_browsers_send_without_a_port(self) -> None:
    bound = ("100.101.102.103", 80)
    verdicts = {h: draw._host_allowed(h, bound) for h in (
      "100.101.102.103", "100.101.102.103:80", "100.101.102.103:8788", "attacker.example")}

    self.assertEqual(verdicts, {
      "100.101.102.103": True, "100.101.102.103:80": True, "100.101.102.103:8788": False,
      "attacker.example": False})


class BoundHostHttpTests(unittest.TestCase):
  """A studio started with `--host ADDR` serves Host: ADDR:port and nothing foreign.

  The socket binds to loopback so the test runs anywhere; `server_address` is then set to a
  Tailscale-style address, which is what the handler reads as the bound address."""

  def setUp(self) -> None:
    for p in (
      patch.object(draw.discovery, "load_fresh_cache", return_value=None),
      patch.object(draw.auth_resolve, "all_info", return_value={
        "google": AuthInfo("vertex", "env", "-", "GOOGLE_APPLICATION_CREDENTIALS", True),
        "openai": AuthInfo("azure", "env", "-", "AZURE_OPENAI_API_KEY", True),
        "codex": AuthInfo("unset", "-", "-", "-", False, "Run `codex login`")}),
    ):
      p.start()
      self.addCleanup(p.stop)
    self.studio = draw.Studio([], "gdm:nb2")
    self.studio.start_job = MagicMock(return_value="draw123")
    self.httpd = draw._Server(("127.0.0.1", 0), draw._make_handler(self.studio))
    self.port = self.httpd.server_port
    self.httpd.server_address = ("100.101.102.103", self.port)
    self.addr = f"100.101.102.103:{self.port}"
    thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(self.httpd.server_close)
    self.addCleanup(self.httpd.shutdown)

  def _request(self, method: str, headers: dict[str, str], body: str | None = None) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
    self.addCleanup(conn.close)
    conn.putrequest(method, "/" if method == "GET" else "/generate", skip_host=True)
    for name, value in {**headers, "Content-Length": str(len(body or ""))}.items():
      conn.putheader(name, value)
    conn.endheaders((body or "").encode())
    response = conn.getresponse()
    response.read()
    return response.status

  def test_page_served_to_bound_address_and_refused_to_foreign_host(self) -> None:
    statuses = {
      "bound": self._request("GET", {"Host": self.addr}),
      "foreign": self._request("GET", {"Host": f"attacker.example:{self.port}"}),
    }

    self.assertEqual(statuses, {"bound": 200, "foreign": 403})

  def test_generate_with_mismatched_origin_is_refused(self) -> None:
    body = json.dumps({"prompt": "a clean diagram", "model": "gdm:nb2"})

    status = self._request(
      "POST", {"Host": self.addr, "Origin": "http://attacker.example"}, body)

    self.assertEqual(status, 403)
    self.studio.start_job.assert_not_called()

  def test_generate_with_matching_origin_starts_job(self) -> None:
    body = json.dumps({"prompt": "a clean diagram", "model": "gdm:nb2"})

    status = self._request("POST", {"Host": self.addr, "Origin": f"http://{self.addr}"}, body)

    self.assertEqual(status, 200)
    self.studio.start_job.assert_called_once()


class ServeBindTests(unittest.TestCase):
  """`serve()` binds where `--host` says, warns off loopback, and refuses what it can't guard."""

  def _serve(self, host: str) -> tuple[MagicMock, str]:
    server = MagicMock()
    out = io.StringIO()
    with (
      patch.object(draw, "Studio"),
      patch.object(draw, "_make_handler", return_value="handler"),
      patch.object(draw, "_Server", return_value=server) as server_cls,
      contextlib.redirect_stdout(out),
    ):
      draw.serve([], port=8788, open_browser=False, host=host)
    return server_cls, out.getvalue()

  def test_default_binds_loopback_without_warning(self) -> None:
    server_cls, out = self._serve("127.0.0.1")

    server_cls.assert_called_once_with(("127.0.0.1", 8788), "handler")
    self.assertEqual(out.splitlines()[:2], [
      "genimg draw studio → http://localhost:8788  (0 source images)", "  Ctrl-C to stop."])

  def test_non_loopback_host_binds_there_and_warns(self) -> None:
    server_cls, out = self._serve("100.101.102.103")

    server_cls.assert_called_once_with(("100.101.102.103", 8788), "handler")
    self.assertEqual(out.splitlines()[:2], [
      "genimg draw studio → http://100.101.102.103:8788  (0 source images)",
      "  warning: anyone who can reach 100.101.102.103:8788 can generate with your credentials "
      "and open every image in ~/.genimg/generations and the images you loaded."])

  def test_other_loopback_address_is_advertised_by_number(self) -> None:
    # localhost resolves to 127.0.0.1, where a 127.0.0.2 server is not listening.
    server_cls, out = self._serve("127.0.0.2")

    server_cls.assert_called_once_with(("127.0.0.2", 8788), "handler")
    self.assertEqual(out.splitlines()[:2], [
      "genimg draw studio → http://127.0.0.2:8788  (0 source images)", "  Ctrl-C to stop."])

  def test_wildcard_host_is_refused(self) -> None:
    with (
      patch.object(draw, "_Server") as server_cls,
      self.assertRaisesRegex(RuntimeError, "every network; pass one address"),
    ):
      draw.serve([], open_browser=False, host="0.0.0.0")
    server_cls.assert_not_called()

  def test_hostname_is_refused(self) -> None:
    with (
      patch.object(draw, "_Server") as server_cls,
      self.assertRaisesRegex(RuntimeError, "needs an IPv4 address"),
    ):
      draw.serve([], open_browser=False, host="studio.example")
    server_cls.assert_not_called()

  def test_address_not_on_this_machine_is_named(self) -> None:
    unavailable = OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")
    with (
      patch.object(draw, "Studio"),
      patch.object(draw, "_make_handler"),
      patch.object(draw, "_Server", side_effect=unavailable),
      self.assertRaisesRegex(RuntimeError, "100.101.102.103 is not an address of this machine"),
    ):
      draw.serve([], open_browser=False, host="100.101.102.103")


class BootJsonTests(unittest.TestCase):
  def test_angle_bracket_in_source_name_is_escaped(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    f = tmp / "a<b.png"
    f.write_bytes(b"x")
    with patch.object(metadata, "GENIMG_HOME", tmp), patch.object(metadata, "GEN_DIR", tmp / "gen"):
      js = draw._boot_json(draw.Studio([f], "gdm:nb2"))
    self.assertIn("a\\u003cb.png", js)
    self.assertNotIn("<", js)

  def test_boot_data_includes_first_image_prompt_starters(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    with patch.object(metadata, "GENIMG_HOME", tmp), patch.object(metadata, "GEN_DIR", tmp / "gen"):
      starters = draw.Studio([], "gdm:nb2").boot_data()["promptStarters"]
    self.assertEqual([item["label"] for item in starters], ["Create", "Diagram", "Polish"])

  def test_discrete_model_parameters_use_segmented_controls_not_native_sliders(self) -> None:
    self.assertIn('class="segctl"', draw.PAGE)
    self.assertIn('role="radiogroup"', draw.PAGE)
    self.assertIn('role="radio"', draw.PAGE)
    self.assertNotIn('type="range"', draw.PAGE)
    self.assertIn('grid-template-columns:repeat(var(--segments),64px)', draw.PAGE)
    self.assertIn('grid-template-rows:12px 36px', draw.PAGE)

  def test_header_keeps_model_separate_from_collapsible_generation_controls(self) -> None:
    self.assertIn('class="headmain"', draw.PAGE)
    self.assertIn('class="modelslot controlfield"', draw.PAGE)
    self.assertIn('id="generationControls"', draw.PAGE)
    self.assertIn('data-act="toggleControls"', draw.PAGE)
    self.assertIn('class="controltoggleinner"', draw.PAGE)
    self.assertIn('function panelTopIcon', draw.PAGE)
    self.assertNotIn('id="modelStatus"', draw.PAGE)
    self.assertNotIn('generation unverified', draw.PAGE)
    self.assertNotIn('availability unconfirmed', draw.PAGE)
    self.assertIn('>Aspect ratio</label>', draw.PAGE)

  def test_generation_controls_only_render_supported_choices(self) -> None:
    self.assertNotIn('Model default', draw.PAGE)
    self.assertNotIn('function fixedControl', draw.PAGE)
    self.assertIn('(qualities.length?segmentedControl', draw.PAGE)
    self.assertIn('(resolutions.length>1?segmentedControl', draw.PAGE)
    self.assertIn('(thinking.length?segmentedControl', draw.PAGE)
    self.assertIn('.qualityfield,.sizefield{width:max-content}', draw.PAGE)
    self.assertNotIn('.qualityfield{width:202px}', draw.PAGE)
    self.assertNotIn('.sizefield{width:270px}', draw.PAGE)

  def test_control_rerenders_restore_focus_and_hide_probe_details(self) -> None:
    self.assertIn('restoreControlFocus', draw.PAGE)
    self.assertIn('Selected model is unavailable', draw.PAGE)
    self.assertNotIn('gen.title=meta.enabled?"":meta.reason', draw.PAGE)

  def test_prompt_chip_selection_tracks_manual_prompt_edits(self) -> None:
    self.assertIn("function updatePromptChipState", draw.PAGE)
    self.assertIn("updatePromptChipState();", draw.PAGE)

  def test_loading_a_source_over_a_drawing_asks_first(self) -> None:
    self.assertIn("if(hasContent()&&!confirm(`Replace the canvas with ${name}? Your drawing will be lost.`))return;", draw.PAGE)

  def test_drawing_tools_drop_the_image_selection_and_clear_asks_first(self) -> None:
    self.assertIn('function setTool(t){ S.tool=t; if(t!=="move")S.selectedId=null;', draw.PAGE)
    self.assertNotIn('S.tool="pen"', draw.PAGE)  # every switch to Pen goes through setTool
    self.assertIn('if(hasContent()&&!confirm("Clear the canvas? Your drawing will be lost."))return;', draw.PAGE)

  def test_image_size_keeps_the_users_pick_and_derives_the_shown_and_priced_size(self) -> None:
    # A wide stroke used to overwrite 1K with 2K for good, doubling the estimate unasked.
    self.assertNotIn("S.resolution=", draw.PAGE)  # only the size control's own click sets it
    self.assertIn('segmentedControl("resolution","Image size",resolutions,selectedResolution(),"sizefield")', draw.PAGE)
    self.assertIn('const res=(meta.resolutionOptions||[]).length?selectedResolution():"";', draw.PAGE)

  def test_start_with_chips_ask_before_replacing_typed_text(self) -> None:
    self.assertIn("if(S.prompt.trim()&&!templates.includes(S.prompt)&&!confirm(", draw.PAGE)
    self.assertIn("if(p&&replacePrompt(p.prompt,p.label))", draw.PAGE)
    self.assertIn('if(replacePrompt(BOOT.defaultPrompt,"Default"))', draw.PAGE)

  def test_reload_or_close_warns_while_the_canvas_has_content(self) -> None:
    self.assertIn('window.addEventListener("beforeunload",(e)=>{ if(hasContent()){e.preventDefault();e.returnValue="";} });', draw.PAGE)

  def test_canvas_keeps_its_centre_when_a_panel_opens_or_closes(self) -> None:
    # Opening the Generated panel halved the canvas and left the drawing off to the right.
    self.assertIn("S.view={...S.view,x:S.view.x+(cw-cvSize[0])/2,y:S.view.y+(ch-cvSize[1])/2}", draw.PAGE)

  def test_fit_view_records_the_canvas_size_it_fitted_to(self) -> None:
    # A toolbar that wraps while an image loads resizes the canvas before zoomFit; the resize
    # callback then shifted the fitted image off-centre by half the change.
    fit = draw.PAGE[draw.PAGE.index("function zoomFit(){"):draw.PAGE.index("function updateZoom(")]
    self.assertIn("if(cv.clientWidth&&cv.clientHeight) cvSize=[cv.clientWidth,cv.clientHeight];", fit)

  def test_auto_aspect_refreshes_visible_resolution_options(self) -> None:
    self.assertIn("function sizeControlKey", draw.PAGE)
    self.assertIn("sizeControlKey()!==S.sizeControlKey", draw.PAGE)

  def test_model_switch_resets_the_aspect_before_reading_its_sizes(self) -> None:
    # Gemini at 21:9 → GPT Image 2 read the sizes for 21:9, then reset to Auto, leaving a 1K
    # button that priced and generated 2K.
    topbar = draw.PAGE[draw.PAGE.index("function renderTopbar(){"):draw.PAGE.index("function renderToolbar(){")]
    reset = topbar.index('if(S.aspect!=="auto"&&!supportedAspects.includes(S.aspect))S.aspect="auto";')
    self.assertLess(reset, topbar.index("resolutions=resolutionOptions(meta)"))
    self.assertLess(reset, topbar.index("S.sizeControlKey=sizeControlKey(meta);"))

  def test_studio_card_scrolls_and_pins_generate_when_prompt_overflows(self) -> None:
    # issue #40: body is overflow:hidden and the canvas keeps a 340px floor, so without a
    # scrollable card an expanded prompt pushed Generate below a 769px-tall viewport.
    self.assertIn('#studiogrid>.card{grid-column:1;min-height:0;overflow-y:auto}', draw.PAGE)
    self.assertIn('#generateBtn{position:sticky;bottom:0}', draw.PAGE)

  def test_fit_button_uses_a_fit_to_content_glyph(self) -> None:
    # #95 row 18: the maximise/fullscreen arrows promised a fullscreen mode that does not exist.
    fit = draw.PAGE[draw.PAGE.index('data-act="zoomFit"'):]
    fit = fit[:fit.index("</button>")]
    self.assertIn('title="Fit to content (F)"', fit)
    self.assertIn('<rect x="8" y="8" width="8" height="8" rx="1"/>', fit)
    self.assertNotIn('<polyline points="15 3 21 3 21 9"/>', fit)

  def test_generated_panel_uses_one_persistent_right_rail(self) -> None:
    self.assertIn('class="trayframe"', draw.PAGE)
    self.assertIn('class="trayframe expanded"', draw.PAGE)
    self.assertIn('class="trayrail"', draw.PAGE)
    self.assertIn('function panelRightIcon', draw.PAGE)
    self.assertIn('#traycol{grid-column:3}', draw.PAGE)
    self.assertIn('title="Show generated images"', draw.PAGE)
    self.assertIn('title="Hide generated images"', draw.PAGE)


class StudioModelsTests(unittest.TestCase):
  def test_includes_all_supported_editable_models(self) -> None:
    models = draw._studio_models()
    aliases = [m["alias"] for m in models]
    for a in ("gdm:nb2", "gdm:nbp", "gdm:nb2-lite", "oai:gpt-image-2", "oai:gpt-image-1.5"):
      self.assertIn(a, aliases)

  def test_labels_pair_the_short_alias_with_a_readable_model_name(self) -> None:
    # #95 row 12: `oai:gpt-image-2.5-sunburst · gpt-image-2.5-sunburst` never matched the
    # `oai:gi2.5` the docs use, and was cut off in the picker.
    labels = {m["alias"]: m["label"] for m in draw._studio_models()}
    picked = ("oai:gpt-image-2.5-sunburst", "oai:gpt-image-2.5-flare", "oai:gpt-image-1-mini",
              "gdm:nb2", "gdm:nb2-lite", "codex:image")
    self.assertEqual({alias: labels[alias] for alias in picked}, {
      "oai:gpt-image-2.5-sunburst": "gi2.5 · GPT Image 2.5 Sunburst",
      "oai:gpt-image-2.5-flare": "gi2.5-flare · GPT Image 2.5 Flare",
      "oai:gpt-image-1-mini": "gi1-mini · GPT Image 1 Mini",
      "gdm:nb2": "nb2 · Gemini 3.1 Flash Image",
      "gdm:nb2-lite": "nb2-lite · Gemini 3.1 Flash Lite Image",
      "codex:image": "codex:image · Codex subscription",  # the provider picks the model
    })

  def test_resolution_controls_only_appear_for_models_that_support_them(self) -> None:
    models = {model["alias"]: model for model in draw._studio_models()}
    self.assertEqual(models["codex:image"]["resolutionOptions"], [])
    self.assertEqual(models["gdm:nb2"]["resolutionOptions"], ["512", "1K", "2K", "4K"])
    self.assertEqual(models["gdm:nb2-lite"]["resolutionOptions"], ["1K"])
    self.assertEqual(models["oai:gpt-image-2"]["resolutionOptions"], ["1K", "2K", "4K"])
    self.assertEqual(
      models["oai:gpt-image-2"]["resolutionOptionsByAspect"]["16:9"], ["2K", "4K"])

  def test_gemini_models_expose_their_distinct_aspect_and_thinking_controls(self) -> None:
    models = {model["alias"]: model for model in draw._studio_models()}
    self.assertIn("1:8", models["gdm:nb2"]["aspectOptions"])
    self.assertEqual(len(models["gdm:nb2"]["aspectOptions"]), 14)
    self.assertNotIn("1:8", models["gdm:nbp"]["aspectOptions"])
    self.assertEqual(len(models["gdm:nbp"]["aspectOptions"]), 10)
    self.assertEqual(models["gdm:nb2"]["thinkingOptions"], ["minimal", "high"])
    self.assertEqual(models["gdm:nbp"]["thinkingOptions"], [])
    self.assertIn("1:8", models["gdm:nb2-lite"]["aspectOptions"])
    self.assertEqual(len(models["gdm:nb2-lite"]["aspectOptions"]), 14)


class AvailableModelsTests(unittest.TestCase):
  AUTH_OK = {"codex": {"ok": True, "mode": "subscription", "hint": ""},
             "antigravity": {"ok": True, "mode": "subscription", "hint": ""},
             "google": {"ok": True, "mode": "vertex", "hint": ""},
             "openai": {"ok": True, "mode": "azure", "hint": ""}}

  def test_no_cache_shows_all_grouped_models_enabled_when_auth_is_ready(self) -> None:
    models = draw.available_models(None, self.AUTH_OK)
    self.assertEqual([m["alias"] for m in models], [m["alias"] for m in draw.STUDIO_MODELS])
    self.assertTrue(all(m["enabled"] for m in models))

  def test_provider_without_auth_is_kept_but_disabled_with_reason(self) -> None:
    auth = {**self.AUTH_OK, "openai": {"ok": False, "mode": "unset", "hint": "Run genimg setup"}}
    models = draw.available_models(None, auth)
    openai = [m for m in models if m["provider"] == "openai"]
    self.assertTrue(openai)
    self.assertTrue(all(not m["enabled"] for m in openai))
    self.assertTrue(all(m["reason"] == "Run genimg setup" for m in openai))

  def test_openai_missing_disabled_but_google_missing_remains_selectable(self) -> None:
    cache = {"probes": {
      "gdm:nb2": {"status": "missing"},            # Vertex under-reports → keep
      "oai:gpt-image-2": {"status": "listed"},     # keep
      "oai:gpt-image-1.5": {"status": "missing"},  # absent from this endpoint's catalog → disable
    }}
    models = {m["alias"]: m for m in draw.available_models(cache, self.AUTH_OK)}
    self.assertTrue(models["gdm:nb2"]["enabled"])
    self.assertEqual(models["gdm:nb2"]["availability"], "unconfirmed")
    self.assertTrue(models["oai:gpt-image-2"]["enabled"])
    self.assertEqual(models["oai:gpt-image-2"]["availability"], "listed")
    self.assertFalse(models["oai:gpt-image-1.5"]["enabled"])

  def test_provider_region_failure_disables_only_affected_google_models(self) -> None:
    cache = {"probes": {"gdm:nbp": {"status": "403", "detail": "permission denied"}}}
    models = {m["alias"]: m for m in draw.available_models(cache, self.AUTH_OK)}
    self.assertFalse(models["gdm:nbp"]["enabled"])
    self.assertIn("permission denied", models["gdm:nbp"]["reason"])
    self.assertTrue(models["gdm:nb2"]["enabled"])


class HistoryItemsTests(unittest.TestCase):
  def test_lists_images_newest_first_capped_and_url(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    with patch.object(metadata, "GENIMG_HOME", tmp), patch.object(metadata, "GEN_DIR", tmp / "generations"):
      studio = draw.Studio([], "gdm:nb2")
      for name, mt in [("old.png", 1000), ("mid.png", 2000), ("new.png", 3000)]:
        p = studio.gen_dir / name
        p.write_bytes(b"x")
        os.utime(p, (mt, mt))
      (studio.gen_dir / "notes.txt").write_text("x")  # non-image → excluded
      items = studio.history_items(limit=2)
    self.assertEqual([i["name"] for i in items], ["new.png", "mid.png"])
    self.assertEqual(items[0], {"name": "new.png", "url": "/gen/new.png", "model": None, "time": None})

  def test_special_char_filename_is_url_encoded(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    with patch.object(metadata, "GENIMG_HOME", tmp), patch.object(metadata, "GEN_DIR", tmp / "generations"):
      studio = draw.Studio([], "gdm:nb2")
      (studio.gen_dir / "a b&c.png").write_bytes(b"x")
      items = studio.history_items()
    self.assertEqual(items[0]["name"], "a b&c.png")
    self.assertEqual(items[0]["url"], "/gen/a%20b%26c.png")

  def test_enriches_from_metadata_sidecar(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    with (
      patch.object(metadata, "GENIMG_HOME", tmp),
      patch.object(metadata, "GEN_DIR", tmp / "generations"),
      patch.object(metadata, "META_DIR", tmp / "metadata"),
    ):
      studio = draw.Studio([], "gdm:nb2")
      img = studio.gen_dir / "g.png"
      img.write_bytes(b"x")
      metadata.META_DIR.mkdir(parents=True, exist_ok=True)
      (metadata.META_DIR / "id.json").write_text(
        json.dumps({"alias": "gdm:nb2", "time": "2026-07-06T12:00:00", "outputs": [{"path": str(img)}]}))
      items = studio.history_items()
    self.assertEqual(items[0], {"name": "g.png", "url": "/gen/g.png", "model": "gdm:nb2", "time": "2026-07-06T12:00:00"})

  def test_relative_output_path_resolved_against_workdir(self) -> None:
    tmp = Path(tempfile.mkdtemp())
    with (
      patch.object(metadata, "GENIMG_HOME", tmp),
      patch.object(metadata, "GEN_DIR", tmp / "generations"),
      patch.object(metadata, "META_DIR", tmp / "metadata"),
    ):
      studio = draw.Studio([], "gdm:nb2")
      (studio.gen_dir / "r.png").write_bytes(b"x")
      metadata.META_DIR.mkdir(parents=True, exist_ok=True)
      # sidecar stores a RELATIVE output path + the workdir it was generated in
      (metadata.META_DIR / "id.json").write_text(json.dumps(
        {"alias": "gdm:nbp", "time": "2026-01-01T00:00", "workdir": str(studio.gen_dir), "outputs": [{"path": "r.png"}]}))
      items = studio.history_items()
    self.assertEqual(items[0]["model"], "gdm:nbp")


class BootDataModelFilterTests(unittest.TestCase):
  def _models(self, fresh_cache) -> list[dict]:
    tmp = Path(tempfile.mkdtemp())
    with (
      patch.object(metadata, "GENIMG_HOME", tmp),
      patch.object(metadata, "GEN_DIR", tmp / "generations"),
      patch.object(draw.discovery, "load_fresh_cache", return_value=fresh_cache),
      patch.object(draw.auth_resolve, "all_info", return_value={
        "google": AuthInfo("vertex", "env", "-", "GOOGLE_APPLICATION_CREDENTIALS", True),
        "openai": AuthInfo("azure", "env", "-", "AZURE_OPENAI_API_KEY", True),
        "codex": AuthInfo("unset", "-", "-", "-", False, "Run `codex login`")}),
    ):
      return draw.Studio([], "gdm:nb2").boot_data()["models"]

  def test_stale_or_absent_cache_shows_all(self) -> None:
    # load_fresh_cache() returns None when stale/absent → all remain visible as unknown.
    self.assertEqual(len(self._models(None)), len(draw.STUDIO_MODELS))

  def test_fresh_cache_marks_unreachable_without_hiding_it(self) -> None:
    models = {m["alias"]: m for m in self._models(
      {"probes": {"oai:gpt-image-1.5": {"status": "missing"}}})}
    self.assertFalse(models["oai:gpt-image-1.5"]["enabled"])
    self.assertTrue(models["gdm:nb2"]["enabled"])


class DrawCommandModelTests(unittest.TestCase):
  """The studio model must support image input for iterations after the first image."""

  def _serve_model(self, args: list[str], default_cfg: str | None) -> str:
    return self._serve_kwargs(args, default_cfg)["model"]

  def _serve_kwargs(self, args: list[str], default_cfg: str | None) -> dict[str, str]:
    captured: dict[str, str] = {}

    def fake_serve(sources, *, port, model, open_browser, host):
      captured["model"] = model
      captured["host"] = host

    with (
      patch.object(draw, "serve", side_effect=fake_serve),
      patch.object(cli.config, "get_default_model", return_value=default_cfg),
    ):
      CliRunner().invoke(cli._app, ["draw", "--no-open", *args])
    return captured

  def test_alias_is_canonicalized_to_studio_model(self) -> None:
    self.assertEqual(self._serve_model(["-m", "oai:gi2"], None), "oai:gpt-image-2")

  def test_no_model_uses_config_default_when_supported(self) -> None:
    self.assertEqual(self._serve_model([], "gdm:nbp"), "gdm:nbp")

  def test_host_defaults_to_loopback_and_passes_through(self) -> None:
    hosts = {
      "default": self._serve_kwargs([], None)["host"],
      "tailnet": self._serve_kwargs(["--host", "100.101.102.103"], None)["host"],
    }

    self.assertEqual(hosts, {"default": "127.0.0.1", "tailnet": "100.101.102.103"})

  def test_port_outside_1_to_65535_is_a_parser_error(self) -> None:
    for port in ("0", "70000"):
      with self.subTest(port=port), patch.object(draw, "serve") as serve:
        result = CliRunner().invoke(cli._app, ["draw", "--no-open", "--port", port])
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("1<=x<=65535", result.output)
        serve.assert_not_called()


class StudioVisionModesTests(unittest.TestCase):
  """NB3 vision features in Draw Studio: mask brush, transparent, SVG, upscale, layers & 1-shot pairs."""

  def setUp(self) -> None:
    self.tmp = Path(tempfile.mkdtemp())
    self.src = self.tmp / "src.png"
    from PIL import Image
    Image.new("RGB", (64, 64), (10, 20, 30)).save(self.src, format="PNG")
    self._patches = [
      patch.object(metadata, "GENIMG_HOME", self.tmp),
      patch.object(metadata, "GEN_DIR", self.tmp / "generations"),
      patch.object(draw, "_genimg_cmd", return_value=["genimg"]),
      patch.object(cli.config, "load", return_value={}),
      patch.object(cli.auth_resolve, "info", return_value=AuthInfo("vertex", "env", "-", "ADC", True)),
      patch.object(draw.discovery, "load_fresh_cache", return_value=None),
      patch.object(draw.auth_resolve, "all_info", return_value={
        "google": AuthInfo("vertex", "env", "-", "ADC", True),
        "openai": AuthInfo("direct", "env", "-", "KEY", True),
        "codex": AuthInfo("unset", "-", "-", "-", False, "Run `codex login`"),
      }),
    ]
    for p in self._patches:
      p.start()
      self.addCleanup(p.stop)
    self.studio = draw.Studio([self.src], default_model="gdm:nb3")

  def _dry_run(self, argv: list[str]) -> str | None:
    args = argv[1:]
    if "--" in args:
      args = args[:args.index("--")] + ["--dry-run"] + args[args.index("--"):]
    else:
      args = [*args, "--dry-run"]
    res = CliRunner().invoke(cli._app, args)
    if res.exit_code == 0 and "dry-run: no API call made" in res.output:
      return None
    return res.output.strip() or repr(res.exception)

  def _spawn_argv(self, **kw) -> list[str]:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    defaults = dict(image_b64=data_url, prompt="edit", model="gdm:nb3",
                    quality=None, resolution="2K", aspect="16:9", thinking="high", w=64, h=64)
    defaults.update(kw)
    with patch.object(draw.subprocess, "Popen", return_value=MagicMock()) as popen:
      self.studio.start_job(**defaults)
    return popen.call_args.args[0]

  def test_studio_models_expose_nb3_vision_capabilities(self) -> None:
    models = {m["alias"]: m for m in draw._studio_models()}
    nb3 = models["gdm:nb3"]
    self.assertTrue(nb3["maskEdit"] and nb3["transparent"] and nb3["svgLayering"] and nb3["customSize"])
    self.assertEqual(nb3["upscaleResolutions"], ["2K", "4K", "8K"])
    nb2 = models["gdm:nb2"]
    self.assertFalse(nb2["maskEdit"] or nb2["transparent"] or nb2["svgLayering"] or nb2["upscaleResolutions"])

  def test_vision_job_argvs_pass_cli_dry_run_parity(self) -> None:
    # Binary mask omits -a and -r and passes --mask.
    argv_mask = self._spawn_argv(mask_b64=_IMG_DATAURL, resolution="4K", aspect="16:9")
    self.assertIn("--mask", argv_mask)
    self.assertNotIn("-r", argv_mask)
    self.assertNotIn("-a", argv_mask)
    self.assertIsNone(self._dry_run(argv_mask))

    # Transparent cutout passes --transparent.
    argv_tr = self._spawn_argv(transparent=True)
    self.assertIn("--transparent", argv_tr)
    self.assertIsNone(self._dry_run(argv_tr))

    # SVG clamps 4K -> 2K and uses .svg output.
    argv_svg = self._spawn_argv(svg=True, resolution="4K")
    self.assertIn("--svg", argv_svg)
    self.assertEqual(argv_svg[argv_svg.index("-r") + 1], "2K")
    self.assertTrue(argv_svg[argv_svg.index("-o") + 1].endswith(".svg"))
    self.assertIsNone(self._dry_run(argv_svg))

    # Upscale invokes `genimg upscale` subcommand directly.
    argv_up = self._spawn_argv(upscale=True, resolution="4K", prompt="")
    self.assertEqual(argv_up[1], "upscale")
    self.assertEqual(argv_up[argv_up.index("-r") + 1], "4K")
    self.assertIsNone(self._dry_run(argv_up))

    # 1-shot example pair from /src/0 + data URL passes --example BEFORE:AFTER.
    argv_ex = self._spawn_argv(example_before="/src/0", example_after=_IMG_DATAURL)
    self.assertIn("--example", argv_ex)
    self.assertIsNone(self._dry_run(argv_ex))

  def test_example_resolution_blocks_traversal_and_unknown_refs(self) -> None:
    dest = self.studio.workdir / "ex.png"
    self.assertEqual(self.studio._resolve_example_image("/src/0", dest), self.src)
    gen_img = self.studio.gen_dir / "saved.png"
    gen_img.write_bytes(b"png")
    self.assertEqual(self.studio._resolve_example_image("/gen/saved.png?t=123", dest), gen_img.resolve())
    for bad in ("/etc/passwd", "/src/99", "/gen/../../etc/passwd", "https://evil.example/a.png"):
      with self.subTest(bad=bad), self.assertRaises(ValueError):
        self.studio._resolve_example_image(bad, dest)

  def test_status_reports_svg_and_multilayer_outputs(self) -> None:
    proc = MagicMock()
    proc.poll.return_value = 0
    log = self.studio.workdir / "j.log"
    log.write_text("")

    # SVG + preview
    svg_out = self.studio.gen_dir / "draw_s1.svg"
    svg_prev = self.studio.gen_dir / "draw_s1_preview.png"
    svg_out.write_text("<svg/>")
    svg_prev.write_bytes(b"png")
    with patch.object(draw.time, "time", return_value=2000.0):
      self.studio.jobs["s1"] = draw._Job("s1", "gdm:nb3", proc, svg_out, log, kind="svg")
      st = self.studio.status("s1")
    self.assertEqual(st["status"], "done")
    self.assertEqual(st["resultUrl"], "/gen/draw_s1_preview.png?t=2000")
    self.assertEqual(st["svgUrl"], "/gen/draw_s1.svg?t=2000")

    # Multi-SVG layers + JPEG preview without single job.out
    svg_multi = self.studio.gen_dir / "draw_s2.svg"
    (self.studio.gen_dir / "draw_s2_layer1.svg").write_text("<svg/>")
    (self.studio.gen_dir / "draw_s2_layer0.svg").write_text("<svg/>")
    (self.studio.gen_dir / "draw_s2_preview.jpg").write_bytes(b"jpg")
    with patch.object(draw.time, "time", return_value=2002.0):
      self.studio.jobs["s2"] = draw._Job("s2", "gdm:nb3", proc, svg_multi, log, kind="svg")
      st2 = self.studio.status("s2")
    self.assertEqual(st2["status"], "done")
    self.assertEqual(st2["resultUrl"], "/gen/draw_s2_preview.jpg?t=2002")
    self.assertEqual(st2["svgUrl"], "/gen/draw_s2_layer0.svg?t=2002")
    self.assertEqual([x["fileName"] for x in st2["svgFiles"]],
                     ["draw_s2_layer0.svg", "draw_s2_layer1.svg"])

    # Multi-layer outputs (_layer0, _layer1, _layer2)
    base_out = self.studio.gen_dir / "draw_l1.png"
    for idx in (2, 0, 1):
      (self.studio.gen_dir / f"draw_l1_layer{idx}.png").write_bytes(b"png")
    with patch.object(draw.time, "time", return_value=2001.0):
      self.studio.jobs["l1"] = draw._Job("l1", "gdm:nb3", proc, base_out, log)
      stl = self.studio.status("l1")
    self.assertEqual(stl["status"], "done")
    self.assertEqual([x["fileName"] for x in stl["layers"]],
                     ["draw_l1_layer0.png", "draw_l1_layer1.png", "draw_l1_layer2.png"])

  def test_http_endpoint_rejects_unsupported_vision_combos_and_serves_svg(self) -> None:
    self.studio.start_job = MagicMock(return_value="draw999")
    httpd = draw._Server(("127.0.0.1", 0), draw._make_handler(self.studio))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(httpd.server_close)
    self.addCleanup(httpd.shutdown)

    def post(payload: dict) -> tuple[int, dict]:
      conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
      self.addCleanup(conn.close)
      conn.request("POST", "/generate", body=json.dumps(payload), headers={"Content-Type": "application/json"})
      r = conn.getresponse()
      return r.status, json.loads(r.read())

    # Rejects half example pair, mask on non-NB3, mask+svg, upscale without image.
    for bad in (
      {"prompt": "x", "model": "gdm:nb3", "exampleBefore": "/src/0"},
      {"prompt": "x", "model": "gdm:nb2", "image": _IMG_DATAURL, "mask": _IMG_DATAURL},
      {"prompt": "x", "model": "gdm:nb3", "image": _IMG_DATAURL, "mask": _IMG_DATAURL, "svg": True},
      {"prompt": "", "model": "gdm:nb3", "upscale": True},
    ):
      code, _ = post(bad)
      self.assertEqual(code, 400, bad)
    self.studio.start_job.assert_not_called()

    # Valid upscale request succeeds and forwards upscale=True.
    code, body = post({"prompt": "", "model": "gdm:nb3", "image": _IMG_DATAURL, "upscale": True, "resolution": "4K"})
    self.assertEqual(code, 200, body)
    self.assertTrue(self.studio.start_job.call_args.kwargs["upscale"])

    # SVG file served with image/svg+xml MIME type, but rejected as a 1-shot example.
    (self.studio.gen_dir / "out.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
    self.addCleanup(conn.close)
    conn.request("GET", "/gen/out.svg")
    r = conn.getresponse()
    self.assertEqual(r.status, 200)
    self.assertEqual(r.getheader("Content-Type"), "image/svg+xml")

    for bad_ex in ("data:image/svg+xml;base64,PHN2Zy8+", "/gen/out.svg"):
      with self.assertRaises(ValueError):
        self.studio._resolve_example_image(bad_ex, self.tmp / "ex.png")

    # GIF source is transcoded to PNG and colon-containing filenames are staged to delimiter-free temp paths.
    from PIL import Image
    gif_src = self.tmp / "before:1.gif"
    Image.new("RGB", (16, 16), (9, 8, 7)).save(gif_src, format="GIF")
    colon_png = self.tmp / "after:2.png"
    Image.new("RGB", (16, 16), (1, 2, 3)).save(colon_png, format="PNG")
    studio2 = draw.Studio([gif_src, colon_png], default_model="oai:gi2")
    res_gif = studio2._resolve_example_image("/src/0", self.tmp / "staged_gif.png")
    res_colon = studio2._resolve_example_image("/src/1", self.tmp / "staged_colon.png")
    self.assertEqual(res_gif.suffix, ".png")
    self.assertNotIn(":", res_gif.name)
    self.assertNotIn(":", res_colon.name)
    with Image.open(res_gif) as decoded:
      self.assertEqual(decoded.format, "PNG")

  def test_browser_mask_flatten_alignment_and_clean_base_image(self) -> None:
    """Behavioral JS test: paint a mask over a translated/scaled canvas, run draw.PAGE's
    real flatten({includeMask:true}) and verify matching dimensions, accurate mask pixel
    placement, zero amber hatch leakage into the base image, and canvasRev load guard."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
      self.skipTest("node not available")

    js_src = draw.PAGE.split("<script>", 1)[1].split("</script>", 1)[0]
    # Expose internal helpers at the end of the IIFE for direct behavioral testing without modifying draw.PAGE.
    hook = "globalThis.__DRAW_TEST__ = { S, IMGS, flatten, generate, pdown, pmove, pup, toWorld, loadLayeredResult, getRev: () => canvasRev };"
    idx = js_src.rfind("})();")
    self.assertGreater(idx, 0)
    instrumented = js_src[:idx] + "\n" + hook + "\n" + js_src[idx:]

    harness = r"""
const fs = require("fs");
// Minimal pixel-accurate 2D Canvas mock recording fillRect, drawImage, and horizontal stroke segments.
function makeCanvas() {
  const c = { width: 1, height: 1, _buf: null };
  function ensure() {
    const need = c.width * c.height * 4;
    if (!c._buf || c._buf.length !== need) c._buf = new Uint8ClampedArray(need);
  }
  function parseColor(col) {
    if (col === "#fff" || col === "#ffffff") return [255, 255, 255, 255];
    if (col === "#000" || col === "#000000") return [0, 0, 0, 255];
    if (col === "#2266cc") return [34, 102, 204, 255];
    return [128, 128, 128, 255];
  }
  function setPx(x, y, rgba) {
    x = Math.round(x); y = Math.round(y);
    if (x < 0 || y < 0 || x >= c.width || y >= c.height) return;
    const o = (y * c.width + x) * 4;
    c._buf[o] = rgba[0]; c._buf[o+1] = rgba[1]; c._buf[o+2] = rgba[2]; c._buf[o+3] = rgba[3];
  }
  const st = { a: 1, d: 1, e: 0, f: 0, fillStyle: "#000", strokeStyle: "#000", lineWidth: 1, pts: [] };
  const ctx = {
    get fillStyle() { return st.fillStyle; }, set fillStyle(v) { st.fillStyle = v; },
    get strokeStyle() { return st.strokeStyle; }, set strokeStyle(v) { st.strokeStyle = v; },
    get lineWidth() { return st.lineWidth; }, set lineWidth(v) { st.lineWidth = v; },
    lineCap: "round", lineJoin: "round", globalCompositeOperation: "source-over",
    setTransform(a, b, sk, d, e, f) { st.a = a; st.d = d; st.e = e; st.f = f; },
    clearRect(x, y, w, h) { ensure(); c._buf.fill(0); },
    fillRect(x, y, w, h) {
      ensure();
      const rgba = parseColor(st.fillStyle);
      const x0 = Math.max(0, Math.floor(x * st.a + st.e));
      const y0 = Math.max(0, Math.floor(y * st.d + st.f));
      const x1 = Math.min(c.width, Math.ceil((x + w) * st.a + st.e));
      const y1 = Math.min(c.height, Math.ceil((y + h) * st.d + st.f));
      for (let yy = y0; yy < y1; yy++) for (let xx = x0; xx < x1; xx++) setPx(xx, yy, rgba);
    },
    drawImage(img, dx, dy, dw, dh) {
      ensure();
      if (img._buf) {
        for (let y = 0; y < Math.min(c.height, img.height); y++) {
          for (let x = 0; x < Math.min(c.width, img.width); x++) {
            const o = (y * img.width + x) * 4;
            if (img._buf[o + 3] > 0) setPx(x, y, [img._buf[o], img._buf[o+1], img._buf[o+2], img._buf[o+3]]);
          }
        }
        return;
      }
      const rgba = img._fill || [34, 102, 204, 255];
      const x0 = Math.max(0, Math.floor(dx * st.a + st.e));
      const y0 = Math.max(0, Math.floor(dy * st.d + st.f));
      const x1 = Math.min(c.width, Math.ceil((dx + dw) * st.a + st.e));
      const y1 = Math.min(c.height, Math.ceil((dy + dh) * st.d + st.f));
      for (let yy = y0; yy < y1; yy++) for (let xx = x0; xx < x1; xx++) setPx(xx, yy, rgba);
    },
    beginPath() { st.pts = []; },
    moveTo(x, y) { st.pts.push([x * st.a + st.e, y * st.d + st.f]); },
    lineTo(x, y) { st.pts.push([x * st.a + st.e, y * st.d + st.f]); },
    stroke() {
      ensure();
      const rgba = parseColor(st.strokeStyle);
      const r = Math.max(1, Math.round((st.lineWidth * st.a) / 2));
      for (let i = 1; i < st.pts.length; i++) {
        const [x0, y0] = st.pts[i - 1], [x1, y1] = st.pts[i];
        const steps = Math.max(1, Math.ceil(Math.hypot(x1 - x0, y1 - y0)));
        for (let k = 0; k <= steps; k++) {
          const cx = x0 + (x1 - x0) * (k / steps), cy = y0 + (y1 - y0) * (k / steps);
          for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
            if (dx * dx + dy * dy <= r * r) setPx(cx + dx, cy + dy, rgba);
          }
        }
      }
    },
    getImageData() { ensure(); return { data: c._buf }; },
    createPattern() { return "hatch"; },
  };
  c.getContext = () => ctx;
  c.toDataURL = () => { ensure(); return c; };
  c.getBoundingClientRect = () => ({ left: 100, top: 50, width: 400, height: 300 });
  c.setPointerCapture = () => {};
  c.addEventListener = () => {};
  c.style = {};
  c.dataset = {};
  return c;
}
const fakeEl = () => ({
  innerHTML: "", textContent: "", style: {}, dataset: {}, hidden: false, clientWidth: 400, clientHeight: 300,
  addEventListener() {}, setAttribute() {}, remove() {}, querySelectorAll: () => [],
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 400, height: 300 }),
  setPointerCapture() {}, classList: { toggle() {}, add() {}, remove() {} },
});
const els = { cv: makeCanvas() };
global.document = {
  getElementById: (id) => (els[id] || (els[id] = fakeEl())),
  createElement: (tag) => (tag === "canvas" ? makeCanvas() : fakeEl()),
  querySelectorAll: () => [],
  querySelector: () => null,
  addEventListener() {},
  body: { appendChild() {} },
};
global.window = { devicePixelRatio: 1, addEventListener() {}, innerWidth: 1440, innerHeight: 900, matchMedia: () => ({ matches: false }) };
global.ResizeObserver = class { observe() {} };
global.requestAnimationFrame = (fn) => fn();
global.setInterval = () => 0;
global.confirm = () => true;
const pendingImgs = [];
global.Image = class {
  set src(v) { this._src = v; pendingImgs.push(this); }
  get src() { return this._src; }
};

const boot = {
  sources: [],
  models: [{ alias: "gdm:nb3", label: "gdm:nb3", provider: "google", enabled: true, maskEdit: true, transparent: true, svgLayering: true, upscaleResolutions: ["2K", "4K"], resolutions: ["1K", "2K"], aspects: ["1:1"], thinkingOptions: ["minimal", "medium", "high"], qualityOptions: [] }],
  providers: { google: { label: "Google", ok: true } },
  providerOrder: ["google"],
  defaultModel: "gdm:nb3",
  defaultPrompt: "Edit",
  promptStarters: [],
  genDir: "~/.genimg/generations",
};
const code = fs.readFileSync(process.argv[2], "utf8").replace("/*__BOOT__*/", JSON.stringify(boot));
eval(code);

const T = globalThis.__DRAW_TEST__;
// 1. Place a known blue 200x100 image at world (-100, -50) under a translated + scaled viewport.
const img = { naturalWidth: 200, naturalHeight: 100, _fill: [34, 102, 204, 255] };
T.IMGS[1] = img;
T.S.items.push({ id: 1, url: "/src/0", x: -100, y: -50, w: 200, h: 100, hidden: false, name: "Base" });
T.S.view = { x: 260, y: 180, s: 1.5 };
T.S.tool = "mask";
T.S.brushLevel = 2; // BRUSH_PX[2] = 6 -> mask width = 24 world units

// Paint a mask stroke over the RIGHT half of the image (world x = +30..+70, y = 0) using real screen pointer coords.
const toScreen = (wx, wy) => ({
  clientX: 100 + wx * T.S.view.s + T.S.view.x,
  clientY: 50 + wy * T.S.view.s + T.S.view.y,
  button: 0, pointerId: 1, target: els.cv,
});
T.pdown(toScreen(30, 0));
T.pmove(toScreen(70, 0));
T.pup();

const flat = T.flatten({ includeMask: true, noPad: true });
const baseC = flat.url, maskC = flat.maskUrl;
const pxAt = (can, x, y) => {
  const o = (y * can.width + x) * 4;
  return [can._buf[o], can._buf[o+1], can._buf[o+2], can._buf[o+3]];
};
// Check left half (unmasked, x = 25% width, y = 50% height) vs right half (masked, x = 75% width, y = 50% height).
const lx = Math.floor(baseC.width * 0.25), rx = Math.floor(baseC.width * 0.75), my = Math.floor(baseC.height * 0.5);
const out = {
  sameDims: baseC.width === maskC.width && baseC.height === maskC.height && baseC.width === 400 && baseC.height === 200,
  baseLeft: pxAt(baseC, lx, my),
  baseRight: pxAt(baseC, rx, my),
  maskLeft: pxAt(maskC, lx, my),
  maskRight: pxAt(maskC, rx, my),
};

// 2. Verify canvasRev cancels loadLayeredResult if user edits canvas mid-load.
T.S.jobs.push({ id: "j1", status: "done", layers: [{ url: "/gen/l0.png" }, { url: "/gen/l1.png" }] });
T.loadLayeredResult("j1");
// Simulate user painting a new stroke BEFORE the async layer images finish loading.
T.S.tool = "pen";
T.pdown(toScreen(-40, 0));
T.pmove(toScreen(-20, 0));
T.pup();
pendingImgs.forEach((im) => { im.naturalWidth = 100; im.naturalHeight = 100; im.onload(); });
out.keptOriginalItem = T.S.items.length === 1 && T.S.items[0].name === "Base";
out.keptNewStroke = T.S.strokes.length === 1;

// 3. Verify active mask with no visible canvas content is rejected (never submitted as unmasked txt2img),
//    while ordinary text-to-image on an empty canvas without mask strokes still submits.
const fetchCalls = [];
global.fetch = async (url, opts) => {
  fetchCalls.push({ url, body: JSON.parse(opts.body) });
  return { ok: true, status: 200, json: async () => ({ job_id: "j-txt" }) };
};
(async () => {
  T.S.items = []; T.S.strokes = [];
  T.S.prompt = "Replace sky with sunset";
  T.S.maskStrokes = [{ mask: true, size: 24, pts: [[0, 0], [10, 10]] }];
  await T.generate();
  out.blockedMaskWithoutBase = fetchCalls.length === 0;
  T.S.maskStrokes = [];
  await T.generate();
  out.allowedPlainTxt2Img = fetchCalls.length === 1 && fetchCalls[0].body.image === null && !fetchCalls[0].body.mask;
  console.log(JSON.stringify(out));
})();
"""
    js_file = self.tmp / "draw_instrumented.js"
    harness_file = self.tmp / "draw_harness.js"
    js_file.write_text(instrumented, encoding="utf-8")
    harness_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run([node, str(harness_file), str(js_file)], capture_output=True, text=True, timeout=15)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    data = json.loads(proc.stdout.strip())
    self.assertTrue(data["sameDims"], data)
    # Base image is pure original blue everywhere (ZERO amber hatch leakage on masked right half!)
    self.assertEqual(data["baseLeft"], [34, 102, 204, 255])
    self.assertEqual(data["baseRight"], [34, 102, 204, 255])
    # Mask is black on unmasked left half and white on masked right half
    self.assertEqual(data["maskLeft"], [0, 0, 0, 255])
    self.assertEqual(data["maskRight"], [255, 255, 255, 255])
    # Async loadLayeredResult did not clobber edits made mid-load
    self.assertTrue(data["keptOriginalItem"], data)
    self.assertTrue(data["keptNewStroke"], data)
    # Active mask without visible base content blocked; ordinary txt2img allowed
    self.assertTrue(data["blockedMaskWithoutBase"], data)
    self.assertTrue(data["allowedPlainTxt2Img"], data)

  def test_every_vision_tip_key_has_preview_art(self) -> None:
    # Every data-vtip key referenced on a button must exist in VISION_TIPS with inline SVG art,
    # and no temporary A/B/C prototype switcher scaffolding may remain in PAGE.
    import re
    self.assertNotIn("setVariant", draw.PAGE)
    self.assertNotIn("varswitch", draw.PAGE)
    m = re.search(r"const VISION_TIPS\s*=\s*\{(.*?)\n  \};", draw.PAGE, re.S)
    self.assertIsNotNone(m, "VISION_TIPS dictionary missing from draw.PAGE")
    defined = set(re.findall(r"^\s{4}([a-z0-9]+):\s*\{", m.group(1), re.M))
    expected = {"cutout", "layers", "svg", "upscale2k", "upscale4k", "mask", "export"}
    self.assertEqual(defined, expected)
    for key in expected:
      entry = re.search(rf"^\s{{4}}{key}:\s*\{{(.*?)^\s{{4}}\}}", m.group(1), re.M | re.S)
      self.assertIsNotNone(entry, f"missing VISION_TIPS.{key}")
      self.assertIn("<svg", entry.group(1), f"VISION_TIPS.{key} missing SVG preview art")


if __name__ == "__main__":
  unittest.main()
