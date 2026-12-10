from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


def test_mkdtemp_lands_under_pytest_basetemp(tmp_path_factory: pytest.TempPathFactory) -> None:
  made = Path(tempfile.mkdtemp())
  assert made.is_relative_to(tmp_path_factory.getbasetemp())
