"""Custom vocabulary: Whisper hint words, post-transcription replacements, ignore list.

Two layers are merged:
  vocabulary.toml                       common to all campaigns (slang, game-system terms)
  campaigns/<slug>/vocabulary.toml      this campaign's names, places, spells ...
The campaign file is also written by the app when you review unknown words.
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .tomlwrite import dumps

from .paths import DATA

ROOT = DATA
COMMON_VOCAB_PATH = DATA / "vocabulary.toml"


@dataclass
class VocabFile:
    """One vocabulary file as data (editable, savable)."""
    path: Path
    words: list[str] = field(default_factory=list)
    replacements: dict[str, str] = field(default_factory=dict)
    ignore: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "VocabFile":
        path = Path(path)
        if not path.exists():
            vf = cls(path)
        else:
            vf = cls(path, *_read(path))
        vf._remember()
        return vf

    def _remember(self) -> None:
        """What the file held when loaded: save() changes only what was changed since then."""
        self._base = (list(self.words), dict(self.replacements), list(self.ignore))

    def save(self) -> None:
        """Write the file. If it was changed on disk since it was loaded (by you in an editor, or
        by another program keeping the list), those changes are kept: only what was added,
        changed or removed here is applied on top of the file as it is now."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        base = getattr(self, "_base", None)
        if base is not None and self.path.exists():
            try:
                disk = _read(self.path)
            except ValueError:
                disk = None                       # not valid right now: write ours
            if disk is not None and disk != base:
                self.words, self.replacements, self.ignore = _merge(base, (self.words, self.replacements, self.ignore),
                                                                    disk)
        header = "# Vocabulary - edited by you and by the session review. Order of `words` = priority."
        try:                                      # keep a file's own heading comment
            lead = []
            for ln in self.path.read_text("utf-8").splitlines():
                if not ln.startswith("#"):
                    break
                lead.append(ln)
            if lead and not any(ln.startswith("# Vocabulary - edited by you") for ln in lead):
                header = "\n".join(lead)
        except OSError:
            pass
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(dumps(
            {"words": self.words, "ignore": self.ignore, "replacements": self.replacements},
            header=header,
            comments={
                "words": "Hint words for the transcriber (most important first; ~50-70 names fit).",
                "ignore": "Unusual words that are spelled correctly as transcribed - never asked about again.",
                "replacements": '"what the transcriber writes" = "what it should be" (whole words, case-insensitive; '
                                'everyday words only where the transcriber was unsure).',
            },
        ), encoding="utf-8")
        os.replace(tmp, self.path)   # atomic: a crash mid-save never leaves a broken file
        self._remember()

    def merge_into(self, other: "VocabFile") -> int:
        """Add this file's entries to `other` (theirs win where both have a replacement for the
        same words). Returns how many entries were added."""
        n = 0
        low = {w.lower() for w in other.words}
        for w in self.words:
            if w.lower() not in low:
                other.words.append(w)
                low.add(w.lower())
                n += 1
        ig = {w.lower() for w in other.ignore}
        for w in self.ignore:
            if w.lower() not in ig:
                other.ignore.append(w)
                ig.add(w.lower())
                n += 1
        keys = {k.lower() for k in other.replacements}
        for k, v in self.replacements.items():
            if k.lower() not in keys:
                other.replacements[k] = v
                n += 1
        return n


    def add_word(self, word: str, front: bool = True) -> None:
        low = {w.lower() for w in self.words}
        if word.lower() in low:
            self.words = [w for w in self.words if w.lower() != word.lower()]
        self.words.insert(0, word) if front else self.words.append(word)

    def promote(self, used: set[str]) -> None:
        """Move words that were used this session to the front (keeps hints relevant)."""
        used_low = {u.lower() for u in used}
        hit = [w for w in self.words if w.lower() in used_low]
        rest = [w for w in self.words if w.lower() not in used_low]
        self.words = hit + rest


def _read(path: Path) -> tuple[list[str], dict[str, str], list[str]]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{path} isn't a valid vocabulary file ({e})") from e
    rep = data.get("replacements", {})
    return ([str(w).strip() for w in data.get("words", []) if str(w).strip()],
            {str(k): str(v) for k, v in (rep.items() if isinstance(rep, dict) else [])},
            [str(w).strip() for w in data.get("ignore", []) if str(w).strip()])


