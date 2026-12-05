"""Assign transcribed Discord words to whoever Discord said was speaking at that time."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable

from .transcriber import Segment, Word

UNATTRIBUTED = "?"


@dataclass
class Line:
    stream: str                 # "mic" | "discord"
    speakers: list[str]         # user ids (or "me" / "?")
    label: str                  # e.g. "Alex (alex.b)"
    start: float                # shared-clock seconds
    end: float
    text: str
    confidence: float
    words: list[Word] = field(default_factory=list)
    final: bool = False         # text you edited in Sessions: vocabulary fixes are not re-applied
    faint: bool = False         # a faint sound the transcriber wasn't sure of (maybe not speech)


class SpeakerTimeline:
    """Speaking intervals per user, from RPC SPEAKING_START/STOP (thread-safe)."""

    def __init__(self, latency_offset_s: float = 0.0, pad_s: float = 0.15, nearest_s: float = 1.0):
        self.offset = latency_offset_s
        self.pad = pad_s
        self.nearest_s = nearest_s
        self._iv: dict[str, list[list[float | None]]] = {}
        self._lock = threading.Lock()

    def event(self, user_id: str, kind: str, t: float) -> None:
        # Events are shifted by the offset to line up with the audio timeline.
        t = t - self.offset
        with self._lock:
            ivs = self._iv.setdefault(user_id, [])
            if kind == "start":
                if not ivs or ivs[-1][1] is not None:
                    ivs.append([t, None])
            elif ivs and ivs[-1][1] is None:
                ivs[-1][1] = t

    def speakers_at(self, t: float) -> list[str]:
        out = []
        with self._lock:
            for uid, ivs in self._iv.items():
                for s, e in reversed(ivs):
                    end = float("inf") if e is None else e
                    if s - self.pad <= t <= end + self.pad:
                        out.append(uid)
                        break
                    if end + self.pad < t:
                        break
        return sorted(out)

    def coverage(self, uid: str, a: float, b: float) -> float:
        """Seconds of [a, b] during which uid's speaking light was on."""
        total = 0.0
        with self._lock:
            for s, e in self._iv.get(uid, []):
                end = float("inf") if e is None else e
                total += max(0.0, min(b, end) - max(a, s))
        return total

    def onset(self, uid: str, t: float) -> float | None:
        """When uid's speaking light that covers t came on."""
        with self._lock:
            for s, e in reversed(self._iv.get(uid, [])):
                if s - self.pad <= t <= (float("inf") if e is None else e) + self.pad:
                    return s
        return None

    def nearest(self, t: float) -> str | None:
        best, best_d = None, self.nearest_s
        with self._lock:
            for uid, ivs in self._iv.items():
                for s, e in ivs:
                    end = float("inf") if e is None else e
                    d = 0.0 if s <= t <= end else min(abs(t - s), abs(t - end))
                    if d < best_d:
                        best, best_d = uid, d
        return best


def _segment_words(seg: Segment) -> list[Word]:
    if seg.words:
        return seg.words
    return [Word(seg.start, seg.end, " " + seg.text, seg.confidence)]


# Overlap: the person whose speaking light covered the word at least this many times
# longer than anyone else's gets it alone (per word; whole overlapping runs: TIE_RATIO).
DOMINANCE = 2.0
# Lines are never labelled "A + B": two people talking at once are almost always saying
# different things. A run of words where several lights were on goes to whoever's light covered
# it longest; only a real tie (within this ratio) means they said it together, and then each of
# them gets the line ("yeah!" said by both shows twice, once per person).
TIE_RATIO = 1.25
# ... but a near-tie is usually an echo, not two people: someone's speakers play the talker's
# voice into their own mic, so their light comes on too, a little LATER (the sound has to reach
# them and come back: well over 60 ms). So a tie goes to the light that came on first; only
# lights that came on within ECHO_GAP_S of each other count as really saying it together.
ECHO_GAP_S = 0.06
# With Discord connected, a segment where fewer than this share of words fall while
# someone's speaking light is on is not voice (join/leave sounds, noise -> Whisper
# hallucinations like "Thank you for watching!") and is dropped.
MIN_VOICED = 0.5


# A "phrase" is a run of words with no audible break: no pause, no punctuation, no new
# capitalised sentence. One person says it, so a speaker change inside one is suspect.
PHRASE_GAP_S = 0.3
# Whisper tends to time the first word(s) of a phrase too early, onto whatever noise came
# before. If the person who finishes a phrase lit up this soon after it "began", it's theirs.
EARLY_S = 0.75


