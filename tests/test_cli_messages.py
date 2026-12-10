"""CLI errors and validation that say what happened and what to do (issue #95, CLI rows)."""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from genimg import cli, metadata, registry
from genimg.auth import google as ag
from genimg.auth import resolve
from genimg.auth.base import AuthInfo

_READY = AuthInfo("direct", "env", "-", "KEY", True)
_FOX = Path(__file__).resolve().parents[1] / "docs" / "assets" / "fox-1.webp"


def _plain(text: str) -> str:
  """Without ANSI styling: CI (GITHUB_ACTIONS) makes typer's help and usage errors colour."""
  return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _flat(text: str) -> str:
  return " ".join(_plain(text).split())


def _dry_run(*args: str, cfg: dict | None = None, auth: AuthInfo = _READY):
  with patch.object(cli.config, "load", return_value=cfg or {}), \
       patch.object(cli.auth_resolve, "info", return_value=auth), \
       patch.object(cli.discovery, "get_or_probe") as probe:
    result = CliRunner().invoke(cli._app, [*args, "--dry-run"])
  return result, probe


class RegistryNameTests(unittest.TestCase):
  def test_aliases_and_registered_ids_match_whatever_the_case(self) -> None:
    for name in ("OAI:GI2", "oai:GPT-IMAGE-2", "GPT-IMAGE-2", "  oai:gi2 "):
      with self.subTest(name=name):
        self.assertEqual(registry.resolve(name)[0], "oai:gpt-image-2")

  def test_suggestions_by_bare_alias_id_prefix_and_spelling(self) -> None:
    cases = {"nb2": "gdm:nb2", "GI2": "oai:gi2", "gpt-image-2.5": "oai:gi2.5",
             "gpt-image2": "oai:gi2", "gdm:nb-lite": "gdm:nb2-lite", "zzz": None}
    self.assertEqual({name: registry.suggest(name) for name in cases}, cases)

  def test_registered_names_and_passthrough_ids_are_told_apart(self) -> None:
    cases = {"gdm:nb2": True, "OAI:GI2": True, "gpt-image-2": True, "gpt-image-2.5": False,
             "gemini-9-image": False}
    self.assertEqual({name: registry.is_registered(name) for name in cases}, cases)


