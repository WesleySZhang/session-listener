"""Session library: list, summarise, read, export and delete recorded sessions (no GUI code).

Reading a session goes through review.prepare_review, so the reader shows exactly what an
export would write (current vocabulary applied, current character names), and the words that
may be misheard are the same ones the old review screen asked about.
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import session_store as ss
from .campaign import campaign_meta
from .review import ReviewSession, complete_review, prepare_review

NEEDS_REVIEW, EXPORTED, REVIEWED, EMPTY = "needs_review", "exported", "reviewed", "empty"
EDITED = "edited"           # exported, then edited: the wiki file is out of date


@dataclass
class SessionSummary:
    dir: Path
    campaign: str | None
    campaign_slug: str | None
    start: datetime | None
    end: datetime | None
    people: list[str] = field(default_factory=list)
    status: str = NEEDS_REVIEW
    exported_to: str | None = None
    parts: int = 1
    name: str | None = None      # the session's own name (set on the live page), else "Session #n"
    number: int | None = None    # a number you set (later sessions continue from it); None = counted
    numbered: bool = True        # False: an extra session, left out of the numbering

    @property
    def duration_s(self) -> float:
        if self.start and self.end:
            return max(0.0, (self.end - self.start).total_seconds())
        return 0.0

    @property
    def title(self) -> str:
        return self.campaign or "No group"


def duration_text(seconds: float) -> str:
    m = int(round(seconds / 60))
    if m < 1:
        return "under a minute"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def summarize(d: Path) -> SessionSummary:
    d = Path(d)
    try:
        meta = json.loads((d / "session.json").read_text("utf-8"))
    except (OSError, ValueError):
        meta = {}
    start = datetime.fromtimestamp(meta["wall0"]) if meta.get("wall0") else None
    end_ts = meta.get("wall_end")
    if not end_ts:
        try:                              # crashed / still recording: last write
            end_ts = max(f.stat().st_mtime for f in d.iterdir())
        except (OSError, ValueError):
            end_ts = None
    end = datetime.fromtimestamp(end_ts) if end_ts else None
    people = []
    for p in (meta.get("participants") or {}).values():
        n = p.get("character") or p.get("name") or p.get("username")
        if n:
            people.append(n)
    has_lines = (d / "lines.jsonl").exists() and (d / "lines.jsonl").stat().st_size > 0
    if not has_lines:
        status = EMPTY
    elif not meta.get("reviewed"):
        status = NEEDS_REVIEW
    elif meta.get("edits_pending_export"):
        status = EDITED
    elif meta.get("exported_to"):
        status = EXPORTED
    else:
        status = REVIEWED
    return SessionSummary(d, meta.get("campaign"), meta.get("campaign_slug"), start, end, people, status,
                          meta.get("exported_to"), max(1, len(meta.get("parts") or [])),
                          (str(meta.get("name") or "").strip() or None),
                          meta["number"] if isinstance(meta.get("number"), int) else None,
                          meta.get("numbered", True) is not False)


def list_summaries() -> list[SessionSummary]:
    return [summarize(d) for d in ss.list_sessions()]


def _jsonl(p: Path) -> list[dict]:
    out = []
    if p.exists():
        for s in p.read_text("utf-8").splitlines():
            try:
                out.append(json.loads(s))
            except ValueError:
                continue
    return out


def search_text(d: Path) -> str:
    """Lower-case text of everything said (for the library search box), edits included."""
    d = Path(d)
    rows = _jsonl(d / "lines.jsonl")
    if (d / ss.EDITED).exists():
        try:
            base = int(json.loads((d / "session.json").read_text("utf-8")).get("edited_base") or 0)
        except (OSError, ValueError):
            base = 0
        rows = _jsonl(d / ss.EDITED) + rows[base:]
    return "\n".join(f"{j.get('speaker', '')} {j.get('text', '')}" for j in rows).lower()


@dataclass
class Reading:
    """A session prepared for the reader."""
    rs: ReviewSession
    lines: list[dict]            # for TranscriptView
    unknown: set[str]            # word keys that may be misheard
    people: dict[str, dict]      # uid -> {"uid", "name", "username", "character"}
    self_id: str | None
    raw_count: int = 0           # recorded lines the reader covers (for saving edits)
    has_edits: bool = False

    def label(self, speakers: list[str]) -> str:
        """Speaker label as the transcript shows it ("Character (name)" or the name)."""
        out = []
        for u in speakers:
            p = self.people.get(self.self_id if u == "me" else u)
            if not p:
                return " + ".join(speakers)
            out.append(f"{p['character']} ({p['name']})" if p.get("character") else p.get("name") or u)
        return " + ".join(out)

    def speaker_choices(self) -> list[tuple[str, list[str]]]:
        """(label, speakers) for everyone in the session, you first."""
        out = []
        if self.self_id and self.self_id in self.people:
            out.append((self.label(["me"]), ["me"]))
        for uid in self.people:
            if uid != self.self_id:
                out.append((self.label([uid]), [uid]))
        if not out:
            out.append(("Me", ["me"]))
        return out

    @property
    def store(self):
        return self.rs.store


def load_for_reading(cfg: dict, d: Path) -> Reading:
    rs = prepare_review(cfg, d)
    store = rs.store
    t0 = store.meta["t0"]
    self_id = store.meta.get("self_id")
    lines = []
    for ln in rs.shown:
        sp = list(ln.speakers)
        lines.append({"time": store.wall(ln.start).strftime("%H:%M:%S"), "t": ln.start - t0,
                      "start": round(ln.start - t0, 3), "end": round(ln.end - t0, 3),
                      "label": ln.label, "text": ln.text, "otext": ln.text, "stream": ln.stream,
                      "speakers": sp, "me": sp == ["me"] or bool(self_id and sp == [self_id]),
                      "conf": round(ln.confidence, 3),
                      "words": [[round(w.start - t0, 3), round(w.end - t0, 3), w.text, round(w.prob, 3)]
                                for w in ln.words],
                      **({"faint": True} if ln.faint else {})})
    ss.mark_pauses(lines, store.meta)        # "Paused 14:40–14:45" where it was stopped and continued
    people = {}
    for uid, p in (store.meta.get("participants") or {}).items():
        ch = rs.campaign.character_for(uid, p.get("username")) if rs.campaign else p.get("character")
        people[uid] = {"uid": uid, "name": p.get("name", ""), "username": p.get("username", ""),
                       "character": ch or p.get("character")}
    return Reading(rs, lines, {c.key for c in rs.candidates}, people, self_id,
                   store.raw_count(), store.has_edits())


def _spread(text: str, start: float, end: float) -> list[list]:
    """Word timings for text you typed: spread evenly over the line's time."""
    toks = re.findall(r"\S+", text)
    if not toks:
        return []
    span = max(end - start, 0.25 * len(toks))
    step = span / len(toks)
    return [[round(start + i * step, 3), round(start + (i + 1) * step, 3), " " + tok, 1.0]
            for i, tok in enumerate(toks)]