def _join_tokens(tokens: list[Word]) -> list[list[Word]]:
    """Group Whisper tokens into whole words ("tie" + "-in" is one word)."""
    units: list[list[Word]] = []
    for w in tokens:
        if units and w.text and not w.text[0].isspace():
            units[-1].append(w)
        else:
            units.append([w])
    return units


def _is_break(prev: Word, nxt: Word) -> bool:
    if nxt.start - prev.end > PHRASE_GAP_S:
        return True
    if prev.text.rstrip().endswith((".", "?", "!", ",", ";", ":", "…")):
        return True
    t = nxt.text.strip()
    return t[:1].isupper() and t != "I" and not t.startswith(("I'", "I’"))


def _settle_overlaps(labels: list[tuple[str, ...]], breaks: list[bool]) -> None:
    """Give each run of "A + B" words to a neighbouring single speaker who is one of them,
    so a sentence isn't chopped up (A: said | A + B: anything for | A: a).

    Between two different people it is a handover: the words go to the new speaker (the old
    one's light lingers after they stop), unless only the old one's side is the same phrase.
    breaks[i] = there is a phrase break before word i."""
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(labels):
            j = i + 1
            while j < len(labels) and labels[j] == labels[i]:
                j += 1
            lab = labels[i]
            if len(lab) > 1:
                sides = []                       # (same phrase, is the right side, speaker)
                for k, edge, right in ((i - 1, i, False), (j, j, True)):
                    if 0 <= k < len(labels) and len(labels[k]) == 1 and labels[k][0] in lab:
                        sides.append((not breaks[edge], right, labels[k]))
                if sides:
                    labels[i:j] = [max(sides)[2]] * (j - i)
                    changed = True
            i = j


def _claim_early_words(labels: list[tuple[str, ...]], words: list[Word], breaks: list[bool],
                       timeline: SpeakerTimeline) -> None:
    """Within one phrase, if the speaker who finishes it lit up just after it began and
    everyone credited with the earlier words had gone quiet before it ended, it is all theirs."""
    a = 0
    for b in range(1, len(words) + 1):
        if b < len(words) and not breaks[b]:
            continue
        last = labels[b - 1]
        others = {u for lab in labels[a:b] for u in lab} - set(last)
        if len(last) == 1 and others:
            start, end = words[a].start, words[b - 1].end
            mid = (words[b - 1].start + end) / 2
            onset = timeline.onset(last[0], mid)
            if (onset is not None and onset - start <= EARLY_S
                    and not others & set(timeline.speakers_at(mid))):
                labels[a:b] = [last] * (b - a)
        a = b


def pick_speakers(cands, a: float, b: float, timeline: SpeakerTimeline) -> list[str]:
    """Who said the words between a and b, of the people whose lights were on: whoever's light
    covered it clearly longest; on a near-tie, whoever's light came on first (a later one is
    usually an echo). Several people only if their lights came on at practically the same time."""
    cands = list(dict.fromkeys(cands))
    if len(cands) < 2:
        return cands
    pad = timeline.pad
    cov = sorted(((timeline.coverage(u, a - pad, b + pad), u) for u in cands), key=lambda x: (-x[0], x[1]))
    if cov[0][0] > 0 and cov[0][0] >= TIE_RATIO * cov[1][0]:
        return [cov[0][1]]
    tied = [u for c, u in cov if c >= cov[0][0] / TIE_RATIO] or cands
    on = {u: timeline.onset(u, (a + b) / 2) for u in tied}
    known = sorted((t, u) for u, t in on.items() if t is not None)
    if not known:
        return [cov[0][1]]
    first = known[0][0]
    return [u for t, u in known if t - first <= ECHO_GAP_S]


def _resolve_shared(labels: list[tuple[str, ...]], words: list[Word], timeline: SpeakerTimeline) -> None:
    """Each run of words still credited to several people goes to the one whose light covered
    the run longest. A real tie stays shared (the caller gives each of them the line)."""
    i = 0
    while i < len(labels):
        j = i + 1
        while j < len(labels) and labels[j] == labels[i]:
            j += 1
        lab = labels[i]
        if len(lab) > 1:
            labels[i:j] = [tuple(pick_speakers(lab, words[i].start, words[j - 1].end, timeline))] * (j - i)
        i = j


