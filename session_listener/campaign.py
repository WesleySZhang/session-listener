"""Campaigns: character mapping, own vocabulary, wiki export folder.

campaigns/<slug>/campaign.toml    (you edit: name, characters, wiki folder)
campaigns/<slug>/vocabulary.toml  (grows as you review sessions)
"""
from __future__ import annotations

import os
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
    vocabulary_file: str = ""      # a file of your own (e.g. in a notes folder); "" = the group folder's

    @property
    def dir(self) -> Path:
        return CAMPAIGNS_DIR / self.slug

    @property
    def own_vocab_path(self) -> Path:
        return self.dir / "vocabulary.toml"

    @property
    def vocab_path(self) -> Path:
        if self.vocabulary_file.strip():
            return Path(os.path.expandvars(self.vocabulary_file.strip())).expanduser()
        return self.own_vocab_path

    def vocab_file(self) -> VocabFile:
        return VocabFile.load(self.vocab_path)

    def character_for(self, user_id: str | None, username: str | None) -> str | None:
        for key in (user_id, username, (username or "").lower()):
            if key and key in self.characters:
                return self.characters[key]
        return None


def campaign_meta(meta: dict, campaign: "Campaign | None") -> dict:
    """session.json changes that put a session in another group (or none): its group, and its
    people's custom names from that group (the old group's names go)."""
    parts = {}
    for uid, p in (meta.get("participants") or {}).items():
        p = {k: v for k, v in p.items() if k != "character"}
        ch = campaign.character_for(uid, p.get("username")) if campaign else None
        if ch:
            p["character"] = ch
        parts[uid] = p
    return {"campaign_slug": campaign.slug if campaign else None,
            "campaign": campaign.name if campaign else None, "participants": parts}


def load_campaign(slug: str) -> Campaign:
    path = CAMPAIGNS_DIR / slug / "campaign.toml"
    if not path.exists():
        raise FileNotFoundError(f"No group '{slug}' (expected {path})")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return Campaign(slug, data.get("name", slug),
                    {str(k): str(v) for k, v in data.get("characters", {}).items()},
                    data.get("wiki_raw_dir", ""), str(data.get("vocabulary_file", "") or ""))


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
        {"name": c.name, "wiki_raw_dir": c.wiki_raw_dir, "vocabulary_file": c.vocabulary_file,
         "characters": dict(c.characters)},
        header="# Group settings (edited in the app's Group page, or by hand).",
        comments={"wiki_raw_dir": 'Where finished transcripts go. "" = use config.toml [export].',
                  "vocabulary_file": 'This group\'s vocabulary, if kept in a file of your own. "" = vocabulary.toml in this folder.',
                  "characters": 'Discord @username (or user ID) = custom name. Lines become "Custom name (Discord name)".'},
    ), encoding="utf-8")
    os.replace(tmp, path)


def move_vocabulary(c: Campaign, old_path: Path) -> int:
    """`c.vocabulary_file` was just changed: what the old file held is added to the new one
    (nothing is lost; entries already in the new file win). Returns how many entries were
    added. ValueError if the new file isn't a vocabulary file."""
    new_path = c.vocab_path
    if Path(old_path) == Path(new_path):
        return 0
    new = VocabFile.load(new_path)
    old = VocabFile.load(old_path) if Path(old_path).exists() else VocabFile(Path(old_path))
    n = old.merge_into(new)
    if n or not new_path.exists():
        new.save()
    return n


def set_vocabulary_file(slug: str, path: str) -> tuple[Campaign, int]:
    """Keep group `slug`'s vocabulary in `path` ("" = the group's folder), taking the current
    list along. Returns the saved campaign and how many entries were added to the file."""
    if path and not path.lower().endswith(".toml"):
        raise ValueError("The vocabulary file must be a .toml file.")
    c = load_campaign(slug)
    old = c.vocab_path
    c.vocabulary_file = path
    n = move_vocabulary(c, old)
    save_campaign(c)
    return c, n
