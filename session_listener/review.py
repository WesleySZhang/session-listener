"""Post-session review: find unknown words, apply your decisions, grow the vocabulary.

UI-independent: the app's Sessions page and the terminal review (review_cli.py) both use it.
"""
from __future__ import annotations

import re
import wave
from collections import Counter
from dataclasses import dataclass, field, replace

import numpy as np

from .attribution import Line
from .campaign import Campaign
from .session_store import SessionStore, write_final
from .vocabulary import VocabFile, Vocabulary, compile_vocab, COMMON_VOCAB_PATH

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*[A-Za-z0-9]|[A-Za-z]")


@dataclass
class Occurrence:
    line_idx: int
    start: float
    end: float
    prob: float
    stream: str


@dataclass
class Candidate:
    key: str                     # lowercase form
    display: str                 # most common spelling as transcribed
    occurrences: list[Occurrence] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.occurrences)

    @property
    def min_prob(self) -> float:
        return min(o.prob for o in self.occurrences)


def _zipf(word: str) -> float:
    from wordfreq import zipf_frequency
    return zipf_frequency(word, "en")


def find_unknowns(lines: list[Line], vocab: Vocabulary, threshold: float = 2.0,
                  extra_known: set[str] | None = None) -> list[Candidate]:
    """Words that are rare in English and not yet in your vocabulary, most frequent first."""
    known = {k.lower() for k in (extra_known or set())}
    found: dict[str, Candidate] = {}
    spellings: dict[str, Counter] = {}
    for li, ln in enumerate(lines):
        for w in ln.words:
            for tok in _TOKEN.findall(w.text.replace("’", "'")):
                tok = re.sub(r"'s?$", "", tok)      # Alex's -> Alex, wizards' -> wizards
                key = tok.lower()
                if len(key) < 3 or key in known or vocab.is_known(key):
                    continue
                if _zipf(key) >= threshold:
                    continue
                c = found.setdefault(key, Candidate(key, tok))
                c.occurrences.append(Occurrence(li, w.start, w.end, w.prob, ln.stream))
                spellings.setdefault(key, Counter())[tok] += 1
    for key, c in found.items():
        c.display = spellings[key].most_common(1)[0][0]
    return sorted(found.values(), key=lambda c: (-c.count, c.key))


def context(lines: list[Line], occ: Occurrence, word: str) -> str:
    """The line containing the word, with the word marked >>like this<<."""
    text = lines[occ.line_idx].text
    return re.sub(rf"(?<!\w)({re.escape(word)})(?!\w)", r">>\1<<", text, count=1, flags=re.IGNORECASE)


def audio_clip(store: SessionStore, occ: Occurrence, pad: float = 1.5) -> tuple[np.ndarray, int] | None:
    """Audio around an occurrence from the 16 kHz review recording (None if not kept)."""
    path, pos = store.audio_for(occ.stream, occ.start - store.meta["t0"])
    if not path.exists():
        return None
    with wave.open(str(path)) as w:
        sr = w.getframerate()
        a = max(0, int((pos - pad) * sr))
        b = min(w.getnframes(), int((pos + (occ.end - occ.start) + pad) * sr))
        if b <= a:
            return None
        w.setpos(a)
        data = np.frombuffer(w.readframes(b - a), dtype=np.int16)
    return data, sr


# ------------------------------------------------------------------ decisions

KEEP, CORRECT, IGNORE, SKIP = "keep", "correct", "ignore", "skip"


@dataclass
class Decision:
    candidate: Candidate
    action: str                  # keep | correct | ignore | skip
    correction: str = ""         # for CORRECT


def apply_decisions(decisions: list[Decision], campaign_vocab: VocabFile) -> None:
    """Record decisions in the campaign vocabulary (not yet saved)."""
    for d in decisions:
        if d.action == KEEP:
            campaign_vocab.add_word(d.candidate.display)
        elif d.action == IGNORE:
            if d.candidate.key not in {w.lower() for w in campaign_vocab.ignore}:
                campaign_vocab.ignore.append(d.candidate.key)
        elif d.action == CORRECT and d.correction.strip():
            right = d.correction.strip()
            if right.lower() != d.candidate.key:
                campaign_vocab.replacements[d.candidate.key] = right
            campaign_vocab.add_word(right)