def save_edits(d: Path, lines: list[dict], raw_count: int) -> int:
    """Save the reader's lines as the session's edited transcript. Empty lines are dropped;
    lines whose text you changed get new (evenly spread) word timings. Returns lines saved."""
    out = []
    for ln in lines:
        text = " ".join(str(ln.get("text", "")).split())
        if not text:
            continue
        start = float(ln.get("start", ln.get("t") or 0.0))
        end = max(start, float(ln.get("end", start)))
        same = text == " ".join(str(ln.get("otext", "")).split())
        words = ln.get("words") if same and ln.get("words") else _spread(text, start, end)
        out.append({"start": round(start, 3), "end": round(end, 3), "speaker": ln.get("label", ""),
                    "speaker_ids": list(ln.get("speakers") or []), "stream": ln.get("stream") or "discord",
                    "text": text, "confidence": float(ln.get("conf", 1.0)), "words": words,
                    **({"faint": True} if ln.get("faint") and same else {})})
    store = ss.SessionStore(Path(d))
    store.save_edits(out, raw_count)
    store.drop_spot_fixes({(o["stream"], o["start"]) for o in out})   # they're in the saved text now
    return len(out)


def remove_line(d: Path, ln: dict, recording: bool) -> bool:
    """Remove one line from a session (a faint sound that wasn't speech). Undo: unremove_line."""
    if not isinstance(ln.get("start"), (int, float)):
        return False
    store = ss.SessionStore(Path(d))
    store.remove_line(ln.get("stream") or "discord", ln["start"])
    if not recording:                     # session.json belongs to the engine while it records
        store.save_meta(edits_pending_export=True)
    return True


