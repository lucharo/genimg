from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from genimg import cli, metadata
from genimg.auth.base import AuthInfo
from genimg.interfaces import GenerateResult, ProbeResult


class ModelDefaultTests(unittest.TestCase):
  def test_retired_default_explains_recovery_without_changing_config(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      config_path = Path(td) / "config.toml"
      saved = 'default_model = "gdm:imagen4"\ndefault_quality = "high"\n'
      config_path.write_text(saved)
      with patch.object(cli.config, "CONFIG_PATH", config_path):
        result = CliRunner().invoke(cli._app, ["models", "get-default"])

      self.assertEqual(result.exit_code, 1)
      self.assertNotIsInstance(result.exception, ValueError)
      output = " ".join(result.output.split())
      self.assertIn("Imagen 4 was retired", output)
      self.assertIn("genimg models set-default gdm:nb2", output)
      self.assertIn("genimg models clear-default", output)
      self.assertEqual(config_path.read_text(), saved)


class GenerationMetadataTests(unittest.TestCase):
  def test_grid_failure_keeps_image_metadata(self) -> None:
    runner = CliRunner()

    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      out_path = root / "image.png"
      meta_dir = root / "metadata"
      grid_dir = root / "grids"

      def fake_generate(*args, **kwargs) -> GenerateResult:
        paths = [out_path.with_name("image_1.png"), out_path.with_name("image_2.png")]
        for path in paths:
          path.write_bytes(b"png")
        return GenerateResult(paths=paths, model_used="gpt-image-2")

      with (
        patch.object(cli.config, "load", return_value={}),  # isolate from the dev's real saved defaults
        patch.object(metadata, "META_DIR", meta_dir),
        patch.object(metadata, "GRID_DIR", grid_dir),
        patch.object(metadata, "make_id", return_value="test-gen"),
        patch.object(cli, "run_generate", side_effect=fake_generate),
        patch.object(cli.grid_module, "render", side_effect=RuntimeError("grid failed")),
      ):
        result = runner.invoke(cli._app, ["prompt", "-m", "oai:gi2", "-n", "2", "-g", "-o", str(out_path)])

      self.assertNotEqual(result.exit_code, 0)
      meta_path = meta_dir / "test-gen.json"
      self.assertTrue(meta_path.exists())
      payload = json.loads(meta_path.read_text())
      self.assertEqual([Path(item["path"]).name for item in payload["outputs"]], ["image_1.png", "image_2.png"])
      self.assertNotIn("grid", payload)

  def test_generation_name_is_trimmed_and_saved(self) -> None:
    runner = CliRunner()

    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      out_path = root / "image.png"
      meta_dir = root / "metadata"

      def fake_generate(*args, **kwargs) -> GenerateResult:
        out_path.write_bytes(b"png")
        return GenerateResult(paths=[out_path], model_used="gpt-image-2")

      with (
        patch.object(cli.config, "load", return_value={}),
        patch.object(metadata, "META_DIR", meta_dir),
        patch.object(metadata, "make_id", return_value="test-gen"),
        patch.object(cli, "run_generate", side_effect=fake_generate),
      ):
        result = runner.invoke(cli._app, [
          "prompt", "-m", "oai:gi2", "--name", "  deep-between  ", "-o", str(out_path),
        ])

      self.assertEqual(result.exit_code, 0, result.output)
      payload = json.loads((meta_dir / "test-gen.json").read_text())
      self.assertEqual(payload["name"], "deep-between")
      self.assertIn("deep-between", result.output)

  def test_blank_generation_name_is_unset(self) -> None:
    runner = CliRunner()
    with (
      patch.object(cli.config, "load", return_value={}),
      patch.object(cli.auth_resolve, "info", return_value=AuthInfo("direct", "env", "-", "OPENAI_API_KEY", True)),
    ):
      result = runner.invoke(cli._app, [
        "prompt", "-m", "oai:gi2", "--name", "   ", "--dry-run",
      ])
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertNotIn("name      ", result.output)

  def test_multiline_generation_name_is_rejected(self) -> None:
    runner = CliRunner()
    with patch.object(cli.config, "load", return_value={}):
      result = runner.invoke(cli._app, [
        "prompt", "-m", "oai:gi2", "--name", "one\ntwo", "--dry-run",
      ])
    self.assertEqual(result.exit_code, 1)
    self.assertIn("--name must be one line", result.output)


if __name__ == "__main__":
  unittest.main()


class ProfileFlagTests(unittest.TestCase):
  def test_unknown_profile_fails_before_dry_run_banner(self) -> None:
    with patch.object(cli.config, "load", return_value={"profiles": {"work": {"provider": "openai", "auth": "direct"}}}):
      result = CliRunner().invoke(cli._app, ["prompt", "-m", "oai:gi2", "--profile", "nope", "--dry-run"])
    self.assertEqual(result.exit_code, 1, result.output)
    output = " ".join(result.output.split())
    self.assertIn("no profile 'nope'", output)
    self.assertIn("Known: work", output)
    self.assertNotIn("genimg openai", output)

  def test_named_profile_shows_in_banner(self) -> None:
    cfg = {"profiles": {"work": {"provider": "openai", "auth": "azure", "endpoint": "https://x.openai.azure.com"}}}
    with patch.object(cli.config, "load", return_value=cfg), \
         patch.dict("os.environ", {"AZURE_OPENAI_API_KEY": "k"}):
      result = CliRunner().invoke(cli._app, ["prompt", "-m", "oai:gi2", "--profile", "work", "--dry-run"])
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertIn("openai/azure@work", result.output)


class AuthFlagTests(unittest.TestCase):
  def test_auth_direct_forces_openai_api_key_mode(self) -> None:
    with patch.object(cli.config, "load", return_value={}), \
         patch.dict("os.environ", {"OPENAI_API_KEY": "k", "AZURE_OPENAI_ENDPOINT": "https://x.openai.azure.com"}):
      result = CliRunner().invoke(cli._app, ["prompt", "-m", "oai:gi2", "--auth", "direct", "--dry-run"])
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertIn("genimg openai/direct ", result.output)

  def test_auth_native_is_rejected(self) -> None:
    with patch.object(cli.config, "load", return_value={}), \
         patch.dict("os.environ", {"OPENAI_API_KEY": "k"}):
      result = CliRunner().invoke(cli._app, ["prompt", "-m", "oai:gi2", "--auth", "native", "--dry-run"])
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertIn("--auth must be one of azure, direct, got 'native'", " ".join(result.output.split()))


class ModelOptionDryRunTests(unittest.TestCase):
  """Drive the real `prompt --dry-run` path: alias resolution, capabilities and validation."""

  def _dry_run(self, *args: str) -> tuple[int, str]:
    with patch.object(cli.config, "load", return_value={}), \
         patch.object(cli.auth_resolve, "info", return_value=AuthInfo("direct", "env", "-", "OPENAI_API_KEY", True)):
      result = CliRunner().invoke(cli._app, ["prompt", *args, "--dry-run"])
    return result.exit_code, " ".join(result.output.split())

  def test_nb2_lite_accepts_both_thinking_levels(self) -> None:
    for level in ("minimal", "high"):
      exit_code, output = self._dry_run("-m", "gdm:nb2-lite", "--thinking", level)
      self.assertEqual(exit_code, 0, output)
      self.assertIn(f"thinking={level}", output)

  def test_nb3_takes_medium_thinking_and_8k(self) -> None:
    exit_code, output = self._dry_run("-m", "gdm:nb3", "--thinking", "medium", "-r", "8K")
    self.assertEqual(exit_code, 0, output)
    self.assertIn("thinking=medium", output)
    self.assertIn("r=8K", output)

  def test_medium_thinking_and_8k_rejected_where_unsupported(self) -> None:
    exit_code, output = self._dry_run("-m", "gdm:nb2", "--thinking", "medium")
    self.assertEqual(exit_code, 1, output)
    self.assertIn("must be one of ['minimal', 'high']", output)
    exit_code, output = self._dry_run("-m", "gdm:nb2.1", "-r", "8K")
    self.assertEqual(exit_code, 1, output)
    self.assertIn("supports image sizes: 1K, 2K, 4K", output)

  def test_gpt_image_1_family_rejects_sizes_beyond_the_1024_square(self) -> None:
    models = (("oai:gi1", "gpt-image-1"), ("oai:gi1-mini", "gpt-image-1-mini"),
              ("oai:gi1.5", "gpt-image-1.5"))
    for alias, model_id in models:
      for flags in (("-r", "2K"), ("-a", "4:3")):
        exit_code, output = self._dry_run("-m", alias, *flags)
        self.assertEqual(exit_code, 1, output)
        self.assertIn(f"{model_id} takes only 1K 1:1 (1024x1024)", output)
        self.assertNotIn("dry-run: no API call made", output)

  def test_gpt_image_1_default_size_is_the_1024_square(self) -> None:
    exit_code, output = self._dry_run("-m", "oai:gi1")
    self.assertEqual(exit_code, 0, output)
    self.assertIn("→ 1024x1024", output)


class CorruptConfigTests(unittest.TestCase):
  def test_corrupt_config_toml_is_reported_not_clobbered(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      config_path = Path(td) / "config.toml"
      config_path.write_text("default_model = ")
      with patch.object(cli.config, "CONFIG_PATH", config_path):
        result = CliRunner().invoke(cli._app, ["models", "set-default", "gdm:nb2"], catch_exceptions=True)
      self.assertIsInstance(result.exception, cli.config.ConfigError)
      self.assertEqual(config_path.read_text(), "default_model = ")


class StandaloneGridTests(unittest.TestCase):
  FOX = Path(__file__).resolve().parents[1] / "docs" / "assets" / "fox-1.webp"

  def test_a_directory_expands_to_the_images_inside_it(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      folder = Path(td) / "takes"
      folder.mkdir()
      for name in ("a.webp", "b.webp"):
        (folder / name).write_bytes(self.FOX.read_bytes())
      (folder / "notes.txt").write_text("not an image")
      out = Path(td) / "grid.html"
      result = CliRunner().invoke(cli._app, ["grid", str(folder), "--output", str(out)])

      self.assertEqual(result.exit_code, 0, result.output)
      self.assertIn("(2 images)", " ".join(result.output.split()))
      html = out.read_text()
      self.assertIn("a.webp", html)
      self.assertIn("b.webp", html)
      self.assertNotIn("notes.txt", html)

  def test_a_file_that_is_not_an_image_is_refused_cleanly(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      script = Path(td) / "mk.py"
      script.write_text("print('hi')\n")
      out = Path(td) / "grid.html"
      result = CliRunner().invoke(cli._app, ["grid", str(script), "--output", str(out)])

      self.assertEqual(result.exit_code, 1)
      self.assertIsInstance(result.exception, SystemExit)
      self.assertIn("not an image", result.output)
      self.assertFalse(out.exists())

  def test_an_image_name_on_bytes_that_are_not_an_image_is_refused(self) -> None:
    import io

    from PIL import Image
    png = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 80, 20)).save(png, format="PNG")
    truncated = png.getvalue()[: len(png.getvalue()) // 2]  # valid header, corrupt pixel data
    for content in (b"", b"not a png", truncated):
      with self.subTest(content=content), tempfile.TemporaryDirectory() as td:
        (Path(td) / "good.webp").write_bytes(self.FOX.read_bytes())
        bad = Path(td) / "bad.png"
        bad.write_bytes(content)
        out = Path(td) / "grid.html"
        result = CliRunner().invoke(cli._app, ["grid", td, "--output", str(out)])

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(" ".join(result.output.split()), f"error: not a readable image: {bad.resolve()}")
        self.assertFalse(out.exists())

  def test_a_directory_without_images_is_refused_cleanly(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      out = Path(td) / "grid.html"
      result = CliRunner().invoke(cli._app, ["grid", td, "--output", str(out)])

      self.assertEqual(result.exit_code, 1)
      self.assertIsInstance(result.exception, SystemExit)
      self.assertIn("no images found", result.output)
      self.assertFalse(out.exists())


_READY_AUTH = AuthInfo("direct", "env", "-", "GEMINI_API_KEY", True)


class CommandLikePromptTests(unittest.TestCase):
  """With a default model saved, a one-word prompt that reads as a command must not generate."""

  def _invoke(self, *args: str):
    with patch.object(cli.config, "load", return_value={"default_model": "gdm:nb2"}), \
         patch.object(cli.auth_resolve, "info", return_value=_READY_AUTH), \
         patch.object(cli, "run_generate") as run_generate:
      result = CliRunner().invoke(cli._app, list(args))
    return result, run_generate

  def test_reserved_words_and_subcommand_typos_are_refused(self) -> None:
    cases = {"help": "genimg --help", "version": "genimg --version", "list": "genimg models",
             "login": "genimg setup", "modles": "genimg models", "Histroy": "genimg history"}
    for word, suggestion in cases.items():
      with self.subTest(word=word):
        result, run_generate = self._invoke(word)
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(
          " ".join(result.output.split()),
          f"error: unknown command '{word}'; did you mean '{suggestion}'? "
          f'To generate an image of that word, run genimg -- "{word}"',
        )
        run_generate.assert_not_called()

  def test_surrounding_whitespace_does_not_slip_past_the_guard(self) -> None:
    for word, suggestion in {"help ": "genimg --help", " modles\t": "genimg models"}.items():
      with self.subTest(word=word):
        result, run_generate = self._invoke(word)
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn(f"did you mean '{suggestion}'?", " ".join(result.output.split()))
        run_generate.assert_not_called()

  def test_double_dash_makes_the_word_a_prompt(self) -> None:
    for word in ("modles", "models"):
      with self.subTest(word=word):
        result, _ = self._invoke("--", word, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f'prompt "{word}"', " ".join(result.output.split()))
        self.assertIn("dry-run: no API call made", result.output)

  def test_multi_word_and_ordinary_prompts_are_unaffected(self) -> None:
    for prompt in ("help me draw a fox", "fox"):
      with self.subTest(prompt=prompt):
        result, _ = self._invoke(prompt, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f'prompt "{prompt}"', " ".join(result.output.split()))


class BlankPromptTests(unittest.TestCase):
  def test_blank_or_whitespace_prompt_is_rejected(self) -> None:
    for prompt in ("", "   "):
      with self.subTest(prompt=prompt), \
           patch.object(cli.config, "load", return_value={}), \
           patch.object(cli.auth_resolve, "info", return_value=_READY_AUTH):
        result = CliRunner().invoke(cli._app, [prompt, "-m", "gdm:nb2", "--dry-run"])
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(result.output.strip(), "error: prompt is empty")


class DefaultQualityTests(unittest.TestCase):
  def _dry_run(self, *args: str) -> tuple[int, str]:
    with patch.object(cli.config, "load", return_value={"default_quality": "xhigh"}), \
         patch.object(cli.auth_resolve, "info", return_value=_READY_AUTH):
      result = CliRunner().invoke(cli._app, ["a fox", *args, "--dry-run"])
    return result.exit_code, " ".join(result.output.split())

  def test_saved_quality_the_model_cannot_use_is_skipped(self) -> None:
    exit_code, output = self._dry_run("-m", "oai:gi2")
    self.assertEqual(exit_code, 0, output)
    self.assertIn("q=medium (default)", output)

  def test_saved_quality_the_model_can_use_applies(self) -> None:
    exit_code, output = self._dry_run("-m", "oai:gi2.5")
    self.assertEqual(exit_code, 0, output)
    self.assertIn("q=xhigh (default)", output)

  def test_explicit_quality_the_model_cannot_use_still_fails(self) -> None:
    exit_code, output = self._dry_run("-m", "oai:gi2", "-q", "xhigh")
    self.assertEqual(exit_code, 1, output)
    self.assertIn("--quality for gpt-image-2 must be one of", output)


class DryRunAuthPreflightTests(unittest.TestCase):
  """Real auth resolution (OpenAI direct mode reads only env), no network."""

  def _dry_run(self, env: dict[str, str]) -> tuple[int, str]:
    with patch.object(cli.config, "load", return_value={}), patch.dict("os.environ", env):
      for var in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_BASE_URL"):
        if var not in env:
          os.environ.pop(var, None)
      result = CliRunner().invoke(cli._app, ["a fox", "-m", "oai:gi2", "--auth", "direct", "--dry-run"])
    return result.exit_code, " ".join(result.output.split())

  def test_auth_not_ready_fails_the_preflight_with_the_auth_hint(self) -> None:
    exit_code, output = self._dry_run({})
    self.assertEqual(exit_code, 1, output)
    self.assertIn("auth ✗ Direct mode needs OPENAI_API_KEY in env. dry-run: no API call made.", output)

  def test_ready_auth_adds_no_auth_line(self) -> None:
    exit_code, output = self._dry_run({"OPENAI_API_KEY": "k"})
    self.assertEqual(exit_code, 0, output)
    self.assertNotIn("auth ✗", output)
    self.assertTrue(output.endswith("dry-run: no API call made."), output)


class HistoryViewTests(unittest.TestCase):
  def test_history_view_refuses_to_start_without_a_terminal(self) -> None:
    with patch("genimg.history_view.run") as run:
      result = CliRunner().invoke(cli._app, ["history", "view"])  # CliRunner streams are not TTYs
    self.assertEqual(result.exit_code, 1, result.output)
    self.assertEqual(" ".join(result.output.split()),
                     "error: history view is interactive; use genimg history --json")
    run.assert_not_called()


class ModelsFailureDetailTests(unittest.TestCase):
  HINT = "No google auth detected. Run `genimg setup` or set GEMINI_API_KEY."

  def _invoke(self, *args: str):
    probes = {alias: ProbeResult(model=spec.model_id, status="auth", detail=self.HINT)
              if spec.provider == "google" else ProbeResult(model=spec.model_id, status="listed")
              for alias, spec in cli.registry.all_canonical().items()}
    with patch.object(cli.config, "load", return_value={}), \
         patch.object(cli.discovery, "load_cache", return_value=None), \
         patch.object(cli.discovery, "get_or_probe", return_value=(probes, 0.0)):
      return CliRunner().invoke(cli._app, ["models", *args])

  def test_table_explains_failed_rows_once_per_provider(self) -> None:
    result = self._invoke()
    self.assertEqual(result.exit_code, 0, result.output)
    self.assertEqual(result.output.count(f"google · {self.HINT}"), 1, result.output)

  def test_json_carries_each_rows_detail(self) -> None:
    result = self._invoke("--json")
    self.assertEqual(result.exit_code, 0, result.output)
    details = {row["alias"]: row["detail"] for row in json.loads(result.output)}
    self.assertEqual(details["gdm:nb2"], self.HINT)
    self.assertEqual(details["oai:gpt-image-2"], "")


class PipedOutputTests(unittest.TestCase):
  """An agent's shell: stdout piped, COLUMNS unset. Ids, env-var names and paths print whole."""

  def setUp(self) -> None:
    self._home = tempfile.TemporaryDirectory()
    self.home = Path(self._home.name)

  def tearDown(self) -> None:
    self._home.cleanup()

  def _run(self, *args: str, **env_extra: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("COLUMNS", "LINES", "GENIMG_HOME", "GENIMG_CONFIG_HOME")
           and not any(t in k for t in ("OPENAI", "GEMINI", "GOOGLE", "AZURE", "CLAUDE_GCP"))}
    env.update(HOME=str(self.home), **env_extra)
    return subprocess.run([sys.executable, "-m", "genimg", *args], env=env, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)

  def test_config_path_longer_than_the_console_stays_on_one_line(self) -> None:
    # Longer than the 200-column console, in parts shorter than any filesystem's name limit.
    config_home = str(self.home.joinpath(*["very-long-config-folder-name"] * 8))
    result = self._run("config", "show", GENIMG_CONFIG_HOME=config_home)
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertIn(f"no config yet at {config_home}/config.toml.", result.stdout)

  def _record_generation(self, out: str,
                         prompt: str = "a red fox curled up asleep in fresh snow under a pine tree") -> None:
    meta_dir = self.home / ".genimg" / "metadata"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / "20260925_120000_abcdef.json").write_text(json.dumps({
      "id": "20260925_120000_abcdef", "time": "2026-09-25T12:00:00", "alias": "oai:gi2",
      "model_id": "gpt-image-2", "prompt": prompt,
      "n": 1, "cost_usd_estimated": 0.0527, "outputs": [{"path": out}],
    }))

  def _output_column(self, stdout: str) -> str:
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in stdout.splitlines()]
    body = lines[next(i for i, line in enumerate(lines) if line.startswith("┡")) + 1:]
    rows = [line for line in body if line.startswith("│")]
    self.assertTrue(all(line.rstrip().endswith("│") for line in rows), "table cropped at the right edge")
    return "".join(line.split("│")[-2].strip() for line in rows)

  def test_history_output_path_near_the_console_width_is_never_cropped(self) -> None:
    # roborev 5516: at COLUMNS=160 a path around 87 cells used to switch on no_wrap and get cropped.
    for n in (70, 80, 85, 87, 90, 95, 100):
      with self.subTest(path_cells=n):
        out = "/tmp/" + "x" * (n - len("/tmp/") - len(".png")) + ".png"
        self._record_generation(out, prompt="a fox in a hat")
        result = self._run("history", "-n", "1", COLUMNS="160")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._output_column(result.stdout), str(Path(out).resolve()))

  def test_history_output_path_is_not_folded(self) -> None:
    out = "/tmp/" + "/".join(["deeply-nested-folder"] * 3) + "/20260925_120000_abcdef.png"
    self._record_generation(out)
    result = self._run("history", "-n", "1")
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertIn(out, result.stdout)

    narrow = self._run("history", "-n", "1", COLUMNS="80")  # a small terminal still gets every column
    self.assertEqual(narrow.returncode, 0, narrow.stderr)
    for header in ("time", "prompt", "made/req", "output"):
      self.assertIn(header, narrow.stdout)

  def test_history_output_path_wider_than_the_console_folds_instead_of_being_cropped(self) -> None:
    out = "/tmp/" + "/".join(["deeply-nested-folder"] * 10) + "/20260925_120000_abcdef.png"
    self._record_generation(out)
    result = self._run("history", "-n", "1")
    self.assertEqual(result.returncode, 0, result.stderr)

    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in result.stdout.splitlines()]
    body = lines[next(i for i, line in enumerate(lines) if line.startswith("┡")) + 1:]
    cells = [line.split("│")[1:-1] for line in body if line.startswith("│")]
    # Every character, in order (history shows the resolved path: /tmp is /private/tmp on macOS).
    self.assertEqual("".join(row[-1].strip() for row in cells), str(Path(out).resolve()))
    self.assertEqual(" ".join(" ".join(row[3].split()) for row in cells if row[3].strip()),
                     "a red fox curled up asleep in fresh snow under a pine tree")

  def test_auth_modes_env_var_names_are_not_truncated(self) -> None:
    result = self._run("auth", "--modes")
    self.assertEqual(result.returncode, 0, result.stderr)
    for name in ("GOOGLE_APPLICATION_CREDENTIALS", "AZURE_OPENAI_API_KEY"):
      self.assertIn(name, result.stdout)

  def test_dry_run_output_paths_stay_on_one_line(self) -> None:
    target = "/tmp/" + "/".join(["deeply-nested-folder"] * 6) + "/fox.png"
    result = self._run("a fox", "-m", "oai:gi2", "-n", "2", "-o", target, "--dry-run", OPENAI_API_KEY="k")
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    for i in (1, 2):
      self.assertIn(target.replace("fox.png", f"fox_{i}.png"), result.stdout)