def corrected(lines: list[Line], vocab: Vocabulary) -> list[Line]:
    """Copy of the (raw) transcript with the vocabulary's replacements applied once.

    lines.jsonl keeps the raw Whisper text; replacements are applied only here, so
    re-reviewing a session never applies a replacement twice."""
    out = []
    for ln in lines:
        if ln.final:             # edited text is stored as shown: applying again would double
            out.append(replace(ln, words=list(ln.words), speakers=list(ln.speakers)))
            continue
        words = [replace(w, text=vocab.apply(w.text, [w])) for w in ln.words]
        out.append(replace(ln, text=vocab.apply(ln.text, ln.words), words=words, speakers=list(ln.speakers)))
    return out


def apply_spot_fixes(lines: list[Line], store: SessionStore) -> list[Line]:
    """One-spot fixes made while recording (fixes.jsonl), on the transcript as shown (after
    the vocabulary's corrections). A fixed word gets the line's timing for its old words."""
    from .vocab_edit import clean_word, fix_once
    fixes = store.spot_fixes()
    if not fixes:
        return lines
    t0 = store.meta["t0"]
    gone = {(f.get("stream"), round(float(f.get("start", 0)), 3)) for f in fixes if f.get("remove")}
    out = [ln for ln in lines if (ln.stream, round(ln.start - t0, 3)) not in gone]     # lines you removed
    for f in fixes:
        if f.get("remove"):
            continue
        st = t0 + float(f.get("start", 0))
        i = next((i for i, ln in enumerate(out) if ln.stream == f.get("stream")
                  and abs(ln.start - st) < 0.002), None)
        if i is None:
            continue
        ln = out[i]
        new = fix_once(ln.text, f.get("heard", ""), f.get("should", ""), int(f.get("at", 0)))
        if new is None:
            continue
        words = list(ln.words)
        heard = clean_word(f.get("heard", "")).lower().split()
        toks = [clean_word(w.text).lower() for w in words]
        runs = [k for k in range(len(toks) - len(heard) + 1) if toks[k:k + len(heard)] == heard] if heard else []
        if runs:                                          # the word timings follow the text
            before = len(re.findall(r"[\w][\w'\-]*", ln.text[:int(f.get("at", 0))]))
            k = min(runs, key=lambda k: abs(k - before))
            a, b = words[k], words[k + len(heard) - 1]
            lead = " " if a.text.startswith(" ") else ""
            words[k:k + len(heard)] = [replace(a, end=b.end, text=lead + " ".join(f["should"].split()), prob=1.0)]
        out[i] = replace(ln, text=new, words=words, speakers=list(ln.speakers))
    return out


def session_vocabulary(campaign_vocab: VocabFile | None) -> Vocabulary:
    files = [campaign_vocab] if campaign_vocab is not None else []
    files.append(VocabFile.load(COMMON_VOCAB_PATH))
    return compile_vocab(*files)


def relabel(lines: list[Line], meta: dict, campaign: Campaign | None) -> list[Line]:
    """Speaker labels from the campaign's CURRENT character list (characters added during or
    after the session apply to the whole transcript); without a mapping, the character recorded
    with the session is kept. Lines of unknown people keep their label."""
    people = meta.get("participants", {})
    self_id = meta.get("self_id")

    def one(uid: str) -> str | None:
        if uid == "me":
            uid = self_id or ""
        p = people.get(uid)
        if not p:
            return None
        ch = (campaign.character_for(uid, p.get("username")) if campaign else None) or p.get("character")
        return f"{ch} ({p['name']})" if ch else p.get("name")

    out = []
    for ln in lines:
        labels = [one(u) for u in ln.speakers]
        out.append(replace(ln, label=" + ".join(labels)) if labels and all(labels) else ln)
    return out


def _update_participants(store: SessionStore, campaign: Campaign | None) -> None:
    if not campaign or not store.meta.get("participants"):
        return
    people = {k: dict(v) for k, v in store.meta["participants"].items()}
    for uid, p in people.items():
        ch = campaign.character_for(uid, p.get("username"))
        if ch:
            p["character"] = ch
    if people != store.meta["participants"]:
        store.save_meta(participants=people)


def finalize(store: SessionStore, lines: list[Line], campaign: Campaign | None,
             campaign_vocab: VocabFile | None, export_dir: str | None, keep_audio: bool):
    """Save vocabulary, rewrite transcript with all fixes, export, clean up audio."""
    final = relabel(apply_spot_fixes(corrected(lines, session_vocabulary(campaign_vocab)), store),
                    store.meta, campaign)
    _update_participants(store, campaign)
    if campaign_vocab is not None:
        used = {tok.lower() for ln in final for tok in _TOKEN.findall(ln.text)}
        campaign_vocab.promote(used)
        campaign_vocab.save()
    md, exported = write_final(store, final, campaign.name if campaign else None, export_dir)
    if not keep_audio:
        for f in store.dir.glob("audio_*.wav"):
            f.unlink(missing_ok=True)
    store.save_meta(reviewed=True, edits_pending_export=False)
    return md, exported


# ------------------------------------------------------------------ one review, start to finish

@dataclass
class ReviewSession:
    """Everything a review UI (terminal or GUI) needs for one session."""
    store: SessionStore
    lines: list[Line]              # as recorded, or as you edited it (vocabulary not applied)
    shown: list[Line]              # with the current vocabulary applied (for display/context)
    campaign: Campaign | None
    vocab_file: VocabFile          # where decisions go: the campaign's, else the common file
    candidates: list[Candidate]

    def context(self, occ: Occurrence, word: str) -> str:
        return context(self.shown, occ, word)

    def audio(self, occ: Occurrence, pad: float = 1.5):
        return audio_clip(self.store, occ, pad)


def export_dir_for(cfg: dict, campaign: Campaign | None) -> str | None:
    if campaign and campaign.wiki_raw_dir:
        return campaign.wiki_raw_dir
    return cfg["export"]["wiki_raw_dir"] or None


def prepare_review(cfg: dict, session_dir) -> ReviewSession:
    from pathlib import Path
    from .campaign import load_campaign
    from .vocabulary import load_vocabulary
    store = SessionStore(Path(session_dir))
    lines = store.load_transcript()      # your edits, if any
    seen: set[tuple] = set()
    twice = False                       # the same line once per person (an echo taken for a tie)
    for ln in lines:
        k = (ln.stream, round(ln.start, 3), round(ln.end, 3), ln.text)
        twice = twice or (k in seen and not ln.final)
        seen.add(k)
    if twice or any(len(ln.speakers) > 1 for ln in lines):   # older sessions: fix the attribution
        from .attribution import drop_echo_copies, split_shared, timeline_from_events
        off = float(((cfg.get("attribution") or {}).get("latency_offset_ms") or 0)) / 1000
        tl = timeline_from_events(store._dicts("speaking.jsonl"), store.meta["t0"], off)
        lines = drop_echo_copies(split_shared(lines, tl), tl)
    slug = store.meta.get("campaign_slug")
    campaign = None
    if slug:
        try:
            campaign = load_campaign(slug)
        except FileNotFoundError:
            campaign = None
    vocab = load_vocabulary(campaign.vocab_path if campaign else None)
    known: set[str] = set()
    for p in store.meta.get("participants", {}).values():
        for v in (p.get("name"), p.get("username"), p.get("character")):
            if v:
                known.add(v.lower())
                known |= {part.lower() for part in v.split()}
    if campaign:
        for ch in campaign.characters.values():
            known |= {part.lower() for part in ch.split()}
    shown = relabel(apply_spot_fixes(corrected(lines, vocab), store), store.meta, campaign)
    cands = find_unknowns(shown, vocab, cfg["review"]["unknown_threshold"], known)
    vf = campaign.vocab_file() if campaign else VocabFile.load(COMMON_VOCAB_PATH)
    return ReviewSession(store, lines, shown, campaign, vf, cands)


def complete_review(rs: ReviewSession, decisions: list[Decision], cfg: dict):
    """Save decisions to the vocabulary, write + export the transcript. Returns (md, exported)."""
    apply_decisions(decisions, rs.vocab_file)
    return finalize(rs.store, rs.lines, rs.campaign, rs.vocab_file, export_dir_for(cfg, rs.campaign),
                    keep_audio=cfg["audio"]["save_audio"])