def _merge(base, mine, disk):
    """Three-way merge: disk + what changed between base and mine."""
    def lists(b, m, d):
        bl, ml = {x.lower() for x in b}, {x.lower() for x in m}
        removed = bl - ml
        out = [x for x in d if x.lower() not in removed]
        have = {x.lower() for x in out}
        added = [x for x in m if x.lower() not in bl and x.lower() not in have]
        return added + out                  # added here: at the front (as add_word does)
    reps = dict(disk[1])
    for k in set(base[1]) - set(mine[1]):
        reps.pop(k, None)
    for k, v in mine[1].items():
        if base[1].get(k) != v:
            reps[k] = v
    return lists(base[0], mine[0], disk[0]), reps, lists(base[2], mine[2], disk[2])


# A correction whose "heard as" is an everyday English word ("may" -> "Mae") is applied only
# where the transcriber was unsure of that word: a clearly heard "may" is a real "may".
# Measured on a set of test clips: applied always, every real everyday word was replaced;
# gated at 0.6, misheard ones were still fixed and real ones were left alone.
GATE_ZIPF = 3.0     # wordfreq Zipf frequency at or above which a word counts as everyday English
GATE_PROB = 0.6     # ... and such a correction applies only where the word's probability is below this
# Said before the hint words. On the same test clips this got unusual names right where a bare
# list of names didn't, without turning real words into names. Generic on purpose: it matched a
# topic-specific lead-in on names and invented less filler ("Thank you for listening").
HINT_LEAD_IN = "A conversation with "
HINT_TOKEN_LIMIT = 223   # faster-whisper keeps only this many tokens of hints


def is_everyday(heard: str) -> bool:
    """True when every word of a "heard as" form is common English (its correction is gated)."""
    words = heard.lower().split()
    if not words:
        return False
    try:
        from wordfreq import zipf_frequency
    except ImportError:       # without frequencies, treat corrections as before (always applied)
        return False
    return all(zipf_frequency(w.strip("'"), "en") >= GATE_ZIPF for w in words)


def _word_tp(w) -> tuple[str, float]:
    if hasattr(w, "prob"):
        return w.text, float(w.prob)
    if len(w) >= 4:                       # [start, end, text, prob]
        return str(w[2]), float(w[3])
    return str(w[0]), float(w[1])         # (text, prob)


def _char_probs(text: str, words) -> list[float | None]:
    """Probability of the transcribed word each character of text came from (None: no match,
    e.g. text that an earlier correction or an edit changed)."""
    from difflib import SequenceMatcher
    src, probs = [], []
    for w in words:
        t, p = _word_tp(w)
        src.append(t)
        probs.extend([p] * len(t))
    joined = "".join(src)
    out: list[float | None] = [None] * len(text)
    sm = SequenceMatcher(None, joined.lower(), text.lower(), autojunk=False)
    for a, b, n in sm.get_matching_blocks():
        for i in range(n):
            out[b + i] = probs[a + i]
    return out


@dataclass
class Vocabulary:
    """Compiled, merged vocabulary used by the transcriber."""
    words: list[str] = field(default_factory=list)
    # (pattern, should be, gated): gated = the heard form is an everyday word (see GATE_PROB)
    replacements: list[tuple[re.Pattern, str, bool]] = field(default_factory=list)
    ignore: set[str] = field(default_factory=set)
    wrong: set[str] = field(default_factory=set)   # replacement keys (already decided on)

    @property
    def hotwords(self) -> str | None:
        """Hint string for faster-whisper (it truncates to ~220 tokens itself)."""
        return HINT_LEAD_IN + ", ".join(self.words) + "." if self.words else None

    def with_names(self, names: list[str]) -> "Vocabulary":
        """Copy with extra names (people in the channel, characters) put first."""
        low = {w.lower() for w in self.words}
        extra = []
        for n in names:
            if n and n.lower() not in low:
                extra.append(n)
                low.add(n.lower())
        return Vocabulary(extra + self.words, self.replacements, self.ignore, self.wrong)

    def apply(self, text: str, words=None, force: int | None = None) -> str:
        """Corrections applied once, in a single pass (a correction's result is never corrected
        again). `words` = the transcribed words of this text (Word objects, [start, end, text,
        prob] lists or (text, prob) pairs); gated corrections need them and are skipped without.
        `force`: a character position you fixed by hand - the correction there always applies."""
        found = []
        probs = None
        for order, (pattern, repl, gated) in enumerate(self.replacements):
            for m in pattern.finditer(text):
                if gated and not (force is not None and m.start() <= force < m.end()):
                    if words is None:
                        continue
                    if probs is None:
                        probs = _char_probs(text, words)
                    span = [probs[i] for i in range(m.start(), m.end()) if text[i].isalnum()]
                    if not span or any(p is None for p in span) or min(span) >= GATE_PROB:
                        continue          # heard clearly (or can't tell): a real word, keep it
                found.append((m.start(), m.end(), order, repl))
        if not found:
            return text
        # Longest match wins where corrections overlap ("eldritch blast" over "blast").
        chosen: list[tuple[int, int, str]] = []
        for s, e, _o, r in sorted(found, key=lambda f: (-(f[1] - f[0]), f[2], f[0])):
            if all(e <= cs or s >= ce for cs, ce, _ in chosen):
                chosen.append((s, e, r))
        out, pos = [], 0
        for s, e, r in sorted(chosen):
            out += [text[pos:s], r]
            pos = e
        out.append(text[pos:])
        return "".join(out)

    def is_known(self, word: str) -> bool:
        w = word.lower()
        if w in self.ignore or w in self.wrong:
            return True
        return any(w == k.lower() or w in k.lower().split() for k in self.words) or \
            any(w == r.lower() or w in r.lower().split() for _, r, _g in self.replacements)


