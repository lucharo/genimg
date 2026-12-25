"""Antigravity auth profile: the user's own Google sign-in to the Antigravity CLI (`agy`).

Google's terms allow calling the unmodified CLI as a tool and forbid using its credentials
anywhere else, so genimg never opens, copies or forwards them: it only asks the CLI.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .base import AuthInfo, AuthProfile

# `agy usage` asks Google and takes seconds, so one yes holds for this process. A no is asked again.
_signed_in = False


def subprocess_env() -> dict[str, str]:
  """The environment without Google API credentials, so only the plan can pay for the run."""
  env = os.environ.copy()
  for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
    env.pop(key, None)
  return env


def antigravity_home() -> Path:
  return (Path.home() / ".gemini" / "antigravity-cli").resolve()


def login_status() -> tuple[bool, str]:
  """(signed in, hint), from `agy usage`, which spends no allowance. Its output is never shown."""
  global _signed_in
  executable = shutil.which("agy")
  if not executable:
    return False, "Install the Antigravity CLI, then run `agy` and sign in with Google."
  hint = "Run `agy` and sign in with Google; antigravity:image uses that account's plan."
  if _signed_in:
    return True, hint
  try:
    result = subprocess.run([executable, "usage"], env=subprocess_env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
  except (OSError, subprocess.TimeoutExpired):
    return False, "Could not check the Antigravity sign-in. Run `agy usage` and retry."
  _signed_in = result.returncode == 0
  return _signed_in, hint


class AntigravitySubscription(AuthProfile):
  provider = "antigravity"
  mode = "subscription"
  label = "Antigravity (Google sign-in)"
  env_vars = ()

  def detect(self) -> bool:
    return login_status()[0]

  def detail(self) -> str:
    ok, hint = login_status()
    return "Google sign-in active" if ok else hint

  def client(self, **kw: Any) -> None:
    return None  # the generator spawns the CLI itself

  def validate(self) -> tuple[bool, str]:
    ok, hint = login_status()
    return ok, "" if ok else hint

  def info(self) -> AuthInfo:
    ok, hint = login_status()
    return AuthInfo(mode=self.mode if ok else "unset", source=self.source if self.name else "agy sign-in",
                    endpoint="Antigravity CLI",
                    credential="Google sign-in" if ok else "-", ok=ok, profile=self.name,
                    hint="" if ok else hint)


MODES: tuple[type[AuthProfile], ...] = (AntigravitySubscription,)