def attribute(seg: Segment, timeline: SpeakerTimeline, label_for: Callable[[list[str]], str],
              me_label: str, require_voice: bool = False) -> list[Line]:
    """Turn one transcribed segment into one or more speaker-labelled lines.

    require_voice: drop Discord segments that mostly fall outside everyone's speaking
    events (only meaningful while Discord RPC is connected)."""
    if seg.stream == "mic":
        return [Line("mic", ["me"], me_label, seg.start, seg.end, seg.text, seg.confidence, list(seg.words),
                     faint=getattr(seg, "faint", False))]

    units = _join_tokens(_segment_words(seg))
    words = [Word(u[0].start, u[-1].end, "".join(w.text for w in u), sum(w.prob for w in u) / len(u))
             for u in units]
    if require_voice:
        voiced = sum(bool(timeline.speakers_at((w.start + w.end) / 2)) for w in words)
        if voiced < MIN_VOICED * len(words):
            return []
    labels: list[tuple[str, ...]] = []
    for w in words:
        who = timeline.speakers_at((w.start + w.end) / 2)
        if len(who) > 1:
            pad = timeline.pad
            cov = sorted(((timeline.coverage(u, w.start - pad, w.end + pad), u) for u in who), reverse=True)
            if cov[0][0] >= DOMINANCE * cov[1][0]:
                who = [cov[0][1]]
        if not who:
            n = timeline.nearest((w.start + w.end) / 2)
            who = [n] if n else [UNATTRIBUTED]
        labels.append(tuple(who))

    breaks = [i == 0 or _is_break(words[i - 1], w) for i, w in enumerate(words)]
    _settle_overlaps(labels, breaks)

    # Smooth single-word flips (A A B A -> A A A A): usually event jitter, not a real turn.
    for i in range(1, len(labels) - 1):
        if labels[i - 1] == labels[i + 1] != labels[i] and (words[i].end - words[i].start) < 0.6:
            labels[i] = labels[i - 1]

    _claim_early_words(labels, words, breaks, timeline)
    _resolve_shared(labels, words, timeline)

    lines: list[Line] = []
    run: list[int] = []
    for i in range(len(words) + 1):
        if run and (i == len(words) or labels[i] != labels[run[0]]):
            ws = [w for j in run for w in units[j]]
            speakers = list(labels[run[0]])
            text = "".join(w.text for w in ws).strip()
            conf = sum(w.prob for w in ws) / len(ws)
            for who in speakers:                   # a tie: the same words once per person
                lines.append(Line("discord", [who], label_for([who]), ws[0].start, ws[-1].end,
                                  text, conf if seg.words else seg.confidence, list(ws),
                                  faint=getattr(seg, "faint", False)))
            run = []
        if i < len(words):
            run.append(i)
    return lines


def timeline_from_events(events: list[dict], t0: float, latency_offset_s: float = 0.0) -> SpeakerTimeline:
    """Rebuild a session's speaking lights from speaking.jsonl ({"user_id", "kind", "t"} with t in
    session seconds) on the lines' clock (t0 + seconds)."""
    tl = SpeakerTimeline(latency_offset_s)
    for e in sorted(events, key=lambda e: e.get("t", 0.0)):
        if e.get("user_id") and e.get("kind") in ("start", "stop"):
            tl.event(str(e["user_id"]), e["kind"], t0 + float(e["t"]))
    return tl


def split_shared(lines: list[Line], timeline: SpeakerTimeline) -> list[Line]:
    """Lines recorded as "A + B" (before that was dropped) become one line per speaker: the words
    go to whoever was talking at the time; where both really were, each of them gets them."""
    from dataclasses import replace
    out: list[Line] = []
    for ln in lines:
        if len(ln.speakers) < 2:
            out.append(ln)
            continue
        parts: list[Line] = []
        if ln.stream == "discord" and ln.words:
            seg = Segment("discord", ln.label, ln.start, ln.end, ln.text, ln.confidence, 0.0, list(ln.words))
            parts = attribute(seg, timeline, lambda sp: " + ".join(sp), "Me")
            if not parts or any(p.speakers[0] not in ln.speakers for p in parts):
                parts = []                        # lights don't explain it: keep it to these people
        if not parts:
            parts = [replace(ln, speakers=[u], label=u) for u in ln.speakers]
        out.extend(replace(p, final=ln.final) for p in parts)
    return out


def drop_echo_copies(lines: list[Line], timeline: SpeakerTimeline) -> list[Line]:
    """Lines recorded twice, once per person (same words at the same time: a near-tie that was
    really an echo), keep only who actually said them (see pick_speakers). Edited lines stay."""
    groups: dict[tuple, list[int]] = {}
    for i, ln in enumerate(lines):
        if not ln.final and len(ln.speakers) == 1:
            groups.setdefault((ln.stream, round(ln.start, 3), round(ln.end, 3), ln.text), []).append(i)
    drop: set[int] = set()
    for idx in groups.values():
        if len(idx) < 2:
            continue
        ln = lines[idx[0]]
        keep = set(pick_speakers([lines[i].speakers[0] for i in idx], ln.start, ln.end, timeline))
        drop |= {i for i in idx if lines[i].speakers[0] not in keep}
    return [ln for i, ln in enumerate(lines) if i not in drop]
