"""Where the program, its bundled files and the user's settings live (source tree or PyInstaller onedir)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

USER_README = """\
# ~/.m365

Created by m365-opencode. Its state lives here, never in your project folders.

- `bridge.json`: optional bridge settings (a bridge.json next to the program wins).
- `edge-profile/`: the Edge profile signed in to Copilot.
- `logs/`: diagnostic logs, one file per run (the newest 30 are kept, at most 50 MB); no conversation text unless
  the log level is DEBUG.

Set the environment variable M365_HOME to use another folder instead of ~/.m365 (relative paths start at your user
folder); the Edge profile then lives there too (unless the config sets profile_dir).
"""


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Source: the bridge folder. Frozen: the folder holding the executable."""
    if _frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """Bundled read-only files (selectors.json, config/). Frozen: PyInstaller's _MEIPASS, else the app dir."""
    if _frozen() and getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS)
    return app_dir()


class UserDirError(OSError):
    """The user dir (M365_HOME, else ~/.m365) cannot be used: it names a file, or it cannot be created."""


def user_dir() -> Path:
    """Per-user folder (M365_HOME, else ~/.m365); created on demand. A relative M365_HOME is taken from the user's
    home folder, never from the current folder (that is the user's project). A folder that cannot be made (a file
    has that name, no permission): UserDirError with a clear message."""
    base = os.environ.get("M365_HOME")
    if base:
        d = Path(os.path.expanduser(base))
        d = (d if d.is_absolute() else Path.home() / d).resolve()
    else:
        d = Path.home() / ".m365"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as ex:
        if d.exists() and not d.is_dir():
            if base:
                raise UserDirError(f"M365_HOME points to a file, not a folder: {d}. Set M365_HOME to a "
                                   "folder (or remove it to use ~/.m365).") from ex
            raise UserDirError(f"{d} is a file, not a folder: m365-opencode needs this folder for its settings and "
                               "logs. Rename that file, or set M365_HOME to another folder.") from ex
        raise UserDirError(f"Cannot create the m365-opencode user folder ({d}): {ex}. Check write permissions, or "
                           "set M365_HOME to another folder.") from ex
    readme = d / "README.md"
    if not readme.exists():
        try:
            readme.write_bytes(USER_README.encode("utf-8"))
        except OSError:
            pass
    return d


def profile_dir(cfg: dict) -> Path:
    """Edge profile: cfg["profile_dir"], else <user dir>/edge-profile. With M365_HOME set the profile lives in that
    folder unless the config names one: a relocated user dir (a test run) never shares the user's profile."""
    return Path(cfg["profile_dir"]) if cfg.get("profile_dir") else user_dir() / "edge-profile"
