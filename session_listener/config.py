"""Load config.toml (falls back to config.example.toml defaults)."""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

from .paths import DATA, RESOURCES

ROOT = DATA
CONFIG_PATH = DATA / "config.toml"
EXAMPLE_PATH = RESOURCES / "config.example.toml"


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path | None = None) -> dict:
    defaults = tomllib.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    path = path or CONFIG_PATH
    if path.exists():
        return _merge(defaults, tomllib.loads(path.read_text(encoding="utf-8")))
    return defaults


def save_config(cfg: dict, path: Path | None = None) -> None:
    """Write settings to config.toml (git-ignored). Comments in that file are not kept;
    config.example.toml documents every setting."""
    import os
    from .tomlwrite import dumps
    path = path or CONFIG_PATH
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(dumps(cfg, header="# Session Listener settings - written by the app.\n"
                                      "# Every setting is explained in config.example.toml. Git-ignored: never commit."),
                   encoding="utf-8")
    os.replace(tmp, path)