def unremove_line(d: Path, ln: dict) -> None:
    ss.SessionStore(Path(d)).unremove_line(ln.get("stream") or "discord", ln["start"])


def discard_edits(d: Path) -> None:
    ss.SessionStore(Path(d)).discard_edits()


def export(cfg: dict, d: Path):
    """Write transcript.md/.jsonl and the wiki file. Re-reads the vocabulary first, so edits
    made in the reader are included. Returns (transcript.md path, exported path or None)."""
    return complete_review(prepare_review(cfg, d), [], cfg)


def delete(d: Path) -> None:
    """Delete a session folder from the app's logs (never the exported wiki file)."""
    d = Path(d).resolve()
    if d.parent != ss.LOGS_DIR.resolve() or not d.name.startswith("session_"):
        raise ValueError(f"Not a session folder: {d}")
    shutil.rmtree(d)


def has_audio(d: Path) -> bool:
    """True when the session folder still has its recording (WAV files)."""
    return any(Path(d).glob("audio_*.wav"))


def line_clip(store, ln: dict, pad: float = 0.25):
    """(samples, rate) of what was said on one transcript line (line dict with "start"/"end" in
    session seconds and "stream"), or None without audio."""
    from .review import Occurrence, audio_clip
    s, e = ln.get("start"), ln.get("end")
    if not isinstance(s, (int, float)) or not isinstance(e, (int, float)):
        return None
    t0 = store.meta["t0"]
    try:
        return audio_clip(store, Occurrence(0, s + t0, max(e, s + 0.2) + t0, 1.0, ln.get("stream") or "discord"),
                          pad=pad)
    except Exception:  # noqa: BLE001 - a WAV being written, a damaged file
        return None


def fix_here(d: Path | None, ln: dict, heard: str, should: str, start: int, end: int,
             recording: bool) -> str | None:
    """Fix one spot of one shown line (characters start..end), without the vocabulary.
    Returns the line's new text (None: not found). Kept in the session's fixes.jsonl (works
    while it records, and keeps the words' timing); a stopped session is marked as changed."""
    from .vocab_edit import fix_once, fix_position
    text = str(ln.get("text", ""))
    at = fix_position(text, start, end, heard)
    at = start if at is None else at
    new = fix_once(text, heard, should, at)
    if new is None:
        return None
    if d is not None and isinstance(ln.get("start"), (int, float)):
        store = ss.SessionStore(Path(d))
        store.add_spot_fix(ln.get("stream") or "discord", ln["start"], heard, " ".join(should.split()), at)
        if not recording:                     # session.json belongs to the engine while it records
            store.save_meta(edits_pending_export=True)
    return new


def number_sessions(summaries: list[SessionSummary]) -> dict[Path, int | None]:
    """Each session's number in its group, oldest first: counted 1, 2, 3 ...; a session given a
    number of its own (say 0) takes it and the ones after it continue from there; an extra
    session gets None and isn't counted. Sessions where nothing was said, and sessions
    without a group, aren't numbered."""
    nums: dict[Path, int | None] = {}
    by: dict[str, list[SessionSummary]] = {}
    for s in summaries:
        if s.campaign_slug and s.status != EMPTY:
            by.setdefault(s.campaign_slug, []).append(s)
    for same in by.values():
        n = 0
        for s in sorted(same, key=lambda s: Path(s.dir).name):
            if not s.numbered:
                nums[Path(s.dir)] = None
                continue
            n = s.number if s.number is not None else n + 1
            nums[Path(s.dir)] = n
    return nums


