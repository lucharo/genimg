"""Shared pytest setup."""
from __future__ import annotations

import tempfile

import pytest

from genimg.auth import antigravity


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


@pytest.fixture(autouse=True)
def _antigravity_signed_out(monkeypatch: pytest.MonkeyPatch):
  """The sign-in check runs `agy`, which asks Google: never from a test, whatever is installed here.

  test_antigravity.py puts the real check back and gives it a fake `agy`.
  """
  monkeypatch.setattr(antigravity, "login_status", lambda: (False, "Run `agy` and sign in with Google."))
