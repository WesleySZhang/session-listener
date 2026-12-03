"""Quick vocabulary edits for a single word (used by the hover editor in the live transcript).

Same rules as the session review:
  correct  "heard" -> "should be"   adds a replacement and makes "should be" a hint word
  add      the word is right         becomes a hint word for the transcriber
  ignore   the word is right         never asked about in reviews, not a hint
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .vocabulary import COMMON_VOCAB_PATH, VocabFile, compile_vocab, is_everyday

_EDGE = re.compile(r"^[^\w]+|[^\w]+$")
_WORDS = re.compile(r"[\w][\w'\-]*")


def clean_word(text: str) -> str:
    """'"Bahamut's,' -> "Bahamut's" (strips surrounding punctuation and quotes). Several words
    (a phrase selected to fix as one) -> the words with single spaces: "I, love you." -> "I love you"."""
    text = text.replace("’", "'").strip()
    words = _WORDS.findall(text)
    if len(words) > 1:
        return " ".join(words)
    return _EDGE.sub("", text)


@dataclass
class WordInfo:
    word: str
    in_words: bool = False
    ignored: bool = False
    corrected_from: list[str] = field(default_factory=list)   # heard-as keys that become this word
    correction_to: str | None = None                          # this word is itself corrected to ...
    everyday: bool = False                                    # a common English word (fixes are gated)

    @property
    def status(self) -> str:
        if self.corrected_from:
            src = ", ".join(f"“{k}”" + (" (when unsure)" if is_everyday(k) else "") for k in self.corrected_from)
            return f"Corrected from {src}"
        if self.correction_to:
            if self.everyday:
                return (f"Gets corrected to “{self.correction_to}” where the transcriber was unsure "
                        f"(a clearly heard “{self.word}” is kept)")
            return f"Gets corrected to “{self.correction_to}”"
        if self.in_words:
            return "In vocabulary"
        if self.ignored:
            return "Ignored (spelled right)"
        return "Not in vocabulary"


def vocab_path(campaign_vocab: Path | None) -> Path:
    return campaign_vocab or COMMON_VOCAB_PATH


def word_info(word: str, vf: VocabFile) -> WordInfo:
    w = clean_word(word)
    low = w.lower()
    info = WordInfo(w)
    info.in_words = any(x.lower() == low for x in vf.words)
    info.ignored = any(x.lower() == low for x in vf.ignore)
    info.everyday = is_everyday(low)
    info.corrected_from = [k for k, v in vf.replacements.items() if v.lower() == low and k.lower() != low]
    for k, v in vf.replacements.items():
        if k.lower() == low and v.lower() != low:
            info.correction_to = v
    return info


def _drop_ignore(vf: VocabFile, word: str) -> None:
    vf.ignore = [x for x in vf.ignore if x.lower() != word.lower()]


def correct(vf: VocabFile, heard: str, should: str) -> bool:
    """Make "heard" (as shown) read "should". When "heard" is itself the result of earlier
    corrections, those are redirected instead. Returns False if nothing changed."""
    heard, should = clean_word(heard), should.strip()
    if not heard or not should or heard == should:
        return False
    info = word_info(heard, vf)
    keys = info.corrected_from or [heard.lower()]
    for k in list(vf.replacements):
        if k.lower() in {x.lower() for x in keys}:
            del vf.replacements[k]
    for k in keys:
        if k.lower() != should.lower():
            vf.replacements[k.lower()] = should
    # A word that was only a hint (or ignored) and is now known to be misheard: drop it.
    if heard.lower() != should.lower():
        vf.words = [x for x in vf.words if x.lower() != heard.lower()]
        _drop_ignore(vf, heard)
    vf.add_word(should)
    return True


def add_word(vf: VocabFile, word: str) -> bool:
    w = clean_word(word)
    if not w:
        return False
    vf.add_word(w)
    _drop_ignore(vf, w)
    return True


def ignore(vf: VocabFile, word: str) -> bool:
    w = clean_word(word)
    if not w or any(x.lower() == w.lower() for x in vf.ignore):
        return False
    vf.ignore.append(w)
    return True


def forget(vf: VocabFile, word: str) -> bool:
    """Remove the word from hints and ignore list, and undo corrections that produce it."""
    w = clean_word(word)
    low = w.lower()
    before = (list(vf.words), list(vf.ignore), dict(vf.replacements))
    vf.words = [x for x in vf.words if x.lower() != low]
    _drop_ignore(vf, w)
    vf.replacements = {k: v for k, v in vf.replacements.items() if v.lower() != low and k.lower() != low}
    return before != (vf.words, vf.ignore, vf.replacements)


def fix_position(text: str, start: int, end: int, heard: str) -> int | None:
    """Where the word or phrase you fixed (characters start..end of text, maybe with punctuation)
    begins. A phrase may have punctuation between its words ("I, love you")."""
    words = clean_word(heard).split()
    if not words:
        return None
    m = re.search(r"\W+".join(re.escape(w) for w in words), text[start:end], re.IGNORECASE)
    return start + m.start() if m else None


def fixed_lines(lines: list[dict], heard: str, should: str, target=None) -> tuple[list[str], list[str]]:
    """Displayed line texts with one new correction applied: (as the vocabulary applies it,
    with the spot you fixed always changed). target: the hover Target (line, start, end) or None."""
    fix = display_fixer([clean_word(heard).lower()], should)
    gated, forced = [], []
    for i, ln in enumerate(lines):
        text, words = str(ln.get("text", "")), ln.get("words")
        at = fix_position(text, target.start, target.end, heard) if target is not None and target.line == i else None
        gated.append(fix(text, words))
        forced.append(fix(text, words, at) if at is not None else gated[-1])
    return gated, forced


def display_fixer(heard_keys: list[str], should: str):
    """Function fix(text, words=None, force=None) that applies just this correction to already
    displayed text (see Vocabulary.apply: everyday words only where the transcriber was unsure,
    and always at `force`, the spot you fixed)."""
    v = compile_vocab(VocabFile(Path("."), replacements={k: should for k in heard_keys}))
    return v.apply


def _phrase_re(heard: str):
    words = clean_word(heard).split()
    if not words:
        return None
    return re.compile(r"(?<![\w'])" + r"\W+".join(re.escape(w) for w in words) + r"(?![\w'])", re.IGNORECASE)


def fix_once(text: str, heard: str, should: str, near: int = 0) -> str | None:
    """text with the one occurrence of `heard` closest to character `near` replaced by `should`
    (only there: a fix that isn't saved to the vocabulary). None when it isn't in the text, or
    that spot already reads `should` (the fix was applied another way)."""
    rx = _phrase_re(heard)
    should = " ".join(should.split())
    if rx is None or not should:
        return None
    ms = list(rx.finditer(text))
    if not ms:
        return None
    m = min(ms, key=lambda m: abs(m.start() - near))
    if text[m.start():m.start() + len(should)].lower() == should.lower() and should.lower() != m.group(0).lower():
        return None
    return text[:m.start()] + should + text[m.end():]
