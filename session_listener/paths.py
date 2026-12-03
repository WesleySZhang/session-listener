"""Where the app's files are.

RESOURCES  files that ship with the app (read-only): config.example.toml, the capture helper.
           From source: the project folder. Installed: inside the app's folder.
DATA       your settings, groups, sessions and Discord login.
           From source: the project folder (as always). Installed: %LOCALAPPDATA%\\SessionListener,
           so updating or uninstalling the app never touches them.
           SESSION_LISTENER_HOME overrides it (used by the build's self-test).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
SOURCE_ROOT = Path(__file__).resolve().parent.parent
RESOURCES = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) if FROZEN else SOURCE_ROOT


def _data_dir() -> Path:
    override = os.environ.get("SESSION_LISTENER_HOME")
    if override:
        return Path(override)
    if FROZEN:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "SessionListener"
    return SOURCE_ROOT


DATA = _data_dir()
DATA.mkdir(parents=True, exist_ok=True)