class UnknownModelTests(unittest.TestCase):
  def test_unknown_model_fails_offline_with_the_nearest_alias(self) -> None:
    result, probe = _dry_run("a fox", "-m", "nb2")

    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(result.stdout, "")
    self.assertEqual(_flat(result.stderr), _flat(
      f"error: unknown model 'nb2'. Did you mean gdm:nb2? Known aliases: {', '.join(registry.short_aliases())}. "
      "A full provider model id (gpt-image-*, gemini-*-image or gemini-nano-banana-*) is sent as-is."))
    probe.assert_not_called()

  def test_passthrough_id_runs_with_a_note_naming_the_nearest_alias(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gpt-image-2.5")

    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(_flat(result.stderr),
                     "note gpt-image-2.5 is not in genimg's registry; sent as-is (did you mean oai:gi2.5?)")

  def test_registered_model_has_no_note(self) -> None:
    result, _ = _dry_run("a fox", "-m", "oai:gi2")
    self.assertEqual((result.exit_code, result.stderr), (0, ""), result.output)


class SetDefaultTests(unittest.TestCase):
  def _set_default(self, *args: str):
    with tempfile.TemporaryDirectory() as td:
      path = Path(td) / "config.toml"
      with patch.object(cli.config, "CONFIG_PATH", path):
        result = CliRunner().invoke(cli._app, ["models", "set-default", *args])
      saved = path.read_text() if path.exists() else None
    return result, saved

  def test_passthrough_id_needs_force(self) -> None:
    result, saved = self._set_default("gpt-image-9")

    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(_flat(result.stderr), "error: gpt-image-9 is not in genimg's registry (did you mean oai:gi2?). "
                                           "Pass --force to save it anyway; it will be sent to the provider as-is.")
    self.assertIsNone(saved)

  def test_force_saves_a_passthrough_id(self) -> None:
    result, saved = self._set_default("gpt-image-9", "--force")
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(saved, 'default_model = "gpt-image-9"\n')

  def test_a_registry_alias_needs_no_force(self) -> None:
    result, saved = self._set_default("OAI:GI2")
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(saved, 'default_model = "oai:gpt-image-2"\n')


class HelpAndUsageTests(unittest.TestCase):
  def test_a_parser_error_names_genimg_not_the_hidden_command(self) -> None:
    result = CliRunner().invoke(cli._app, ["a fox", "-m", "gdm:nb2", "-n", "0"])

    self.assertEqual(result.exit_code, 2)
    self.assertEqual(_plain(result.stderr).splitlines()[:2],
                     ['Usage: genimg "PROMPT" [REF_PATHS...] [OPTIONS]', "Try 'genimg -h' for help."])

  def test_bare_genimg_prints_help_and_succeeds(self) -> None:
    result = CliRunner().invoke(cli._app, [])
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertIn('Usage: genimg "PROMPT" [REF_PATHS...] [OPTIONS] | COMMAND [ARGS]...', _flat(result.stdout))

  def test_root_help_has_one_usage_line_and_explains_ref_paths(self) -> None:
    result = CliRunner().invoke(cli._app, ["--help"])
    out = _flat(result.stdout)
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(out.count("Usage:"), 1)
    self.assertIn("REF_PATHS are reference images after the prompt", out)
    self.assertNotIn("Subcommands:", out)


class CaseInsensitiveOptionTests(unittest.TestCase):
  def test_resolution_quality_mode_and_thinking_ignore_case(self) -> None:
    for args, shown in (
      (("-m", "gdm:nb2", "-r", "2k", "--thinking", "HIGH"), "r=2K"),
      (("-m", "oai:gi2", "-q", "HIGH"), "q=high"),
      (("-m", "gdm:nb2", "-n", "2", "--mode", "Batch"), "mode=batch"),
    ):
      with self.subTest(args=args):
        result, _ = _dry_run("a fox", *args)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(shown, result.stdout)

  def test_a_saved_lowercase_resolution_default_applies(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", cfg={"default_resolution": "2k"})
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertIn("r=2K (default)", result.stdout)

  def test_resolution_choices_are_listed_smallest_first(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-r", "3k")
    self.assertEqual(_flat(result.stderr),
                     "error: --resolution must be one of ['512', '1K', '2K', '4K', '8K'], got '3K'")


class InputPathTests(unittest.TestCase):
  def test_folders_and_non_images_are_refused_before_any_call(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      page = Path(td) / "grid.html"
      page.write_text("<html></html>")
      cases = {
        ("-i", td): f"error: input is not a file: {td}. Pass image files, not folders.",
        ("-i", str(page)): f"error: input is not an image: {page} "
                           "(images are .bmp, .gif, .heic, .heif, .jpeg, .jpg, .png, .tif, .tiff, .webp).",
        (td,): f"error: input is not a file: {td}. Pass image files, not folders.",
      }
      for args, expected in cases.items():
        with self.subTest(args=args):
          result, _ = _dry_run("a fox", "-m", "gdm:nb2", *args)
          self.assertEqual(result.exit_code, 1, result.output)
          self.assertEqual(_flat(result.stderr), expected)

  def test_an_image_input_and_reference_pass(self) -> None:
    result, _ = _dry_run("a fox", str(_FOX), "-i", str(_FOX), "-m", "gdm:nb2")
    self.assertEqual(result.exit_code, 0, result.output)

  def test_an_unquoted_prompt_gets_a_quoting_hint(self) -> None:
    result, _ = _dry_run("a", "fox", "in", "the", "snow", "-m", "gdm:nb2")
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(_flat(result.stderr), 'error: input not found: fox. Did you forget to quote the prompt? '
                                           'genimg "a fox in the snow" -m …')

  def test_a_missing_image_file_gets_no_quoting_hint(self) -> None:
    result, _ = _dry_run("a fox", "missing.png", "-m", "gdm:nb2")
    self.assertEqual(_flat(result.stderr), "error: input not found: missing.png.")


class FlagWordingTests(unittest.TestCase):
  def test_an_unsupported_flag_says_drop_it_not_ignored(self) -> None:
    cases = {
      ("-m", "gdm:nb2", "-q", "high"):
        "error: --quality is not supported on provider 'google'; drop the flag, or use an OpenAI model (-m oai:gi2).",
      ("-m", "oai:gi2", "--region", "us-central1"):
        "error: --region/--project are not supported on provider 'openai'; drop the flag.",
      ("-m", "gdm:nb2", "--auth", "azure"):
        "error: --auth is not supported on provider 'google'; drop the flag.",
      ("-m", "codex:image", "--mode", "batch", "-n", "2"):
        "error: codex:image does not support --mode batch; Codex subscription sends one request per image. Drop --mode.",
      ("-m", "codex:image", "-r", "1K"):
        "error: codex:image does not support --resolution; Codex subscription selects the image size. Drop the flag.",
    }
    for args, expected in cases.items():
      with self.subTest(args=args):
        result, _ = _dry_run("a fox", *args)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(_flat(result.stderr), expected)

  def test_auth_flag_that_disagrees_with_the_profile_fails(self) -> None:
    cfg = {"profiles": {"openai": {"provider": "openai", "auth": "azure", "endpoint": "https://x.openai.azure.com"}}}
    with patch.object(cli.config, "load", return_value=cfg):
      result = CliRunner().invoke(cli._app, ["a fox", "-m", "oai:gi2", "--profile", "openai", "--auth", "direct",
                                             "--dry-run"])
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(_flat(result.stderr), "error: --auth direct conflicts with profile 'openai' (auth = 'azure'). "
                                           "Drop --auth, or pick a profile with auth = 'direct'.")


class DryRunPlanTests(unittest.TestCase):
  def test_dry_run_creates_no_folders(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      home = Path(td) / ".genimg"
      with patch.object(metadata, "GEN_DIR", home / "generations"), \
           patch.object(metadata, "GRID_DIR", home / "grids"):
        result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-n", "2", "-g")
      self.assertEqual(result.exit_code, 0, result.output)
      self.assertFalse(home.exists())

  def test_gemini_plan_shows_its_size_tier_region_and_project(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-a", "16:9", "--region", "us-central1", "--project", "my-proj")
    params = next(line for line in result.stdout.splitlines() if "params" in line)
    self.assertEqual(_flat(params), "params n=1 r=1K (provider default) a=16:9 region=us-central1 project=my-proj")

  def test_adc_plan_shows_no_project_it_cannot_know_without_gcloud(self) -> None:
    adc = AuthInfo("vertex_adc", "env", "proj-from-sa-json", "gcloud ADC", True)
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-r", "2K", auth=adc)
    params = next(line for line in result.stdout.splitlines() if "params" in line)
    self.assertEqual(_flat(params), "params n=1 r=2K region=global (default)")

  def test_json_plan_carries_the_same_region_and_project(self) -> None:
    import json
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "--region", "us-central1", "--project", "my-proj", "--json")
    plan = json.loads(result.stdout)
    self.assertEqual((plan["region"], plan["project"]), ("us-central1", "my-proj"))

  def test_vertex_plan_shows_the_profile_project_and_registry_region(self) -> None:
    vertex = AuthInfo("vertex", "env", "proj-from-sa", "GOOGLE_APPLICATION_CREDENTIALS", True)
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-r", "2K", auth=vertex)
    params = next(line for line in result.stdout.splitlines() if "params" in line)
    self.assertEqual(_flat(params), "params n=1 r=2K region=global (default) project=proj-from-sa")

  def test_grid_with_one_image_warns_that_it_is_ignored(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-g")
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(_flat(result.stderr), "warning: --grid needs -n 2 or more; ignored.")

  def test_surplus_deltas_are_named(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "-n", "2", "--deltas", "a, b, c, d")
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(_flat(result.stderr),
                     "warning: -n 2 uses 1 of your 4 deltas; not used: b, c, d. Raise -n to use them.")

  def test_deltas_without_n_names_the_flag_you_passed(self) -> None:
    result, _ = _dry_run("a fox", "-m", "gdm:nb2", "--deltas", "a, b")
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(_flat(result.stderr), "error: --deltas needs -n 2 or more: take #1 keeps the base prompt "
                                           'and each later take gets the next delta. Try -n 4 --deltas "…".')


class RealRunTests(unittest.TestCase):
  def test_a_real_run_creates_the_output_folder_before_the_provider_writes(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      gen_dir = Path(td) / "generations"
      seen = []

      def fake_generate(req, **kwargs):
        seen.append(req.output.parent.is_dir())
        raise RuntimeError("stop after the check")

      with patch.object(cli.config, "load", return_value={}), \
           patch.object(cli.auth_resolve, "info", return_value=_READY), \
           patch.object(metadata, "GEN_DIR", gen_dir), \
           patch.object(cli, "run_generate", side_effect=fake_generate):
        result = CliRunner().invoke(cli._app, ["a fox", "-m", "gdm:nb2", "-n", "2", "--mode", "batch"])

    self.assertEqual(result.exit_code, 2, result.output)
    self.assertEqual(seen, [True])

  def test_an_output_folder_that_cannot_be_made_is_a_clean_error(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      blocker = Path(td) / "file"
      blocker.write_text("not a folder")
      with patch.object(cli.config, "load", return_value={}), \
           patch.object(cli.auth_resolve, "info", return_value=_READY), \
           patch.object(cli, "run_generate") as run_generate:
        result = CliRunner().invoke(cli._app, ["a fox", "-m", "gdm:nb2", "-o", str(blocker / "fox.png")])

    self.assertEqual(result.exit_code, 2, result.output)
    self.assertIsInstance(result.exception, SystemExit)
    self.assertTrue(result.stderr.startswith("error (FileExistsError)"), result.stderr)
    run_generate.assert_not_called()

  def test_project_flag_reaches_the_gemini_client(self) -> None:
    from genimg import generate
    from genimg.interfaces import GenerateRequest
    calls = []

    def fake_client(**kwargs):
      calls.append(kwargs["project"])
      raise RuntimeError("stop before any request")

    req = GenerateRequest(prompt="a fox", output=Path("fox.png"), model="gdm:nb2", project="proj-b")
    with patch("genimg.providers.google.get_client", side_effect=fake_client), \
         self.assertRaisesRegex(RuntimeError, "stop before any request"):
      generate.generate(req)
    self.assertEqual(calls, ["proj-b"])


class DrawCommandTests(unittest.TestCase):
  def _draw(self, *args: str):
    with patch.object(cli.config, "load", return_value={}), \
         patch.object(cli.config, "get_default_model", return_value=None), \
         patch("genimg.draw.serve") as serve:
      result = CliRunner().invoke(cli._app, ["draw", "--no-open", *args])
    return result, serve

  def test_an_unknown_model_is_an_error(self) -> None:
    result, serve = self._draw("-m", "nosuch")
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertTrue(_flat(result.stderr).startswith("error: unknown model 'nosuch'."), result.stderr)
    serve.assert_not_called()

  def test_a_valid_model_outside_the_studio_falls_back_with_a_warning(self) -> None:
    result, serve = self._draw("-m", "gpt-image-9")  # a passthrough id: valid, but not a studio model
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(_flat(result.stderr), "gpt-image-9 is not one of the studio's image-editing models "
                                           "(`genimg draw` lists them in its model picker); starting with gdm:nb2.")
    self.assertEqual(serve.call_args.kwargs["model"], "gdm:nb2")

  def test_a_missing_path_is_reported(self) -> None:
    result, serve = self._draw("/nonexistent-folder")
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(_flat(result.stderr), "error: not found: /nonexistent-folder")
    serve.assert_not_called()


class GoogleCredentialHintTests(unittest.TestCase):
  def setUp(self) -> None:
    env = patch.dict(os.environ, {}, clear=False)
    env.start()
    self.addCleanup(env.stop)
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "CLAUDE_GCP_CRED"):
      os.environ.pop(var, None)

  def test_hints_name_only_public_env_vars(self) -> None:
    with patch.object(ag, "adc_token_present", return_value=False):
      info = resolve.info("google", cfg={})
    self.assertEqual(info.hint, "No google auth detected. Run `genimg setup` or set "
                                "GEMINI_API_KEY / GOOGLE_API_KEY / GOOGLE_APPLICATION_CREDENTIALS.")

  def test_adc_hides_the_legacy_credential_variable_while_building_its_client(self) -> None:
    os.environ["CLAUDE_GCP_CRED"] = "/tmp/sa.json"
    seen = []

    def fake_genai_client(**kwargs):
      seen.append((os.environ.get("CLAUDE_GCP_CRED"), kwargs["project"]))

    with patch.object(ag, "adc_token_present", return_value=True), \
         patch.object(ag.genai, "Client", side_effect=fake_genai_client):
      ag.GoogleVertexADC({"project": "gcloud-project"}).client()
    self.assertEqual(seen, [(None, "gcloud-project")])
    self.assertEqual(os.environ["CLAUDE_GCP_CRED"], "/tmp/sa.json")

  def test_the_legacy_credential_variable_is_still_read(self) -> None:
    os.environ["CLAUDE_GCP_CRED"] = "/tmp/sa.json"
    with patch.object(ag, "adc_token_present", return_value=False):
      profile = resolve.resolve("google", cfg={})
    self.assertEqual((profile.mode, profile.present_env_var()), ("vertex", "CLAUDE_GCP_CRED"))


if __name__ == "__main__":
  unittest.main()