def compile_vocab(*files: VocabFile) -> Vocabulary:
    """Merge files; earlier files win on priority (put the campaign first)."""
    words: list[str] = []
    seen: set[str] = set()
    reps: dict[str, str] = {}
    ignore: set[str] = set()
    for f in files:
        for w in f.words:
            if w.lower() not in seen:
                words.append(w)
                seen.add(w.lower())
        for k, v in f.replacements.items():
            reps.setdefault(k.lower(), v)
        ignore |= {w.lower() for w in f.ignore}
    compiled = []
    # Longest phrases first so "eldritch blast" wins over "blast".
    for wrong, right in sorted(reps.items(), key=lambda kv: -len(kv[0])):
        # Words of a phrase may have punctuation between them ("i, love you").
        pat = r"\W+".join(re.escape(w) for w in wrong.split())
        compiled.append((re.compile(rf"(?<!\w){pat}(?!\w)", re.IGNORECASE), right, is_everyday(wrong)))
    return Vocabulary(words, compiled, ignore, {k for k in reps if " " not in k})


_tokenizer = None


def hint_tokens(hotwords: str | None) -> int:
    """How many Whisper tokens a hint string takes (estimated if the tokenizer isn't cached)."""
    global _tokenizer
    if not hotwords:
        return 0
    if _tokenizer is None:
        _tokenizer = False
        try:
            from huggingface_hub import try_to_load_from_cache
            from tokenizers import Tokenizer
            for repo in ("Systran/faster-whisper-large-v3", "Systran/faster-whisper-small",
                         "Systran/faster-whisper-tiny"):
                p = try_to_load_from_cache(repo, "tokenizer.json")
                if isinstance(p, str):
                    _tokenizer = Tokenizer.from_file(p)
                    break
        except Exception:  # noqa: BLE001
            _tokenizer = False
    if _tokenizer:
        return len(_tokenizer.encode(" " + hotwords.strip(), add_special_tokens=False).ids)
    return round(len(hotwords) / 2.6)      # names and game words average ~2.6 characters a token


def hints_that_fit(vocab: "Vocabulary") -> int:
    """How many of the hint words fit in what Whisper reads (the rest are ignored)."""
    if not vocab.words:
        return 0
    if hint_tokens(vocab.hotwords) < HINT_TOKEN_LIMIT:
        return len(vocab.words)
    lo, hi = 0, len(vocab.words)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if hint_tokens(Vocabulary(vocab.words[:mid]).hotwords) < HINT_TOKEN_LIMIT:
            lo = mid
        else:
            hi = mid - 1
    return lo


def load_vocabulary(campaign_vocab: Path | None = None) -> Vocabulary:
    files = []
    for path in ([campaign_vocab] if campaign_vocab else []) + [COMMON_VOCAB_PATH]:
        try:
            files.append(VocabFile.load(path))
        except ValueError:          # mid-edit in another program: without it this time
            pass
    return compile_vocab(*files)
