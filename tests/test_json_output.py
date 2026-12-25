"""Machine-readable output: --json forms print only JSON on stdout; errors go to stderr."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from genimg import cli, history, metadata
from genimg.auth.base import AuthInfo
from genimg.interfaces import GenerateResult, ProbeResult

_READY_OPENAI = AuthInfo("direct", "env", "-", "OPENAI_API_KEY", True)
_UNSET_OPENAI = AuthInfo("unset", "-", "-", "-", False, hint="No openai auth detected.")


class GenerateJsonTests(unittest.TestCase):
  def _invoke(self, args: list[str], auth: AuthInfo = _READY_OPENAI, **patches):
    with patch.object(cli.config, "load", return_value={}), \
         patch.object(cli.auth_resolve, "info", return_value=auth), \
         patch.object(metadata, "make_id", return_value="gen-1"):
      return CliRunner().invoke(cli._app, args)

  def test_dry_run_prints_the_plan_as_the_only_stdout(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      out = Path(td) / "fox.png"
      result = self._invoke(["a fox", "-m", "oai:gi2", "-n", "2", "--deltas", "ink",
                             "-q", "low", "-o", str(out), "--dry-run", "--json"])

    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(json.loads(result.stdout), {
      "dry_run": True, "id": "gen-1",
      "model": {"alias": "oai:gpt-image-2", "model_id": "gpt-image-2", "provider": "openai",
                "registered": True, "suggestion": None},
      "auth": {"mode": "direct", "profile": None, "ready": True, "hint": None},
      "prompt": "a fox", "name": None, "input": None, "refs": [],
      "n": 2, "mode": "parallel", "diverse": True, "deltas": [None, "ink"],
      "quality": "low", "resolution": None, "aspect_ratio": None, "thinking": None, "thoughts": False,
      "size": "1024x1024", "region": None, "project": None,
      "billing": "api", "estimated_cost_usd": 2 * 0.00588,
      "outputs": [str(out.with_name("fox_1.png")), str(out.with_name("fox_2.png"))],
      "grid": None,
    })
    self.assertEqual(result.stderr, "")

  def test_dry_run_with_auth_not_ready_exits_1_and_says_why_on_stderr(self) -> None:
    result = self._invoke(["a fox", "-m", "oai:gi2", "--dry-run", "--json"], auth=_UNSET_OPENAI)

    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(json.loads(result.stdout)["auth"],
                     {"mode": "unset", "profile": None, "ready": False, "hint": "No openai auth detected."})
    self.assertEqual(" ".join(result.stderr.split()), "auth ✗ No openai auth detected.")

  def test_success_prints_the_written_paths_as_the_only_stdout(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      out = root / "fox.png"

      def fake_generate(*args, **kwargs) -> GenerateResult:
        out.write_bytes(b"png")
        print("[genimg/google] model said: here is your fox")  # providers print diagnostics
        return GenerateResult(paths=[out], model_used="gpt-image-2")

      with patch.object(metadata, "META_DIR", root / "metadata"), \
           patch.object(cli, "run_generate", side_effect=fake_generate):
        result = self._invoke(["a fox", "-m", "oai:gi2", "-o", str(out), "--json"])

    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(json.loads(result.stdout), {
      "id": "gen-1", "paths": [str(out)], "grid": None,
      "metadata": str(root / "metadata" / "gen-1.json"),
      "billing": "api", "cost_usd": 0.0527, "cost_is_estimate": True, "errors": [],
    })
    self.assertIn("model said: here is your fox", result.stderr)

  def test_an_unknown_model_prints_nothing_on_stdout(self) -> None:
    with patch.object(cli, "_list_models") as list_models:
      result = self._invoke(["a fox", "-m", "nosuch", "--dry-run", "--json"])

    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(result.stdout, "")
    self.assertIn("unknown model 'nosuch'", result.stderr)
    list_models.assert_not_called()

  def test_a_rejected_flag_prints_nothing_on_stdout(self) -> None:
    result = self._invoke(["a fox", "-m", "gdm:nb2", "--auth", "azure", "--dry-run", "--json"])

    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(result.stdout, "")
    self.assertIn("--auth is not supported on provider 'google'", result.stderr)


class ModelsJsonTests(unittest.TestCase):
  def _rows(self) -> dict[str, dict]:
    probes = {alias: ProbeResult(model=spec.model_id, status="listed")
              for alias, spec in cli.registry.all_canonical().items()}
    with patch.object(cli.config, "load", return_value={"default_model": "gdm:nb2-lite"}), \
         patch.object(cli.discovery, "get_or_probe", return_value=(probes, 0.0)):
      result = CliRunner().invoke(cli._app, ["models", "--json"])
    self.assertEqual(result.exit_code, 0, result.output)
    return {row["alias"]: row for row in json.loads(result.stdout)}

  def test_a_gemini_row_lists_its_aliases_options_and_prices(self) -> None:
    self.assertEqual(self._rows()["gdm:nb2-lite"], {
      "alias": "gdm:nb2-lite", "aliases": ["gdm:nano-banana-2-lite"],
      "model_id": "gemini-3.1-flash-lite-image", "provider": "google", "region": "global",
      "status": "listed", "detail": "", "is_default": True,
      "resolutions": ["1K"],
      "aspect_ratios": ["1:8", "1:4", "9:16", "2:3", "3:4", "4:5", "1:1", "5:4", "4:3", "3:2",
                        "16:9", "21:9", "4:1", "8:1"],
      "sizes": [], "qualities": [], "thinking_levels": ["minimal", "high"],
      "batch": True, "max_inputs": None, "billing": "api",
      "unit_price_usd": [{"quality": None, "resolution": "1K", "usd": 0.034}],
    })

  def test_an_openai_row_lists_its_pixel_sizes_and_a_price_per_quality(self) -> None:
    self.assertEqual(self._rows()["oai:gpt-image-1"], {
      "alias": "oai:gpt-image-1", "aliases": ["oai:gi1"],
      "model_id": "gpt-image-1", "provider": "openai", "region": None,
      "status": "listed", "detail": "", "is_default": False,
      "resolutions": ["1K"], "aspect_ratios": ["1:1"],
      "sizes": [{"resolution": "1K", "aspect_ratio": "1:1", "pixels": "1024x1024"}],
      "qualities": ["low", "medium", "high", "auto"], "thinking_levels": [],
      "batch": False, "max_inputs": 16, "billing": "api",
      "unit_price_usd": [{"quality": "low", "resolution": "1K", "usd": 0.011},
                         {"quality": "medium", "resolution": "1K", "usd": 0.042},
                         {"quality": "high", "resolution": "1K", "usd": 0.167},
                         {"quality": "auto", "resolution": "1K", "usd": 0.042}],
    })

  def test_the_subscription_row_has_no_price(self) -> None:
    row = self._rows()["codex:image"]
    self.assertEqual((row["billing"], row["unit_price_usd"], row["resolutions"], row["qualities"]),
                     ("subscription", [], [], []))


class AuthJsonTests(unittest.TestCase):
  def test_counts_follow_the_registry_and_codex_reports_runtime_selection(self) -> None:
    cache = {"timestamp": 0, "probes": {
      "gdm:nb2": {"model": "gemini-3.1-flash-image", "status": "listed"},
      "gdm:nbp": {"model": "gemini-3-pro-image", "status": "missing"},
      "gdm:nb": {"model": "gemini-removed-image", "status": "listed"},  # alias no longer registered
      "oai:gpt-image-2": {"model": "gpt-image-2", "status": "listed"},
      "codex:image": {"model": "codex:image", "status": "ready"},
    }}
    infos = {"google": AuthInfo("direct", "env", "-", "GEMINI_API_KEY", True),
             "openai": _READY_OPENAI,
             "codex": AuthInfo("login", "codex", "-", "ChatGPT", True),
             "antigravity": AuthInfo("subscription", "agy", "-", "Google", True),
             "server": AuthInfo("unset", "-", "-", "-", False, hint="Configure a server profile.")}
    with patch.object(cli.discovery, "load_fresh_cache", return_value=cache), \
         patch.object(cli.auth_resolve, "all_info", return_value=infos):
      result = CliRunner().invoke(cli._app, ["auth", "--json"])

    self.assertEqual(result.exit_code, 0, result.output)
    counts = {name: (row["runtime_selected"], row["models_listed"], row["models_total"])
              for name, row in json.loads(result.stdout).items()}
    self.assertEqual(counts, {"google": (False, 1, 2), "openai": (False, 1, 1),
                              "codex": (True, None, None),
                              "antigravity": (True, None, None), "server": (False, None, None)})


class HistoryJsonTests(unittest.TestCase):
  MANIFEST = {"assertions": [{"label": "c2pa.actions", "data": {"actions": []}}]}

  def _history(self, *flags: str) -> list[dict]:
    with tempfile.TemporaryDirectory() as td:
      meta_dir = Path(td)
      (meta_dir / "20261201_120000_abcdef.json").write_text(json.dumps({
        "id": "20261201_120000_abcdef", "prompt": "a fox", "outputs": [{
          "path": "/tmp/fox.png",
          "provenance": {"status": "present", "active_manifest": "urn:1", "manifest": self.MANIFEST},
        }],
      }))
      with patch.object(metadata, "META_DIR", meta_dir):
        result = CliRunner().invoke(cli._app, ["history", "--json", *flags])
    self.assertEqual(result.exit_code, 0, result.output)
    return json.loads(result.stdout)

  def test_json_leaves_out_the_c2pa_manifest(self) -> None:
    self.assertEqual(self._history()[0]["outputs"],
                     [{"path": str(Path("/tmp/fox.png").resolve()),
                       "provenance": {"status": "present", "active_manifest": "urn:1"}}])

  def test_full_keeps_the_c2pa_manifest(self) -> None:
    self.assertEqual(self._history("--full")[0]["outputs"][0]["provenance"]["manifest"], self.MANIFEST)

  def test_entries_without_provenance_pass_through_unchanged(self) -> None:
    entry = {"id": "x", "outputs": ["/tmp/legacy.png", {"path": "/tmp/a.png"}]}
    self.assertEqual(history.without_manifests(entry), entry)


class ErrorsGoToStderrTests(unittest.TestCase):
  def test_without_json_the_plan_is_on_stdout_and_the_auth_failure_on_stderr(self) -> None:
    with patch.object(cli.config, "load", return_value={}), \
         patch.object(cli.auth_resolve, "info", return_value=_UNSET_OPENAI), \
         patch.object(metadata, "make_id", return_value="gen-1"), \
         tempfile.TemporaryDirectory() as td:
      out = Path(td) / "fox.png"
      result = CliRunner().invoke(cli._app, ["a fox", "-m", "oai:gi2", "-q", "high", "-o", str(out), "--dry-run"])

    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual([" ".join(line.split()) for line in result.stdout.splitlines()], [
      "genimg openai/unset oai:gpt-image-2 → gpt-image-2",
      'prompt "a fox"',
      "params n=1 q=high → 1024x1024",
      "cost $0.2107 (estimate) id=gen-1",
      f"output {cli._short_path(out)}",
      "dry-run: no API call made.",
    ])
    self.assertEqual([" ".join(line.split()) for line in result.stderr.splitlines()], [
      "heads-up: -q high on gpt-image-2 is 30-90s/image. Try -q medium or -q low for speed.",
      "auth ✗ No openai auth detected.",
    ])

  def test_without_json_provider_diagnostics_go_to_stderr(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      out = Path(td) / "fox.png"

      def fake_generate(*args, **kwargs) -> GenerateResult:
        out.write_bytes(b"png")
        print("[genimg/google] rate-limited, retrying in 2s (1/5)")
        return GenerateResult(paths=[out], model_used="gpt-image-2")

      with patch.object(cli.config, "load", return_value={}), \
           patch.object(cli.auth_resolve, "info", return_value=_READY_OPENAI), \
           patch.object(metadata, "META_DIR", Path(td) / "metadata"), \
           patch.object(cli, "run_generate", side_effect=fake_generate):
        result = CliRunner().invoke(cli._app, ["a fox", "-m", "oai:gi2", "-o", str(out)])

    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(result.stderr.strip(), "[genimg/google] rate-limited, retrying in 2s (1/5)")
    self.assertIn("wrote", result.stdout)
    self.assertNotIn("rate-limited", result.stdout)

  # A real process: a corrupt config.toml is reported by the top-level handler.

  def test_a_corrupt_config_leaves_stdout_empty_for_json_commands(self) -> None:
    with tempfile.TemporaryDirectory() as home:
      config_dir = Path(home) / ".config" / "genimg"
      config_dir.mkdir(parents=True)
      (config_dir / "config.toml").write_text('default_model = "gdm:nb2\n')
      env = {k: v for k, v in os.environ.items() if k not in ("GENIMG_HOME", "GENIMG_CONFIG_HOME")}
      env["HOME"] = env["PATH"] = home  # no Codex or Antigravity CLI to ask
      for args in (["auth", "--json"], ["models", "--json"]):
        with self.subTest(args=args):
          result = subprocess.run([sys.executable, "-m", "genimg", *args], env=env, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL, timeout=60)
          self.assertEqual(result.returncode, 1, result.stderr)
          self.assertEqual(result.stdout, "")
          self.assertIn("config.toml is not valid TOML", result.stderr)


if __name__ == "__main__":
  unittest.main()