def session_number(slug: str | None, d: Path | None = None) -> int | None:
    """d's number in its group (see number_sessions); None for an extra session. Without d, or
    while d is still empty: the number it gets, after the sessions before it."""
    sums = [s for s in list_summaries() if (s.campaign_slug or "") == (slug or "")]
    nums = number_sessions(sums)
    if d is not None:
        d = Path(d)
        if d in nums:
            return nums[d]
        own = next((s for s in sums if Path(s.dir) == d), None)
        if own is not None and not own.numbered:
            return None
        if own is not None and own.number is not None:
            return own.number
    last = 0
    for s in sorted(sums, key=lambda s: Path(s.dir).name):
        if d is not None and Path(s.dir).name >= d.name:
            break
        if nums.get(Path(s.dir)) is not None:
            last = nums[Path(s.dir)]
    return last + 1


def default_name(number: int | None) -> str:
    return "Extra session" if number is None else f"Session #{number}"


def set_numbering(d: Path, number: int | None = None, numbered: bool = True) -> None:
    """A session's place in the numbering: counted (number=None), a number of its own (later
    sessions continue from it), or an extra session that isn't counted (numbered=False)."""
    ss.SessionStore(Path(d)).save_meta(number=number if numbered else None, numbered=bool(numbered))


# ------------------------------------------------------------------ moving between groups

def _campaign(slug: str | None):
    if not slug:
        return None
    from .campaign import load_campaign
    return load_campaign(slug)


def _check_session(d: Path) -> Path:
    d = Path(d).resolve()
    if d.parent != ss.LOGS_DIR.resolve() or not d.name.startswith("session_") or not (d / "session.json").exists():
        raise ValueError(f"Not a session folder: {d}")
    return d


def move_session(d: Path, slug: str | None) -> bool:
    """Put a (stopped) session in another group. A number you set for it is dropped (it's
    counted in its new group); an extra session stays extra. An exported session is marked
    as changed: its next export goes to the new group's folder (the old file is kept).
    False = it was already in that group."""
    d = _check_session(d)
    store = ss.SessionStore(d)
    if (store.meta.get("campaign_slug") or None) == (slug or None):
        return False
    upd = campaign_meta(store.meta, _campaign(slug))
    upd["number"] = None
    if store.meta.get("exported_to"):
        upd["edits_pending_export"] = True
    store.save_meta(**upd)
    return True


GROUP_KEYS = ("campaign_slug", "campaign", "participants", "number", "edits_pending_export")


def group_state(d: Path) -> dict:
    """What move_session changes, to put back with restore_group (Undo)."""
    meta = ss.SessionStore(_check_session(d)).meta
    return {k: meta.get(k) for k in GROUP_KEYS}


def restore_group(d: Path, state: dict) -> None:
    ss.SessionStore(_check_session(d)).save_meta(**{k: state.get(k) for k in GROUP_KEYS})


def copy_session(d: Path, slug: str | None) -> Path:
    """Copy a session (transcript, edits, audio) into a group (or the same one). The copy is
    a session of its own: not exported yet, counted in its group. Returns its folder."""
    d = _check_session(d)
    n, dest = 1, d.with_name(d.name + "-copy")
    while dest.exists():
        n += 1
        dest = d.with_name(f"{d.name}-copy{n}")
    shutil.copytree(d, dest)
    try:
        store = ss.SessionStore(dest)
        upd = campaign_meta(store.meta, _campaign(slug))
        upd.update(number=None, exported_to=None, edits_pending_export=False)
        store.save_meta(**upd)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest
