"""Transcript laid out like a script, editable in place.

The document holds exactly one block (paragraph) per transcript line, as plain text. A turn's
speaker name and time are not text: they are painted in the space above the turn's first line
(that block's top margin), so editing can never break them. Each block carries its line's
details (who, when, which recording) as a block-format property; Qt copies it when a line is
split (Enter) and keeps the first line's when two lines are joined (Backspace / Delete).

Read mode: hovering a word or a name emits `hovered(Target)`, clicking emits `clicked(Target)`
(also for words selected by dragging over them in one line: a phrase to fix as one),
right-click emits `context_requested(Target("range", ...))`.
Edit mode (`set_editing(True)`): type, drag a selection to another line, Enter splits a line,
Backspace at the start of a line joins it to the previous one; Ctrl+Z / Ctrl+Y undo and redo.
`edited` fires after changes (debounced) and `lines` is kept in sync with the document.
Words in `highlight_keys` (possibly misheard) get a soft orange fill (extra selections).

Each line dict: {"time": "HH:MM:SS", "label", "text", "stream": "mic"|"discord", "speakers": [...],
                 optional "t" (seconds, for grouping), "me", "start", "end", "words", "otext", ...}
Everything except "text" travels with the block.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPainterPath, QPen, QTextBlockFormat,
    QTextCharFormat, QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import QTextEdit

from .theme import tokens
from .widgets import SmoothScroller

MAX_LINES = 5000
GROUP_GAP_S = 90          # same speaker, this much later: a new turn (new heading)
TURN_GAP = 16             # space above a turn's heading
FAINT_NOTE = "Faint · maybe not speech"
FAINT_TIP = ("This was quiet and the transcriber wasn't sure of it: it may be a sound (a click, a breath) "
             "rather than speech. Remove it if nobody said this.")
LINE_GAP = 4              # space under each line
MAX_PHRASE_WORDS = 8      # select up to this many words to fix them as one phrase
GUTTER = 26               # room left of each line for its play icon (when line_audio is on)
_WORD = re.compile(r"[\w][\w'’\-]*", re.UNICODE)
P_META = QTextFormat.Property.UserProperty.value + 1
P_TURN = P_META + 1


def word_key(word: str) -> str:
    """Normalised form used to match review candidates (Alex's -> alex)."""
    w = word.replace("’", "'").lower()
    return re.sub(r"'s?$", "", w)


def _secs(ln: dict) -> float | None:
    if isinstance(ln.get("t"), (int, float)):
        return float(ln["t"])
    try:
        h, m, s = (int(x) for x in str(ln.get("time", "")).split(":"))
        return h * 3600 + m * 60 + s
    except ValueError:
        return None


def _shift_time(text: str, delta: float) -> str:
    try:
        h, m, s = (int(x) for x in text.split(":"))
    except ValueError:
        return text
    v = (h * 3600 + m * 60 + s + int(round(delta))) % 86400
    return f"{v // 3600:02d}:{v % 3600 // 60:02d}:{v % 60:02d}"


def _meta(ln: dict) -> dict:
    return {k: v for k, v in ln.items() if k != "text"}


@dataclass(frozen=True)
class Target:
    kind: str           # "word" | "speaker" | "range" (right-click: text to reassign)
    text: str           # the word, the speaker label, or the text of the range
    line: int           # index into TranscriptView.lines (== block number)
    start: int          # word/speaker: character range inside the block; range: document positions
    end: int
    rect: QRect         # global screen rect to place a card next to
    block: int = -1     # document block number

    def same(self, other: "Target | None") -> bool:
        return bool(other) and (self.kind, self.block, self.start) == (other.kind, other.block, other.start)


def _speaker(p: QPainter, r: QRect, color: QColor) -> None:
    """A small speaker with two sound waves, inside r (14 x 14)."""
    x, y = r.left(), r.top()
    body = QPainterPath()
    body.moveTo(x + 1, y + 5)
    body.lineTo(x + 4, y + 5)
    body.lineTo(x + 8, y + 1.5)
    body.lineTo(x + 8, y + 12.5)
    body.lineTo(x + 4, y + 9)
    body.lineTo(x + 1, y + 9)
    body.closeSubpath()
    p.save()
    p.setPen(Qt.NoPen)
    p.fillPath(body, color)
    pen = QPen(color, 1.4)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(x + 6.5, y + 4, 5, 6), -60 * 16, 120 * 16)
    p.drawArc(QRectF(x + 6.5, y + 1.5, 8, 11), -60 * 16, 120 * 16)
    p.restore()


class TranscriptView(QTextEdit):
    hovered = Signal(object)            # Target | None
    clicked = Signal(object)            # Target | None (None = clicked on nothing)
    context_requested = Signal(object)  # Target(kind="range")
    edited = Signal()                   # the text or a speaker changed (edit mode / assign)
    play_requested = Signal(int)        # the speaker icon next to line n was clicked
    remove_requested = Signal(int)      # "Remove" under faint line n was clicked

    def __init__(self, parent=None, placeholder: str = ""):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)        # edit mode keeps its own snapshots
        self.setAcceptRichText(False)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setFrameShape(QTextEdit.NoFrame)
        doc = self.document()
        doc.setDocumentMargin(4)
        f = self.font()
        f.setPointSizeF(10.5)
        doc.setDefaultFont(f)
        self._name_font = QFont(f)
        self._name_font.setWeight(QFont.DemiBold)
        self._time_font = QFont(f)
        self._time_font.setPointSizeF(9)
        self._head_h = QFontMetrics(self._name_font).height() + 3
        self._pause_h = QFontMetrics(self._time_font).height() + 14   # "Paused 14:40–14:45" note
        self._note_h = QFontMetrics(self._time_font).height() + 2      # "Faint · maybe not speech  Remove"
        self._frame_margin()

        self.lines: list[dict] = []
        self.highlight_keys: set[str] = set()
        self.auto_follow = True               # glide to new lines (live view)
        self.editing = False
        self._marks: list = []
        self._mcache: dict[str, dict] = {}
        self._hover: Target | None = None
        self._picked: Target | None = None   # words selected to fix as a phrase
        self.line_audio = False               # show a play icon next to each line (audio exists)
        self.playing_line: int | None = None  # line whose audio is playing (icon drawn solid)
        self._follow = True
        self._internal = 0
        self._undo: list = []
        self._redo: list = []
        self._sync_timer = QTimer(self, singleShot=True, interval=150, timeout=self._after_edit)
        self._snap_timer = QTimer(self, singleShot=True, interval=700, timeout=self._snapshot)
        doc.contentsChange.connect(self._contents_change)
        self._scroller = SmoothScroller(self.verticalScrollBar())
        self.verticalScrollBar().valueChanged.connect(self._user_scrolled)
        self.verticalScrollBar().rangeChanged.connect(self._range_changed)
        self.setPlaceholderText(placeholder)

    def _frame_margin(self) -> None:
        """Qt ignores the first paragraph's top margin: the first heading's room is the frame's
        (and QTextDocument.clear() resets it)."""
        doc = self.document()
        ff = doc.rootFrame().frameFormat()
        ff.setTopMargin(4 + self._head_h)
        doc.rootFrame().setFrameFormat(ff)

    # ================================================================== block details
    def _bmeta(self, block) -> dict:
        s = block.blockFormat().property(P_META) if block.isValid() else None
        if not s:
            return {}
        m = self._mcache.get(s)
        if m is None:
            m = self._mcache[s] = json.loads(s)
            if len(self._mcache) > 20000:
                self._mcache.clear()
        return dict(m)

    def _set_meta(self, block, meta: dict) -> None:
        fmt = block.blockFormat()
        fmt.setProperty(P_META, json.dumps(meta, ensure_ascii=False))
        QTextCursor(block).setBlockFormat(fmt)

    @staticmethod
    def _starts_turn(prev: dict | None, meta: dict) -> bool:
        if prev is None or prev.get("label") != meta.get("label") or meta.get("pause"):
            return True
        ta, tb = _secs(prev), _secs(meta)
        return ta is None or tb is None or not (0 <= tb - ta < GROUP_GAP_S)

    def _fmt(self, meta: dict, turn: bool, first: bool) -> QTextBlockFormat:
        f = QTextBlockFormat()
        f.setTopMargin(0 if first or not turn else
                       TURN_GAP + self._head_h + (self._pause_h if meta.get("pause") else 0))
        f.setBottomMargin(LINE_GAP + (self._note_h if meta.get("faint") and not self.editing else 0))
        f.setLeftMargin(GUTTER if self.line_audio else 0)
        f.setLineHeight(145, QTextBlockFormat.ProportionalHeight.value)
        f.setProperty(P_META, json.dumps(meta, ensure_ascii=False))
        f.setProperty(P_TURN, bool(turn))
        return f

    def _text_fmt(self, ln: dict) -> QTextCharFormat:
        f = QTextCharFormat()
        if ln.get("faint") and not self.editing:       # maybe not speech: dimmed
            f.setForeground(QColor(tokens().muted))
            f.setFontItalic(True)
        return f

    def _faint_rects(self, block) -> tuple[QRect, QRect] | None:
        """Viewport rects of the note under a faint line and of its "Remove" link."""
        if self.editing or not block.isValid() or not self._bmeta(block).get("faint"):
            return None
        lay = block.layout()
        if lay is None or not lay.lineCount():
            return None
        last = lay.lineAt(lay.lineCount() - 1)
        fm = QFontMetrics(self._time_font, self.viewport())
        x = int(lay.position().x() + lay.lineAt(0).x() - self.horizontalScrollBar().value())
        y = int(lay.position().y() + last.y() + last.height() - self.verticalScrollBar().value())
        note = FAINT_NOTE
        nw = fm.horizontalAdvance(note)
        rw = fm.horizontalAdvance("Remove")
        return QRect(x, y, nw, fm.height()), QRect(x + nw + 10, y, rw, fm.height())

    def _blocks(self):
        b = self.document().firstBlock()
        while b.isValid():
            yield b
            b = b.next()

    # ================================================================== rendering
    def restyle(self) -> None:
        if self.lines:
            self.set_lines(self.lines)

    def set_lines(self, lines: list[dict], keep_position: bool = True) -> None:
        """Re-render everything (after a correction, a character change, undo...)."""
        bar = self.verticalScrollBar()
        at_bottom, old = self._follow, bar.value()
        self.lines = [dict(x) for x in lines]
        self._picked = None
        self._internal += 1
        try:
            doc = self.document()
            doc.clear()
            self._frame_margin()
            self._mcache.clear()
            cur = QTextCursor(doc)
            prev = None
            for i, ln in enumerate(self.lines):
                meta = _meta(ln)
                f = self._fmt(meta, self._starts_turn(prev, meta), i == 0)
                if i == 0:
                    cur.setBlockFormat(f)
                else:
                    cur.insertBlock(f, QTextCharFormat())
                cur.insertText(str(ln.get("text", "")), self._text_fmt(ln))
                prev = meta
        finally:
            self._internal -= 1
        self._hover = None
        self._refresh_marks()
        if keep_position:
            bar.setValue(bar.maximum() if at_bottom and self.auto_follow else old)
        else:
            self._follow = False
            bar.setValue(0)

    def add_line(self, ln: dict) -> None:
        bar = self.verticalScrollBar()
        follow = self.auto_follow and (self._follow or bar.maximum() == 0)
        self.lines.append(dict(ln))
        if len(self.lines) > MAX_LINES:
            self.set_lines(self.lines[-int(MAX_LINES * 0.8):])
        else:
            self._internal += 1
            try:
                doc = self.document()
                cur = QTextCursor(doc)
                cur.movePosition(QTextCursor.End)
                meta = _meta(ln)
                prev = _meta(self.lines[-2]) if len(self.lines) > 1 else None
                f = self._fmt(meta, self._starts_turn(prev, meta), len(self.lines) == 1)
                if len(self.lines) == 1:
                    cur.setBlockFormat(f)
                else:
                    cur.insertBlock(f, QTextCharFormat())
                cur.insertText(str(ln.get("text", "")), self._text_fmt(ln))
            finally:
                self._internal -= 1
            self._mark_block(self.document().lastBlock())
            self._apply_selections()
        if follow:
            self._follow = True
            self._scroller.to(bar.maximum())   # rangeChanged keeps following as layout grows

    def clear_lines(self) -> None:
        self.lines = []
        self._internal += 1
        try:
            self.document().clear()
            self._frame_margin()
        finally:
            self._internal -= 1
        self._marks = []
        self._undo, self._redo = [], []
        self._follow = True
        self._set_hover(None)

    def _user_scrolled(self, v: int) -> None:
        if self._scroller.running:
            if v == self._scroller.anim.currentValue():
                return                              # our own glide
            self._scroller.anim.stop()              # the user grabbed the scrollbar / wheel
        self._follow = v >= self.verticalScrollBar().maximum() - 4

    def _range_changed(self, _lo: int, hi: int) -> None:
        if self._follow and self.auto_follow and not self.editing:
            self._scroller.to(hi)

    # ---------------------------------------------------------------- highlights
    def _mark_block(self, block) -> None:
        if not self.highlight_keys:
            return
        t = tokens()
        fmt = QTextCharFormat()
        fmt.setBackground(QColor(t.accent_soft))
        fmt.setForeground(QColor(t.accent_hover))
        pos = block.position()
        for m in _WORD.finditer(block.text()):
            if word_key(m.group(0)) in self.highlight_keys:
                sel = QTextEdit.ExtraSelection()
                c = QTextCursor(self.document())
                c.setPosition(pos + m.start())
                c.setPosition(pos + m.end(), QTextCursor.KeepAnchor)
                sel.cursor = c
                sel.format = fmt
                self._marks.append(sel)

    def _refresh_marks(self) -> None:
        self._marks = []
        for b in self._blocks():
            self._mark_block(b)
        self._apply_selections()

    def _apply_selections(self) -> None:
        sels = list(self._marks)
        for t in (self._picked, self._hover):
            if t is None or t.kind != "word" or not (0 <= t.block < self.document().blockCount()):
                continue
            block = self.document().findBlockByNumber(t.block)
            sel = QTextEdit.ExtraSelection()
            c = QTextCursor(self.document())
            c.setPosition(block.position() + t.start)
            c.setPosition(min(block.position() + t.end, block.position() + len(block.text())),
                          QTextCursor.KeepAnchor)
            sel.cursor = c
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(tokens().accent_soft))
            fmt.setUnderlineStyle(QTextCharFormat.SingleUnderline)
            fmt.setUnderlineColor(QColor(tokens().accent))
            sel.format = fmt
            sels.append(sel)
        self.setExtraSelections(sels)

    # ---------------------------------------------------------------- headings
    def _header_rect(self, block) -> QRect | None:
        """Viewport rect of the speaker name painted above a turn's first line."""
        if not block.isValid() or not block.blockFormat().boolProperty(P_TURN):
            return None
        lay = block.layout()
        if lay is None:
            return None
        y = lay.position().y() + (lay.lineAt(0).y() if lay.lineCount() else 0)
        label = str(self._bmeta(block).get("label", ""))
        fm = QFontMetrics(self._name_font, self.viewport())   # the painter's metrics (DPI), not the screen default
        x = lay.position().x() + (lay.lineAt(0).x() if lay.lineCount() else 0) - self.horizontalScrollBar().value()
        top = y - self._head_h - self.verticalScrollBar().value()
        return QRect(int(x), int(top), max(1, fm.horizontalAdvance(label) + 2), fm.height())

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.document().isEmpty():
            return
        t = tokens()
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        vh = self.viewport().height()
        block = self.cursorForPosition(QPoint(0, 0)).block()
        if block.previous().isValid():
            block = block.previous()
        while block.isValid():
            lay = block.layout()
            if lay is not None and lay.position().y() - self.verticalScrollBar().value() - self._head_h > vh:
                break
            pr = self._play_rect(block)
            if pr is not None:
                n = block.blockNumber()
                strong = n == self.playing_line or (self._hover is not None and self._hover.kind == "play"
                                                    and self._hover.block == n)
                c = QColor(t.accent_bright)
                c.setAlphaF(1.0 if strong else 0.55)
                _speaker(p, pr, c)
            fr = self._faint_rects(block)
            if fr is not None:
                p.setFont(self._time_font)
                p.setPen(QColor(t.muted))
                p.drawText(fr[0], int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip), FAINT_NOTE)
                hot = self._hover is not None and self._hover.kind == "remove" and self._hover.block == block.blockNumber()
                f2 = QFont(self._time_font)
                f2.setUnderline(hot)
                p.setFont(f2)
                p.setPen(QColor(t.accent_hover if hot else t.accent))
                p.drawText(fr[1], int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip), "Remove")
            r = self._header_rect(block)
            if r is not None:
                meta = self._bmeta(block)
                me = meta.get("me", meta.get("stream") == "mic")
                hov = (self._hover is not None and self._hover.kind == "speaker"
                       and self._hover.block == block.blockNumber())
                if hov:
                    path = QPainterPath()
                    path.addRoundedRect(QRectF(r.adjusted(-4, -1, 4, 1)), 4, 4)
                    p.fillPath(path, QColor(t.accent_soft))
                p.setFont(self._name_font)
                p.setPen(QColor(t.mic if me else t.other))
                label = str(meta.get("label", ""))
                r.setWidth(max(r.width(), p.fontMetrics().horizontalAdvance(label) + 2))
                p.drawText(r, int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip), label)
                if hov:
                    p.setPen(QPen(QColor(t.accent), 1))
                    p.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
                if meta.get("pause") and block.blockNumber() > 0:     # stopped and continued here
                    p.setFont(self._time_font)
                    p.setPen(QColor(t.muted))
                    note = str(meta['pause'])
                    nw = p.fontMetrics().horizontalAdvance(note)
                    nh = p.fontMetrics().height()
                    ny = r.top() - self._pause_h + 2
                    p.drawText(QRect(r.left(), ny, nw + 4, nh), int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip), note)
                    p.setPen(QPen(QColor(t.line), 1))
                    yl = ny + nh // 2
                    p.drawLine(r.left() + nw + 12, yl, self.viewport().width() - 8, yl)
                p.setFont(self._time_font)
                p.setPen(QColor(t.muted))
                p.drawText(QRect(r.right() + 10, r.top(), 120, r.height()),
                           int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip), str(meta.get("time", "")))
            block = block.next()
        p.end()

    # ================================================================== navigation
    def word_targets(self) -> list[tuple[int, int, int, str]]:
        """(block, start, end, word) of every highlighted word, in reading order."""
        out = []
        for b in self._blocks():
            for m in _WORD.finditer(b.text()):
                if word_key(m.group(0)) in self.highlight_keys:
                    out.append((b.blockNumber(), m.start(), m.end(), m.group(0)))
        return out

    def target_for(self, block: int, start: int, end: int) -> Target | None:
        """Target for a known word range (used by "next word"); scrolls it into view first."""
        if not (0 <= block < self.document().blockCount()):
            return None
        doc_block = self.document().findBlockByNumber(block)
        c = QTextCursor(self.document())
        c.setPosition(doc_block.position() + start)
        self.setTextCursor(c)
        self.ensureCursorVisible()
        r = self._rect(doc_block.position(), start, end)
        g = QRect(self.viewport().mapToGlobal(r.topLeft()), r.size())
        return Target("word", doc_block.text()[start:end], block, start, end, g, block)

    def turn_range(self, block_no: int) -> tuple[int, int]:
        """Document positions covering the turn (heading + its lines) that block_no is in."""
        doc = self.document()
        b = doc.findBlockByNumber(block_no)
        while b.isValid() and not b.blockFormat().boolProperty(P_TURN) and b.previous().isValid():
            b = b.previous()
        start = b.position()
        last = b
        n = b.next()
        while n.isValid() and not n.blockFormat().boolProperty(P_TURN):
            last, n = n, n.next()
        return start, last.position() + len(last.text())

    # ================================================================== hit testing
    def _rect(self, block_pos: int, a: int, b: int) -> QRect:
        c = QTextCursor(self.document())
        c.setPosition(block_pos + a)
        r1 = self.cursorRect(c)
        c.setPosition(block_pos + b)
        r2 = self.cursorRect(c)
        if r1.top() != r2.top():          # wrapped across lines: use the first line's part
            return QRect(r1.left(), r1.top(), max(8, self.viewport().width() - r1.left()), r1.height())
        return QRect(r1.left(), r1.top(), max(1, r2.left() - r1.left()), r1.height())

    def _play_rect(self, block) -> QRect | None:
        """Viewport rect of the play icon left of a line (lines with a time and audio only)."""
        if not self.line_audio or not block.isValid():
            return None
        meta = self._bmeta(block)
        if not isinstance(meta.get("start"), (int, float)) or not isinstance(meta.get("end"), (int, float)):
            return None
        lay = block.layout()
        if lay is None or not lay.lineCount():
            return None
        line = lay.lineAt(0)
        x = lay.position().x() + line.x() - GUTTER + 3 - self.horizontalScrollBar().value()
        y = lay.position().y() + line.y() + (line.height() - 14) / 2 - self.verticalScrollBar().value()
        return QRect(int(x), int(y), 14, 14)

    def set_playing(self, n: int | None) -> None:
        self.playing_line = n
        self.viewport().update()

    def target_at(self, pos) -> Target | None:
        if self.toolTip():
            self.setToolTip("")
        if self.document().isEmpty():
            return None
        cur = self.cursorForPosition(pos)
        block = cur.block()
        for b in (block, block.next()):
            r = self._header_rect(b)
            if r is not None and r.adjusted(-3, -2, 3, 2).contains(pos):
                label = str(self._bmeta(b).get("label", ""))
                g = QRect(self.viewport().mapToGlobal(r.topLeft()), r.size())
                return Target("speaker", label, b.blockNumber(), 0, len(label), g, b.blockNumber())
        for b in (block, block.previous()):           # the note sits under its line
            fr = self._faint_rects(b)
            if fr is not None and fr[1].adjusted(-4, -2, 4, 2).contains(pos):
                g = QRect(self.viewport().mapToGlobal(fr[1].topLeft()), fr[1].size())
                return Target("remove", "", b.blockNumber(), 0, 0, g, b.blockNumber())
            if fr is not None and fr[0].contains(pos):
                self.setToolTip(FAINT_TIP)
        pr = self._play_rect(block)
        if pr is not None and pr.adjusted(-4, -4, 4, 4).contains(pos):
            g = QRect(self.viewport().mapToGlobal(pr.topLeft()), pr.size())
            return Target("play", "", block.blockNumber(), 0, 0, g, block.blockNumber())
        if self.editing:
            return None                   # while editing, words are text, not buttons
        off = cur.position() - block.position()
        m = next((m for m in _WORD.finditer(block.text()) if m.start() <= off <= m.end()), None)
        if not m:
            return None
        r = self._rect(block.position(), m.start(), m.end())
        if not r.adjusted(-2, -2, 2, 2).contains(pos):
            return None
        g = QRect(self.viewport().mapToGlobal(r.topLeft()), r.size())
        return Target("word", m.group(0), block.blockNumber(), m.start(), m.end(), g, block.blockNumber())

    def _set_hover(self, t: Target | None) -> None:
        if t is None and self._hover is None:
            return
        if t is not None and t.same(self._hover):
            return
        self._hover = t
        self._apply_selections()
        self.viewport().update()
        self.viewport().setCursor(Qt.PointingHandCursor if t else Qt.IBeamCursor)
        self.hovered.emit(None if t is not None and t.kind in ("play", "remove") else t)

    # ================================================================== mouse
    def mouseMoveEvent(self, e) -> None:
        super().mouseMoveEvent(e)
        if e.buttons():
            return                      # selecting / dragging text
        self._set_hover(self.target_at(e.position().toPoint()))

    def leaveEvent(self, e) -> None:
        super().leaveEvent(e)
        self._set_hover(None)

    def mouseReleaseEvent(self, e) -> None:
        super().mouseReleaseEvent(e)
        if e.button() != Qt.LeftButton:
            return
        if self.textCursor().hasSelection():
            t = None if self.editing else self.selection_target()
            if t is not None:              # words dragged over: fix them as one phrase
                self._picked = t
                self.clicked.emit(t)
                self._apply_selections()
            return
        t = self.target_at(e.position().toPoint())
        if t is not None and t.kind == "play":
            self.play_requested.emit(t.line)
            return
        if t is not None and t.kind == "remove":
            self.remove_requested.emit(t.line)
            return
        if self.editing and t is None:
            return                      # placing the caret
        self.clicked.emit(t)

    def contextMenuEvent(self, e) -> None:
        """Right-click: the selection (if the click is on it) or the line under the mouse."""
        if self.document().isEmpty():
            return
        pos = e.pos()
        hit = self.cursorForPosition(pos)
        head = self.target_at(pos)
        c = self.textCursor()
        if head is not None and head.kind == "speaker":
            a, b = self.turn_range(head.block)
        elif c.hasSelection() and c.selectionStart() <= hit.position() <= c.selectionEnd():
            a, b = c.selectionStart(), c.selectionEnd()
        else:
            blk = hit.block()
            a, b = blk.position(), blk.position() + len(blk.text())
        blk = self.document().findBlock(a)
        c2 = QTextCursor(self.document())
        c2.setPosition(a)
        c2.setPosition(b, QTextCursor.KeepAnchor)
        text = c2.selectedText().replace(" ", " ")
        rect = QRect(self.viewport().mapToGlobal(pos), QSize(1, 1))
        self.context_requested.emit(Target("range", text, blk.blockNumber(), a, b, rect, blk.blockNumber()))
        e.accept()

    def selection_target(self) -> Target | None:
        """The selected words (inside one line, widened to whole words) as a "word" target, so a
        word misheard as several ("ohhh" -> "I love you") can be fixed as one. None when the
        selection spans lines, holds no words or more than MAX_PHRASE_WORDS."""
        c = self.textCursor()
        doc = self.document()
        block = doc.findBlock(c.selectionStart())
        if not block.isValid() or doc.findBlock(c.selectionEnd()).blockNumber() != block.blockNumber():
            return None
        text = block.text()
        a, b = c.selectionStart() - block.position(), c.selectionEnd() - block.position()
        words = [m for m in _WORD.finditer(text) if m.end() > a and m.start() < b]
        if not words or len(words) > MAX_PHRASE_WORDS:
            return None
        s, e = words[0].start(), words[-1].end()
        r = self._rect(block.position(), s, e)
        g = QRect(self.viewport().mapToGlobal(r.topLeft()), r.size())
        return Target("word", text[s:e], block.blockNumber(), s, e, g, block.blockNumber())

    def clear_hover(self) -> None:
        if self._picked is not None:
            self._picked = None
            self._apply_selections()
        self._set_hover(None)

    def keep_highlight(self, t: Target | None) -> None:
        if t is not None:
            self._hover = None
            self._set_hover(t)

    # ================================================================== editing
    def set_editing(self, on: bool) -> None:
        if on == self.editing:
            return
        if not on:
            self.flush()
        self.editing = on
        self.setReadOnly(not on)
        self._set_hover(None)
        if on:
            self._undo, self._redo = [self._state()], []
            self.setFocus()
        self.viewport().setCursor(Qt.IBeamCursor)
        self.viewport().update()

    def reset_history(self) -> None:
        """Start undo history afresh (after loading a transcript)."""
        self._undo, self._redo = [self._state()], []

    def flush(self) -> None:
        """Apply pending edits now (before saving, switching session, exporting...)."""
        if self._sync_timer.isActive():
            self._after_edit()
        if self._snap_timer.isActive():
            self._snapshot()

    def _contents_change(self, _pos: int, _removed: int, _added: int) -> None:
        if self._internal or not self.editing:
            return
        self._sync_timer.start()
        self._snap_timer.start()

    def _after_edit(self) -> None:
        self._sync_timer.stop()
        self._relayout()
        self.lines = [dict(self._bmeta(b), text=b.text()) for b in self._blocks()]
        self._refresh_marks()
        self.viewport().update()
        self.edited.emit()

    def _relayout(self) -> None:
        """Headings follow the text: a turn starts wherever the speaker changes."""
        self._internal += 1
        try:
            prev = None
            for b in self._blocks():
                meta = self._bmeta(b)
                turn = self._starts_turn(prev, meta)
                want = self._fmt(meta, turn, b.blockNumber() == 0)
                have = b.blockFormat()
                if (have.boolProperty(P_TURN) != turn or have.topMargin() != want.topMargin()
                        or have.property(P_META) is None):
                    QTextCursor(b).setBlockFormat(want)
                prev = meta
        finally:
            self._internal -= 1

    def _state(self):
        return ([dict(self._bmeta(b), text=b.text()) for b in self._blocks()],
                self.textCursor().position(), self.verticalScrollBar().value())

    def _snapshot(self) -> None:
        self._snap_timer.stop()
        if self._sync_timer.isActive():
            self._after_edit()
        st = self._state()
        if self._undo and self._undo[-1][0] == st[0]:
            return
        self._undo.append(st)
        del self._undo[:-200]
        self._redo.clear()

    def can_undo(self) -> bool:
        return len(self._undo) > 1 or self._snap_timer.isActive()

    def undo(self) -> None:
        self._snapshot()
        if len(self._undo) < 2:
            return
        self._redo.append(self._undo.pop())
        self._restore(self._undo[-1])

    def redo(self) -> None:
        if not self._redo:
            return
        st = self._redo.pop()
        self._undo.append(st)
        self._restore(st)

    def _restore(self, st) -> None:
        lines, pos, scroll = st
        self.set_lines(lines, keep_position=True)
        self.verticalScrollBar().setValue(scroll)
        c = self.textCursor()
        c.setPosition(max(0, min(pos, self.document().characterCount() - 1)))
        self.setTextCursor(c)
        self.edited.emit()

    def keyPressEvent(self, e) -> None:
        if self.editing:
            if e.matches(QKeySequence.Undo):
                self.undo()
                return
            if e.matches(QKeySequence.Redo):
                self.redo()
                return
        super().keyPressEvent(e)

    def insertFromMimeData(self, source) -> None:
        """Paste / drop as plain text: it takes on the speaker of the line it lands in."""
        if source.hasText():
            self.textCursor().insertText(source.text())
        else:
            super().insertFromMimeData(source)

    # ---------------------------------------------------------------- reassigning
    def _trim(self, block) -> None:
        text = block.text()
        lead = len(text) - len(text.lstrip())
        trail = len(text) - len(text.rstrip())
        c = QTextCursor(block)
        if trail and text.strip():
            c.setPosition(block.position() + len(text) - trail)
            c.setPosition(block.position() + len(text), QTextCursor.KeepAnchor)
            c.removeSelectedText()
        if lead and text.strip():
            c.setPosition(block.position())
            c.setPosition(block.position() + lead, QTextCursor.KeepAnchor)
            c.removeSelectedText()

    def _split(self, n: int, off: int) -> None:
        """Split block n at a character offset; times are shared out in proportion."""
        doc = self.document()
        blk = doc.findBlockByNumber(n)
        length = max(1, len(blk.text()))
        meta = self._bmeta(blk)
        c = QTextCursor(doc)
        c.setPosition(blk.position() + off)
        c.insertBlock()
        first = doc.findBlockByNumber(n)
        second = first.next()
        self._trim(first)
        self._trim(second)
        m1, m2 = dict(meta), dict(meta)
        m2.pop("pause", None)              # the pause note stays above the first half
        s, e = meta.get("start"), meta.get("end")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)) and e > s:
            mid = round(s + (e - s) * off / length, 3)
            m1["end"], m2["start"], m2["t"] = mid, mid, mid
            m2["time"] = _shift_time(str(meta.get("time", "")), mid - s)
            words = meta.get("words") or []
            m1["words"] = [w for w in words if w[0] < mid]
            m2["words"] = [w for w in words if w[0] >= mid]
        self._set_meta(doc.findBlockByNumber(n), m1)
        self._set_meta(doc.findBlockByNumber(n + 1), m2)

    def assign(self, a: int, b: int, update: dict) -> None:
        """Give the text between document positions a and b to someone else (update = new
        "speakers", "label", "me"). Partial lines are split off first. Undoable."""
        self.flush()
        doc = self.document()
        a, b = min(a, b), max(a, b)
        b1 = doc.findBlock(a)
        if b == a:
            b = b1.position() + len(b1.text())
        b2 = doc.findBlock(max(a, b - 1))
        n1, o1 = b1.blockNumber(), a - b1.position()
        n2, o2 = b2.blockNumber(), b - b2.position()
        if not self._undo:
            self._undo = [self._state()]
        self._internal += 1
        try:
            if 0 < o2 < len(b2.text()) and b2.text()[o2:].strip():
                self._split(n2, o2)
            t1 = doc.findBlockByNumber(n1).text()
            if 0 < o1 < len(t1) and t1[:o1].strip():
                self._split(n1, o1)
                n1, n2 = n1 + 1, n2 + 1
            for n in range(n1, n2 + 1):
                blk = doc.findBlockByNumber(n)
                m = self._bmeta(blk)
                m.update(update)
                self._set_meta(blk, m)
        finally:
            self._internal -= 1
        self._after_edit()
        self._snapshot()
