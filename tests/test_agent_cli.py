from __future__ import annotations

import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from genimg.providers import agent_cli


@pytest.mark.parametrize("kill_error", [None, subprocess.TimeoutExpired("taskkill", 5)])
def test_windows_timeout_cleanup_remains_bounded(kill_error, tmp_path):
  proc = MagicMock(pid=123)
  proc.communicate.side_effect = subprocess.TimeoutExpired("codex", 300)
  proc.wait.side_effect = subprocess.TimeoutExpired("codex", 5)
  with patch.object(agent_cli, "os", SimpleNamespace(name="nt")), \
       patch.object(agent_cli.subprocess, "Popen", return_value=proc) as popen, \
       patch.object(agent_cli.subprocess, "run", side_effect=kill_error) as taskkill:
    with pytest.raises(RuntimeError, match="timed out"):
      agent_cli.run(["codex", "exec"], "circle", str(tmp_path), env={}, timeout=300, name="Codex")
  taskkill.assert_called_once_with(["taskkill", "/PID", "123", "/T", "/F"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
  proc.communicate.assert_called_once_with(None, timeout=300)
  proc.wait.assert_called_once_with(timeout=5)
  assert popen.call_args.kwargs["stdout"].closed
  assert popen.call_args.kwargs["stdin"].closed


def test_windows_run_reads_captured_output(tmp_path):
  proc = MagicMock(returncode=0)
  with patch.object(agent_cli, "os", SimpleNamespace(name="nt")), \
       patch.object(agent_cli.subprocess, "Popen", return_value=proc) as popen:
    def communicate(prompt, timeout):
      assert prompt is None
      assert popen.call_args.kwargs["stdin"].read() == "circle"
      popen.call_args.kwargs["stdout"].write("native result\n")
      return None, None
    proc.communicate.side_effect = communicate
    assert agent_cli.run(["codex", "exec"], "circle", str(tmp_path), env={}, timeout=300, name="Codex") == (0, "native result\n")
  assert popen.call_args.kwargs["stdin"].closed
  assert popen.call_args.kwargs["stdout"].closed
  proc.kill.assert_not_called()
