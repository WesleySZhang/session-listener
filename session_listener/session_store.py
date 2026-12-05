"""On-disk session: crash-safe draft while recording, final transcript after review.

logs/session_<date>/
  session.json        metadata (campaign, times, participants, model)
  lines.jsonl         draft lines as they were transcribed (appended live)
  edited.jsonl        your edits in the Sessions page (same format; replaces the lines it covers)
  fixes.jsonl         one-spot fixes made while recording (applied when read / exported)
  speaking.jsonl      raw Discord speaking events
  audio_mic.wav       16 kHz review audio (deleted after review unless save_audio)
  audio_discord.wav
  audio_mic_p2.wav    ... one pair per extra "part" (listener restarted during the same call)
  transcript.md       final, after review   (also exported to the wiki raw folder)
  transcript.jsonl    final, after review

Times on disk are seconds since the session started (wall clock across parts). In memory,
lines use the session's "virtual clock": meta t0 + those seconds, so wall(t) works for
every part even after a reboot (perf_counter restarts, the wall clock doesn't).
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from .attribution import Line
from .transcriber import Word


EDITED = "edited.jsonl"
SPOT_FIXES = "fixes.jsonl"     # fixes made to one spot (not the vocabulary) while it was recording


class SessionStore:
    def __init__(self, path: Path):
        self.dir = Path(path)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta_path = self.dir / "session.json"
        self.meta: dict = json.loads(self.meta_path.read_text("utf-8")) if self.meta_path.exists() else {}
        self._lock = threading.Lock()
        # Live clock of the part being recorded: rel(t) = part_offset + (t - part_t0)
        self.part_t0 = self.meta.get("t0", 0.0)
        self.part_offset = 0.0
        self.audio_suffix = ""
        self.elapsed_before = 0.0   # seconds recorded before this part (pauses not counted)

    def begin_part(self, t0: float, wall0: float, **meta) -> None:
        """Start recording into this session (new, or resumed after a restart)."""
        with self._lock:
            parts = self.meta.setdefault("parts", [])
            part = {}
            if "t0" not in self.meta:          # brand-new session
                self.meta.update(t0=t0, wall0=wall0)
                offset, suffix = 0.0, ""
            else:                              # resumed: continue the session's timeline
                if not parts:                  # recorded before parts existed: that was part 1
                    parts.append({"offset": 0.0, "wall0": self.meta["wall0"], "audio": ""})
                # When the previous part stopped: the start of the pause shown in the transcript.
                paused = min(self.meta.get("wall_end") or self.last_activity(), wall0)
                part["paused_at"] = round(paused, 3)
                offset = wall0 - self.meta["wall0"]
                suffix = f"_p{len(parts) + 1}"
                self.meta["reviewed"] = False  # new material: review (and re-export) again
                self.meta.pop("wall_end", None)
            parts.append({"offset": round(offset, 3), "wall0": wall0, "audio": suffix, **part})
            self.elapsed_before = max(0.0, offset - sum(b - a for _o, a, b in pauses(self.meta)))
            self.meta.update(meta)
            self.part_t0, self.part_offset, self.audio_suffix = t0, offset, suffix
            self._write_meta()

    def audio_path(self, stream: str) -> Path:
        return self.dir / f"audio_{stream}{self.audio_suffix}.wav"

    def rel(self, t: float) -> float:
        """Live perf_counter time -> seconds since session start."""
        return self.part_offset + (t - self.part_t0)

    def _write_meta(self) -> None:
        tmp = self.meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.meta, indent=2, ensure_ascii=False), "utf-8")
        os.replace(tmp, self.meta_path)

    # ------------------------------------------------ writing (live)
    def save_meta(self, **updates) -> None:
        with self._lock:
            self.meta.update(updates)
            if "t0" in updates and not self.meta.get("parts"):
                self.part_t0 = updates["t0"]   # session set up by hand (tools/tests): one part
            self._write_meta()

    def add_participant(self, key: str, info: dict) -> None:
        with self._lock:
            self.meta.setdefault("participants", {})[key] = info
            self._write_meta()

    def append_line(self, line: Line) -> None:
        """line has live (perf_counter) times of the current part."""
        self._append("lines.jsonl", line_to_dict(line, self.part_t0 - self.part_offset))

    def append_speaking(self, user_id: str, kind: str, t: float) -> None:
        self._append("speaking.jsonl", {"user_id": user_id, "kind": kind, "t": round(self.rel(t), 3)})

    def _append(self, name: str, obj: dict) -> None:
        with self._lock, open(self.dir / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    # ------------------------------------------------ reading
    def load_lines(self, name: str = "lines.jsonl") -> list[Line]:
        p = self.dir / name
        if not p.exists():
            return []
        t0 = self.meta["t0"]
        lines = [dict_to_line(json.loads(s), t0) for s in p.read_text("utf-8").splitlines() if s.strip()]
        lines.sort(key=lambda ln: ln.start)
        return lines

    def _dicts(self, name: str) -> list[dict]:
        p = self.dir / name
        if not p.exists():
            return []
        return [json.loads(s) for s in p.read_text("utf-8").splitlines() if s.strip()]

    @property
    def edited_path(self) -> Path:
        return self.dir / EDITED

    def raw_count(self) -> int:
        """Lines recorded so far (in file order; edits record how many they include)."""
        return len(self._dicts("lines.jsonl"))

    def has_edits(self) -> bool:
        return self.edited_path.exists() or (self.dir / SPOT_FIXES).exists()

    def load_transcript(self) -> list[Line]:
        """The transcript to read and export: the user's edited version if there is one (in
        their order), followed by any lines recorded after it was made (a continued session);
        otherwise the recorded lines."""
        if not self.edited_path.exists():
            return self.load_lines()
        t0 = self.meta["t0"]
        edited = [dict_to_line(d, t0) for d in self._dicts(EDITED)]
        for ln in edited:
            ln.final = True      # already as you want it: corrections were applied when shown
        base = int(self.meta.get("edited_base") or 0)
        newer = sorted((dict_to_line(d, t0) for d in self._dicts("lines.jsonl")[base:]), key=lambda ln: ln.start)
        return edited + newer

    def save_edits(self, dicts: list[dict], raw_count: int) -> None:
        """Replace the edited transcript (dicts in lines.jsonl format, session-relative times)."""
        tmp = self.edited_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(d, ensure_ascii=False) + "\n" for d in dicts), "utf-8")
        os.replace(tmp, self.edited_path)
        self.save_meta(edited_base=raw_count, edits_pending_export=True)

    def discard_edits(self) -> None:
        """Back to the recorded transcript. The edits are kept once as edited.bak.jsonl."""
        if self.edited_path.exists():
            os.replace(self.edited_path, self.dir / "edited.bak.jsonl")
        if (self.dir / SPOT_FIXES).exists():
            os.replace(self.dir / SPOT_FIXES, self.dir / "fixes.bak.jsonl")
        self.save_meta(edited_base=None, edits_pending_export=False)

    # ------------------------------------------------ one-spot fixes (while recording)
    def add_spot_fix(self, stream: str, start: float, heard: str, should: str, at: int) -> None:
        """A fix to one spot of one line (start: session seconds; at: character in the line).
        Kept beside the recording (lines.jsonl is never rewritten while it's being appended)."""
        self._append(SPOT_FIXES, {"stream": stream or "discord", "start": round(float(start), 3),
                                  "heard": heard, "should": should, "at": int(at)})

    def spot_fixes(self) -> list[dict]:
        return self._dicts(SPOT_FIXES)

    def remove_line(self, stream: str, start: float) -> None:
        """Hide one line (e.g. a faint sound that wasn't speech). Kept beside the recording like
        a spot fix: works while recording; Restore original brings it back."""
        self._append(SPOT_FIXES, {"stream": stream or "discord", "start": round(float(start), 3), "remove": True})

    def unremove_line(self, stream: str, start: float) -> None:
        """Undo remove_line."""
        key = (stream or "discord", round(float(start), 3))
        fixes = self.spot_fixes()
        keep = [f for f in fixes if not (f.get("remove") and (f.get("stream"), round(float(f.get("start", 0)), 3)) == key)]
        if len(keep) == len(fixes):
            return
        p = self.dir / SPOT_FIXES
        with self._lock:
            if keep:
                tmp = p.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(f, ensure_ascii=False) + "\n" for f in keep), "utf-8")
                os.replace(tmp, p)
            else:
                p.unlink(missing_ok=True)

    def drop_spot_fixes(self, keys: set[tuple[str, float]]) -> None:
        """Forget fixes for these lines ((stream, start)): they're now saved in edited.jsonl."""
        fixes = self.spot_fixes()
        keep = [f for f in fixes if (f.get("stream"), round(float(f.get("start", 0)), 3)) not in keys]
        if len(keep) == len(fixes):
            return
        p = self.dir / SPOT_FIXES
        with self._lock:
            if keep:
                tmp = p.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(f, ensure_ascii=False) + "\n" for f in keep), "utf-8")
                os.replace(tmp, p)
            else:
                p.unlink(missing_ok=True)

    def wall(self, t: float) -> datetime:
        return datetime.fromtimestamp(self.meta["wall0"] + (t - self.meta["t0"]))

    @property
    def reviewed(self) -> bool:
        # Set as the very last step of finalize (after a successful export); a resumed
        # session clears it again.
        return bool(self.meta.get("reviewed"))

    def last_activity(self) -> float:
        """Wall time of the last thing recorded (works after a crash too). Once the session
        has stopped (wall_end), later writes to session.json (edits, export) don't count: an old
        session you edit today must not look like the call you just left."""
        files = [self.dir / n for n in ("lines.jsonl", "speaking.jsonl")]
        if not self.meta.get("wall_end"):
            files.append(self.meta_path)
        return max([f.stat().st_mtime for f in files if f.exists()] + [self.meta.get("wall_end") or 0])

    def audio_for(self, stream: str, rel: float) -> tuple[Path, float]:
        """(review WAV file, seconds into it) for a session-relative time."""
        parts = self.meta.get("parts") or [{"offset": 0.0, "audio": ""}]
        part = parts[0]
        for p in parts:
            if p["offset"] <= rel:
                part = p
        return self.dir / f"audio_{stream}{part['audio']}.wav", rel - part["offset"]


def pauses(meta: dict) -> list[tuple[float, float, float]]:
    """(session seconds where recording went on again, wall time it paused, wall time it went on)
    for each time the session was stopped and continued."""
    out = []
    for part in (meta.get("parts") or [])[1:]:
        if "paused_at" in part:
            out.append((float(part["offset"]), float(part["paused_at"]), float(part["wall0"])))
    return out


def pause_text(paused: float, resumed: float) -> str:
    """Note text like 'Paused 14:40–14:45 · 5 min' (shown in the transcript)."""
    secs = max(0, round(resumed - paused))
    if secs < 60:
        dur = f"{secs} s"
    elif secs < 3600:
        dur = f"{round(secs / 60)} min"
    else:
        dur = f"{secs // 3600} h {round(secs % 3600 / 60)} min"
    a, b = datetime.fromtimestamp(paused), datetime.fromtimestamp(resumed)
    return f"Paused {a:%H:%M}–{b:%H:%M} · {dur}"


def mark_pauses(lines: list[dict], meta: dict) -> list[dict]:
    """Put each pause's note on the first line recorded after it (line dicts with "start" in
    session seconds). Notes already on lines (e.g. saved with edits) are replaced."""
    for ln in lines:
        ln.pop("pause", None)
    for off, a, b in pauses(meta):
        nxt = next((ln for ln in lines if isinstance(ln.get("start"), (int, float))
                    and ln["start"] >= off - 0.5), None)
        if nxt is not None:
            nxt["pause"] = pause_text(a, b)
    return lines


def line_to_dict(ln: Line, t0: float) -> dict:
    return {
        "start": round(ln.start - t0, 3), "end": round(ln.end - t0, 3),
        "speaker": ln.label, "speaker_ids": ln.speakers, "stream": ln.stream,
        "text": ln.text, "confidence": round(ln.confidence, 3),
        "words": [[round(w.start - t0, 3), round(w.end - t0, 3), w.text, round(w.prob, 3)] for w in ln.words],
        **({"faint": True} if getattr(ln, "faint", False) else {}),
    }


def dict_to_line(d: dict, t0: float) -> Line:
    words = [Word(s + t0, e + t0, txt, p) for s, e, txt, p in d.get("words", [])]
    return Line(d["stream"], d["speaker_ids"], d["speaker"], d["start"] + t0, d["end"] + t0,
                d["text"], d["confidence"], words, faint=bool(d.get("faint")))


# ------------------------------------------------------------------ final output

def _yaml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # JSON strings are valid YAML scalars


def render_markdown(store: SessionStore, lines: list[Line], campaign_name: str | None) -> str:
    m = store.meta
    start = datetime.fromtimestamp(m["wall0"])
    # No wall_end = the app crashed mid-session: use the last transcribed line instead.
    wall_end = m.get("wall_end") or max([m["wall0"]] + [store.wall(ln.end).timestamp() for ln in lines])
    end = datetime.fromtimestamp(wall_end)
    dur = timedelta(seconds=round(wall_end - m["wall0"]))
    fm = ["---", "type: session-transcript"]
    if campaign_name:
        fm.append(f"campaign: {_yaml_str(campaign_name)}")
    fm += [
        f"date: {start:%Y-%m-%d}",
        f"start: {start:%Y-%m-%dT%H:%M:%S}",
        f"end: {end:%Y-%m-%dT%H:%M:%S}",
        f"duration: {_yaml_str(str(dur))}",
    ]
    parts = m.get("participants", {})
    if parts:
        fm.append("participants:")
        for p in parts.values():
            fm.append(f"  - name: {_yaml_str(p.get('name', ''))}")
            if p.get("username"):
                fm.append(f"    discord: {_yaml_str(p['username'])}")
            if p.get("character"):
                fm.append(f"    character: {_yaml_str(p['character'])}")
    fm += [
        f"transcriber: {_yaml_str('faster-whisper ' + m.get('model', '?') + ' (local)')}",
        "source: session-listener",
        "note: Automatic transcript. Speaker labels come from Discord voice activity; words may be misheard.",
        "---",
        "",
        f"# {campaign_name + ' - ' if campaign_name else ''}Session {start:%Y-%m-%d}",
        "",
        "",
    ]

    body = []
    prev: Line | None = None
    todo = sorted(pauses(store.meta))
    t0 = store.meta["t0"]
    for ln in lines:
        if not ln.text.strip():
            continue
        if todo and ln.start - t0 >= todo[0][0] - 0.5:
            while len(todo) > 1 and ln.start - t0 >= todo[1][0] - 0.5:   # pauses with nothing between
                todo.pop(0)
            _o, a, b = todo.pop(0)
            body.append(f"*({pause_text(a, b)})*")
            prev = None
        # Merge consecutive lines of the same speaker separated by a short pause.
        if prev and prev.label == ln.label and ln.start - prev.end < 1.5 and body:
            body[-1] += " " + ln.text.strip()
        else:
            body.append(f"[{store.wall(ln.start):%H:%M:%S}] **{ln.label}:** {ln.text.strip()}")
        prev = ln
    return "\n".join(fm) + "\n\n".join(body) + "\n"


def write_final(store: SessionStore, lines: list[Line], campaign_name: str | None,
                export_dir: str | None) -> tuple[Path, Path | None]:
    """Export to the wiki first, then write transcript.md LAST: its existence marks the
    session as reviewed, so a failed export (drive missing, access denied) leaves the
    session to be offered again. Sessions without any speech are not exported."""
    md = render_markdown(store, lines, campaign_name)
    exported = None
    if export_dir and any(ln.text.strip() for ln in lines):
        out = Path(export_dir).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        start = datetime.fromtimestamp(store.meta["wall0"])
        prev = store.meta.get("exported_to")
        if prev and Path(prev).parent.resolve() == out.resolve():
            # Same session reviewed again (e.g. resumed after a restart): update its own file.
            exported = Path(prev)
        else:
            stem = f"{start:%Y-%m-%d}_{store.meta.get('campaign_slug') or 'session'}"
            exported = out / f"{stem}.md"
            n = 2
            while exported.exists():  # never overwrite another session's transcript
                exported = out / f"{stem}_{n}.md"
                n += 1
        exported.write_text(md, "utf-8")
        store.save_meta(exported_to=str(exported))

    with open(store.dir / "transcript.jsonl", "w", encoding="utf-8") as f:
        for ln in lines:
            d = line_to_dict(ln, store.meta["t0"])
            d["time"] = f"{store.wall(ln.start):%H:%M:%S}"
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    tmp = store.dir / "transcript.md.tmp"
    tmp.write_text(md, "utf-8")
    os.replace(tmp, store.dir / "transcript.md")
    return store.dir / "transcript.md", exported


# ------------------------------------------------------------------ finding sessions

from .paths import DATA  # noqa: E402

LOGS_DIR = DATA / "logs"


def list_sessions() -> list[Path]:
    """Session folders, newest first."""
    if not LOGS_DIR.exists():
        return []
    return sorted((d for d in LOGS_DIR.glob("session_*") if (d / "session.json").exists()), reverse=True)


def pending_sessions() -> list[Path]:
    """Sessions recorded but not reviewed yet (newest first). Empty sessions are skipped."""
    out = []
    for d in list_sessions():
        st = SessionStore(d)
        if not st.reviewed and (d / "lines.jsonl").exists():
            out.append(d)
    return out


def find_resumable(campaign_slug: str | None, channel_id: str | None, within_s: float) -> Path | None:
    """The session to continue after a restart: same campaign, same voice channel (when both
    are known), active within the last `within_s` seconds and not reviewed yet (a reviewed
    session was finished on purpose; a new recording starts a new session)."""
    import time
    for d in list_sessions():
        st = SessionStore(d)
        if time.time() - st.last_activity() > within_s:
            return None          # sorted newest first: everything after this is older
        if st.meta.get("campaign_slug") != campaign_slug:
            continue
        if st.reviewed:
            continue             # finished and exported: the call it belonged to is over
        prev = st.meta.get("channel_id")
        if prev and channel_id and prev != channel_id:
            continue
        return d
    return None
