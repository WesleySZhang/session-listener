"""Campaigns: character mapping, own vocabulary, wiki export folder.

campaigns/<slug>/campaign.toml    (you edit: name, characters, wiki folder)
campaigns/<slug>/vocabulary.toml  (grows as you review sessions)
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .tomlwrite import _s as _toml_str
from .vocabulary import VocabFile

from .paths import DATA

ROOT = DATA
CAMPAIGNS_DIR = DATA / "campaigns"

TEMPLATE = '''# Group settings. Edit here or in the app (Group page).
name = {name}

# Where finished transcripts go. "" = use [export] in config.toml.
wiki_raw_dir = ""

# Discord @username (or user ID) = custom name. Lines become "Custom name (Discord name)".
# Usernames are printed when the session connects. You can give yourself one too.
[characters]
# some_user = "Alex"
# another_user = "Host"
'''


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "campaign"


@dataclass
class Campaign:
    slug: str
    name: str
    characters: dict[str, str] = field(default_factory=dict)  # username or id -> character
    wiki_raw_dir: str = ""

    @property
    def dir(self) -> Path:
        return CAMPAIGNS_DIR / self.slug

    @property
    def vocab_path(self) -> Path:
        return self.dir / "vocabulary.toml"

    def vocab_file(self) -> VocabFile:
        return VocabFile.load(self.vocab_path)

    def character_for(self, user_id: str | None, username: str | None) -> str | None:
        for key in (user_id, username, (username or "").lower()):
            if key and key in self.characters:
                return self.characters[key]
        return None


def load_campaign(slug: str) -> Campaign:
    path = CAMPAIGNS_DIR / slug / "campaign.toml"
    if not path.exists():
        raise FileNotFoundError(f"No group '{slug}' (expected {path})")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return Campaign(slug, data.get("name", slug),
                    {str(k): str(v) for k, v in data.get("characters", {}).items()},
                    data.get("wiki_raw_dir", ""))


def create_campaign(name: str) -> Campaign:
    slug = slugify(name)
    d = CAMPAIGNS_DIR / slug
    d.mkdir(parents=True, exist_ok=True)
    path = d / "campaign.toml"
    if not path.exists():
        path.write_text(TEMPLATE.format(name=_toml_str(name)), encoding="utf-8")
    return load_campaign(slug)


def list_campaigns() -> list[str]:
    if not CAMPAIGNS_DIR.exists():
        return []
    return sorted(p.parent.name for p in CAMPAIGNS_DIR.glob("*/campaign.toml"))


def save_campaign(c: Campaign) -> None:
    """Write campaign.toml (used by the GUI's campaign editor)."""
    import os
    from .tomlwrite import dumps
    c.dir.mkdir(parents=True, exist_ok=True)
    path = c.dir / "campaign.toml"
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(dumps(
        {"name": c.name, "wiki_raw_dir": c.wiki_raw_dir, "characters": dict(c.characters)},
        header="# Group settings (edited in the app's Group page, or by hand).",
        comments={"wiki_raw_dir": 'Where finished transcripts go. "" = use config.toml [export].',
                  "characters": 'Discord @username (or user ID) = custom name. Lines become "Custom name (Discord name)".'},
    ), encoding="utf-8")
    os.replace(tmp, path)
