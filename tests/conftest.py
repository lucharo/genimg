"""Shared pytest setup."""
from __future__ import annotations

import tempfile

import pytest


@pytest.fixture(autouse=True, scope="session")
def _temp_dirs_under_pytest(tmp_path_factory: pytest.TempPathFactory):
  """Put every `tempfile.mkdtemp()` a test makes under pytest's own base folder.

  Many tests make throwaway folders with `tempfile.mkdtemp()` and never delete them, so each run
  left about a thousand folders in the system temp folder. pytest keeps only its last few base
  folders, so these now go away with them.
  """
  saved = tempfile.tempdir
  tempfile.tempdir = str(tmp_path_factory.mktemp("tempfile"))
  yield
  tempfile.tempdir = saved
