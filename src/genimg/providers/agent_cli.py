"""One bounded run of a signed-in agent CLI, shared by the subscription providers."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile

from ..interfaces import GenerateRequest


class RunTimeout(RuntimeError):
  """The run was stopped at its time limit; `stdout` is what it had printed by then."""

  def __init__(self, message: str, stdout: str):
    super().__init__(message)
    self.stdout = stdout


def refuse_api_controls(req: GenerateRequest, name: str) -> None:
  """Raise when the request sets something only an API model can honour."""
  controls = ("quality", "resolution", "thinking_level", "region", "project", "mask", "task")
  if any(getattr(req, c) is not None for c in controls) or req.mode == "batch" or req.transparent:
    raise RuntimeError(f"{req.model} does not support quality, resolution, thinking, region, project, mask, "
                       f"transparent, task or batch controls; {name} selects the image model.")


def run(cmd: list[str], prompt: str, workdir: str, *, env: dict[str, str], timeout: float, name: str) -> tuple[int, str]:
  """Run `cmd` with `prompt` on stdin; return its exit code and stdout.

  Bounds the whole run and reaps only our own process group on cancellation. stderr is dropped:
  it can hold a transcript or credential fragments."""
  # Windows communicate() uses a reader thread: an inherited stdout pipe can
  # outlive the parent and even block close(). A file avoids that dependency.
  capture = tempfile.TemporaryFile(mode="w+t", encoding="utf-8") if os.name == "nt" else None
  input_file = tempfile.TemporaryFile(mode="w+t", encoding="utf-8") if capture is not None else None
  if input_file is not None:
    input_file.write(prompt)
    input_file.seek(0)
  try:
    proc = subprocess.Popen(
      cmd, cwd=workdir, env=env, stdin=input_file if input_file is not None else subprocess.PIPE,
      stdout=capture if capture is not None else subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
      start_new_session=os.name == "posix",
    )
  except OSError as e:
    if capture is not None:
      capture.close()
      input_file.close()
    raise RuntimeError(f"Could not start {name}. Check `{cmd[0]} --version`.") from e
  completed = False
  try:
    stdout, _ = proc.communicate(None if input_file is not None else prompt, timeout=timeout)
    if capture is not None:
      capture.seek(0)
      stdout = capture.read()
    completed = True
    return proc.returncode, stdout
  except subprocess.TimeoutExpired as e:
    if capture is not None:
      capture.seek(0)
      printed = capture.read()
    else:
      printed = (e.output or b"").decode("utf-8", "replace")
    raise RunTimeout(f"{name} image generation timed out after {timeout}s; no retry was submitted.", printed) from e
  finally:
    if not completed:
      # The group leader may already have exited while a descendant holds stdout.
      if os.name == "posix":
        try:
          os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
          pass
      else:
        try:
          subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
          pass
        try:
          proc.kill()
        except ProcessLookupError:
          pass
      try:
        proc.wait(timeout=5)
      except subprocess.TimeoutExpired:
        pass
      if input_file is None and proc.stdin is not None:
        proc.stdin.close()
      if capture is None and proc.stdout is not None:
        proc.stdout.close()
    if capture is not None:
      capture.close()
      input_file.close()


def json_events(stdout: str) -> list[dict]:
  """The JSON objects in a JSONL stream; other lines are skipped."""
  events = []
  for line in stdout.splitlines():
    try:
      event = json.loads(line)
    except ValueError:
      continue
    if isinstance(event, dict):
      events.append(event)
  return events
