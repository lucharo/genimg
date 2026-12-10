"""Path display helpers shared by the CLI and Draw Studio."""
from __future__ import annotations

from pathlib import Path


def tilde(path: str | Path) -> str:
  """`path` with the home directory written as `~`, only when it is the home directory or inside it.

  A sibling that merely shares the home's text prefix (`/srv/me-other` beside `/srv/me`)
  stays absolute: shortening it to `~-other` makes a reader take it for a relative path.
  """
  home = Path.home()
  try:
    rest = Path(path).relative_to(home)
  except ValueError:
    return str(path)
  return "~" if rest == Path(".") else str(Path("~") / rest)
