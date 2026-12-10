from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from genimg import cli, paths
from genimg.auth.base import AuthInfo


class TildeTests(unittest.TestCase):
  def setUp(self) -> None:
    patcher = patch.object(Path, "home", return_value=Path("/srv/me"))
    patcher.start()
    self.addCleanup(patcher.stop)

  def test_home_itself_becomes_tilde(self) -> None:
    self.assertEqual(paths.tilde(Path("/srv/me")), "~")

  def test_descendant_of_home_is_shortened(self) -> None:
    self.assertEqual(paths.tilde("/srv/me/pics/fox.png"), "~/pics/fox.png")

  def test_sibling_sharing_the_home_prefix_stays_absolute(self) -> None:
    self.assertEqual(paths.tilde("/srv/me-other/image.png"), "/srv/me-other/image.png")

  def test_relative_path_is_unchanged(self) -> None:
    self.assertEqual(paths.tilde("out/fox.png"), "out/fox.png")


class DryRunPlannedPathTests(unittest.TestCase):
  """The planned output line an agent reads back must stay absolute for a home sibling (#115)."""

  def _planned_output(self, home: Path, out: Path) -> str:
    with patch.object(Path, "home", return_value=home), \
         patch.object(cli.config, "load", return_value={}), \
         patch.object(cli.auth_resolve, "info", return_value=AuthInfo("direct", "env", "-", "OPENAI_API_KEY", True)):
      result = CliRunner().invoke(cli._app, ["prompt", "-m", "oai:gi2", "-o", str(out), "--dry-run"])
    self.assertEqual(result.exit_code, 0, result.output)
    return next(line.split(None, 1)[1] for line in result.output.splitlines() if line.strip().startswith("output"))

  def test_output_under_home_is_shown_with_tilde(self) -> None:
    root = Path(tempfile.mkdtemp())
    home = root / "example"
    self.assertEqual(self._planned_output(home, home / "image.png"), "~/image.png")

  def test_output_in_home_sibling_is_shown_absolute(self) -> None:
    root = Path(tempfile.mkdtemp())
    out = root / "example-other" / "image.png"
    self.assertEqual(self._planned_output(root / "example", out), str(out))


if __name__ == "__main__":
  unittest.main()
