"""Start with Windows: a value under HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run.

VALUE_NAME is read at call time, so tests can point it at a throwaway value.
"""
from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "SessionListener"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = PROJECT_ROOT / "SessionListener.pyw"


def pythonw_path() -> Path:
    """pythonw.exe next to the running interpreter if present, else the project venv's."""
    exe_dir = Path(sys.executable).resolve().parent
    cand = exe_dir / "pythonw.exe"
    if cand.exists():
        return cand
    return PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"


def command() -> str:
    """Run-key command: start hidden in the tray."""
    if getattr(sys, "frozen", False):                  # installed: the app's own exe
        return f'"{Path(sys.executable).resolve()}" --minimized'
    return f'"{pythonw_path()}" "{LAUNCHER}" --minimized'


def is_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, VALUE_NAME)
            return True
    except (OSError, ImportError):
        return False


def set_enabled(on: bool) -> None:
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        if on:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(k, VALUE_NAME)
            except FileNotFoundError:
                pass


def registered_command() -> str | None:
    """The command currently stored under VALUE_NAME (None if absent)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            return str(winreg.QueryValueEx(k, VALUE_NAME)[0])
    except (OSError, ImportError):
        return None
