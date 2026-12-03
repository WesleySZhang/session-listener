"""Hover editor: a small card that opens next to a hovered word or speaker in the transcript.

Word     -> fix the spelling (correction), mark it as a known word, ignore it, or forget it.
            Several words selected in one line are a phrase, fixed as one ("I love you" -> "ohhh").
Speaker  -> set the player's character for the campaign; in Sessions also give the turn to
            someone else.
Range    -> (right-click in Sessions) who said the selected text / line.

It is a child overlay of the main window (not a separate window), fades in/out, and stays
open while the mouse is over the word or the card, or while you are typing in it.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .. import vocab_edit
from ..campaign import load_campaign
from ..vocabulary import COMMON_VOCAB_PATH, VocabFile
from .combo import Combo
from .theme import with_alpha
from .transcript_view import Target

SHOW_DELAY_MS = 260      # hover this long before the card opens
SWITCH_DELAY_MS = 120    # card already open: follow the mouse faster
HIDE_DELAY_MS = 380      # grace period to move the mouse from the word onto the card


class HoverCard(QFrame):
    # (heard as shown, new text or None, vocabulary file path) - after any vocabulary edit
    vocab_changed = Signal(str, object, str)
    # (target, heard as shown, new text) - Fix: change only this spot, the vocabulary stays as it is
    fixed_here = Signal(object, str, str)
    # (uid or None, username, character)
    character_set = Signal(object, str, str)
    closed = Signal()

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setObjectName("popover")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(340)
        self.hide()
        self.target: Target | None = None
        self.fixed_target: Target | None = None   # the word a Fix was made on (always changed)
        self.keeps_fix = True     # False: the clicked spot changes on screen only (live / recording)
        self._status_text = ""
        self.pinned = False
        self._pending: Target | None = None
        self._ctx: dict = {}
        self._anchor: QRect | None = None          # where the card was opened (global rect)

        self.setGraphicsEffect(self._shadow_effect())   # elevation by shadow only (no border)
        self._show_timer = QTimer(self, singleShot=True, timeout=self._open_pending)
        self._hide_timer = QTimer(self, singleShot=True, timeout=self._auto_hide)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("sectionTitle")
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        head.addWidget(self.title, 1)
        self.play_btn = QPushButton("Play")
        self.play_btn.setProperty("flat", True)
        self.play_btn.setCursor(Qt.PointingHandCursor)
        self.play_btn.setToolTip("Hear this part of the recording")
        self.play_btn.clicked.connect(self._play)
        self.play_btn.hide()
        head.addWidget(self.play_btn)
        self.close_btn = QPushButton("Close")
        self.close_btn.setProperty("flat", True)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.dismiss)
        head.addWidget(self.close_btn)
        lay.addLayout(head)

        self.status = QLabel()
        self.status.setProperty("muted", True)
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        # --- word mode
        self.word_box = QWidget()
        wl = QVBoxLayout(self.word_box)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(8)
        row = QHBoxLayout()
        self.fix_edit = QLineEdit()
        self.fix_edit.setPlaceholderText("Correct spelling")
        self.fix_edit.returnPressed.connect(self._fix)
        self.fix_edit.textChanged.connect(self._fix_text_changed)
        row.addWidget(self.fix_edit, 1)
        self.fix_btn = QPushButton("Fix")
        self.fix_btn.setProperty("accent", True)
        self.fix_btn.setCursor(Qt.PointingHandCursor)
        self.fix_btn.setToolTip("Change only this spot. The vocabulary isn't changed.")
        self.fix_btn.clicked.connect(self._fix)
        row.addWidget(self.fix_btn)
        wl.addLayout(row)
        acts = QHBoxLayout()
        acts.setSpacing(6)
        self.fix_all_btn = QPushButton("Fix everywhere")
        self.fix_all_btn.setToolTip("Fix it here and save the correction to the vocabulary, "
                                    "so it's fixed in every transcript")
        self.fix_all_btn.clicked.connect(self._fix_everywhere)
        self.fix_all_btn.setCursor(Qt.PointingHandCursor)
        acts.addWidget(self.fix_all_btn)
        self.known_btn = QPushButton("Spelled right")
        self.known_btn.setToolTip("Add to the vocabulary: the transcriber is told to expect this word")
        self.known_btn.clicked.connect(self._known)
        self.ignore_btn = QPushButton("Ignore")
        self.ignore_btn.setToolTip("Spelled right, but don't use it as a hint and never ask about it")
        self.ignore_btn.clicked.connect(self._ignore)
        self.forget_btn = QPushButton("Remove")
        self.forget_btn.setToolTip("Remove this word (and corrections that produce it) from the vocabulary")
        self.forget_btn.clicked.connect(self._forget)
        for b in (self.known_btn, self.ignore_btn, self.forget_btn):
            b.setCursor(Qt.PointingHandCursor)
            acts.addWidget(b)
        acts.addStretch(1)
        wl.addLayout(acts)
        where = QHBoxLayout()
        lab = QLabel("Save to")
        lab.setProperty("muted", True)
        where.addWidget(lab)
        self.where = Combo()
        self.where.currentIndexChanged.connect(self._refresh_status)
        where.addWidget(self.where, 1)
        wl.addLayout(where)
        lay.addWidget(self.word_box)

        # --- speaker mode
        self.speaker_box = QWidget()
        sl = QHBoxLayout(self.speaker_box)
        sl.setContentsMargins(0, 0, 0, 0)
        self.char_edit = QLineEdit()
        self.char_edit.setPlaceholderText("Custom name")
        self.char_edit.returnPressed.connect(self._save_character)
        sl.addWidget(self.char_edit, 1)
        self.char_btn = QPushButton("Save")
        self.char_btn.setProperty("accent", True)
        self.char_btn.setCursor(Qt.PointingHandCursor)
        self.char_btn.clicked.connect(self._save_character)
        sl.addWidget(self.char_btn)
        lay.addWidget(self.speaker_box)

        # --- who said it (Sessions): one button per person
        self.who_box = QWidget()
        wv = QVBoxLayout(self.who_box)
        wv.setContentsMargins(0, 0, 0, 0)
        wv.setSpacing(8)
        self.who_label = QLabel("Who said this?")
        self.who_label.setProperty("muted", True)
        wv.addWidget(self.who_label)
        self.who_grid = QGridLayout()
        self.who_grid.setHorizontalSpacing(6)
        self.who_grid.setVerticalSpacing(6)
        wv.addLayout(self.who_grid)
        self.who_buttons: list[QPushButton] = []
        lay.addWidget(self.who_box)
        self.who_box.hide()

        for w in (self.fix_edit, self.char_edit, self.where):
            w.installEventFilter(self)

    # ================================================================== hover logic
    def on_hover(self, t: Target | None, ctx: dict) -> None:
        """From TranscriptView.hovered. ctx: campaign slug/name, speaker info lookup."""
        if self.pinned:
            return
        if t is None:
            self._show_timer.stop()
            if self.isVisible():
                self._hide_timer.start(HIDE_DELAY_MS)
            return
        self._hide_timer.stop()
        if self.isVisible() and t.same(self.target):
            return
        self._pending, self._ctx = t, ctx
        self._show_timer.start(SWITCH_DELAY_MS if self.isVisible() else SHOW_DELAY_MS)

    def on_click(self, t: Target | None, ctx: dict) -> None:
        """Click on a word/name: open now and focus the edit field. Click elsewhere: close."""
        self._show_timer.stop()
        if t is None:
            if self.isVisible():
                self.dismiss()
            return
        self._ctx = ctx
        self.open(t, focus=True)

    def _open_pending(self) -> None:
        if self._pending is not None:
            self.open(self._pending)

    def _auto_hide(self) -> None:
        if not self.pinned and not self.underMouse():
            self.dismiss()

    def enterEvent(self, e) -> None:
        self._hide_timer.stop()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        if not self.pinned:
            self._hide_timer.start(HIDE_DELAY_MS)
        super().leaveEvent(e)

    def eventFilter(self, obj, e) -> bool:
        if e.type() == QEvent.FocusIn:
            self.pinned = True                  # typing: stay open until done/Esc
        elif e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape:
            self.dismiss()
            return True
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(e)

    def dismiss(self) -> None:
        self._show_timer.stop()
        self._hide_timer.stop()
        self.pinned = False
        if self.isVisible():
            self.hide()
            self.closed.emit()
        self.target = None

    # ================================================================== content
    def open(self, t: Target, focus: bool = False) -> None:
        self.target = t
        self.who_box.hide()
        if t.kind == "word":
            self._open_word(t)
        elif t.kind == "range":
            self._open_range(t)
            focus = False
            self.pinned = True                  # a deliberate right-click: stay until done/Esc
        else:
            if not self._open_speaker(t):
                return
        self._place(t.rect)
        self.play_btn.setVisible(t.kind == "word" and callable(self._ctx.get("play")))
        if not self.isVisible():
            self.show()
        self.raise_()
        if focus:
            self.pinned = True
            edit = self.fix_edit if t.kind == "word" else self.char_edit
            if edit.isVisibleTo(self):
                edit.setFocus()
                edit.selectAll()

    def _shadow_effect(self):
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(32)
        sh.setOffset(0, 8)
        sh.setColor(with_alpha("#5a3a1e", 0.18))
        return sh

    def _play(self) -> None:
        play = self._ctx.get("play")
        if callable(play) and self.target is not None:
            play(self.target)

    def _fit_height(self) -> None:
        """Height for the card's fixed width (wrapped hint text included)."""
        lay = self.layout()
        h = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        self.resize(self.width(), max(h, lay.totalMinimumSize().height()))

    def _refit(self) -> None:
        """The text changed while open (a longer hint): grow to fit instead of squeezing."""
        if self.isVisible() and self._anchor is not None:
            self._place(self._anchor)

    def _place(self, global_rect: QRect) -> None:
        host = self.parentWidget()
        self._anchor = QRect(global_rect)
        self._fit_height()
        top_left = host.mapFromGlobal(global_rect.bottomLeft()) + QPoint(-10, 8)
        x = min(max(8, top_left.x()), host.width() - self.width() - 8)
        y = top_left.y()
        if y + self.height() > host.height() - 8:             # no room below: open above
            y = host.mapFromGlobal(global_rect.topLeft()).y() - self.height() - 8
        self.move(x, max(8, y))

    # ---------------------------------------------------------------- word
    def _targets(self) -> list[tuple[str, str]]:
        out = []
        slug = self._ctx.get("campaign_slug")
        if slug:
            try:
                c = load_campaign(slug)
                out.append((f"{c.name}", str(c.vocab_path)))
            except FileNotFoundError:
                pass
        out.append(("All groups", str(COMMON_VOCAB_PATH)))
        return out

    def _open_word(self, t: Target) -> None:
        self.word_box.show()
        self.speaker_box.hide()
        self.title.setText(vocab_edit.clean_word(t.text))
        self.where.blockSignals(True)
        cur = self.where.currentData()
        self.where.clear()
        for label, path in self._targets():
            self.where.addItem(label, path)
        i = self.where.findData(cur)
        self.where.setCurrentIndex(i if i >= 0 else 0)
        self.where.blockSignals(False)
        self.fix_edit.setText(vocab_edit.clean_word(t.text))
        self.fix_edit.setPlaceholderText("What was really said" if self._is_phrase()
                                         else "Correct spelling (or several words)")
        self._refresh_status()

    def _is_phrase(self) -> bool:
        return bool(self.target) and len(vocab_edit.clean_word(self.target.text).split()) > 1

    def _vf(self) -> VocabFile:
        from pathlib import Path
        return VocabFile.load(Path(self.where.currentData()))

    def _refresh_status(self, *_) -> None:
        if not self.target or self.target.kind != "word":
            return
        info = vocab_edit.word_info(self.target.text, self._vf())
        self._everyday = info.everyday and not info.correction_to
        self._status_text = info.status
        self.status.setText(info.status)
        self.forget_btn.setVisible(bool(info.in_words or info.ignored or info.corrected_from
                                        or info.correction_to))
        self.known_btn.setEnabled(not info.in_words)
        self.ignore_btn.setEnabled(not info.ignored)
        self.ignore_btn.setVisible(not self._is_phrase())    # the ignore list holds single words
        self._fix_text_changed()

    def _fix_text_changed(self, *_) -> None:
        cur = vocab_edit.clean_word(self.target.text) if self.target else ""
        ok = bool(self.fix_edit.text().strip()) and self.fix_edit.text().strip() != cur
        self.fix_btn.setEnabled(ok)
        self.fix_all_btn.setEnabled(ok)
        if ok:
            text = "Fix changes only this spot. Fix everywhere also saves it to the vocabulary."
            if getattr(self, "_everyday", False):
                # "may" -> "Mae": a real "may" must stay. Say so before the fix is made.
                what = f"“{cur}” is everyday English" if self._is_phrase() else f"“{cur}” is an everyday word"
                text += f" {what}, so elsewhere it's only changed where the transcriber was unsure of it."
            self.status.setText(text)
        elif self.status.text() != self._status_text:
            self.status.setText(self._status_text)
        self._refit()

    def _save(self, change, *args, new_text=None) -> None:
        vf = self._vf()
        heard = vocab_edit.clean_word(self.target.text)
        if change(vf, *args):
            vf.save()
            self.vocab_changed.emit(heard, new_text, str(vf.path))
        self.dismiss()

    def _fix(self) -> None:
        """Fix (or Enter): this spot only."""
        if self.target and self.fix_btn.isEnabled():
            t, new = self.target, " ".join(self.fix_edit.text().split())
            self.fixed_target = None
            self.dismiss()
            self.fixed_here.emit(t, vocab_edit.clean_word(t.text), new)

    def _fix_everywhere(self) -> None:
        """Fix it here and save the correction to the vocabulary."""
        if self.target and self.fix_all_btn.isEnabled():
            new = self.fix_edit.text().strip()
            self.fixed_target = self.target
            self._save(vocab_edit.correct, self.target.text, new, new_text=new)

    def _known(self) -> None:
        self.fixed_target = None
        if self.target:
            self._save(vocab_edit.add_word, self.target.text)

    def _ignore(self) -> None:
        self.fixed_target = None
        if self.target:
            self._save(vocab_edit.ignore, self.target.text)

    def _forget(self) -> None:
        self.fixed_target = None
        if self.target:
            self._save(vocab_edit.forget, self.target.text)

    # ---------------------------------------------------------------- speaker
    def _open_speaker(self, t: Target) -> bool:
        who = self._ctx.get("speaker")          # {"uid", "name", "username", "character"} or None
        self.word_box.hide()
        self.speaker_box.show()
        self.title.setText(t.text)
        slug = self._ctx.get("campaign_slug")
        if not who:
            self.status.setText("Several people, or someone Discord couldn't identify."
                                + ("" if callable(self._ctx.get("assign")) else
                                   " Hover a single name to set a custom name."))
            self.speaker_box.hide()
        elif not slug:
            self.status.setText("Choose a group to give people custom names.")
            self.speaker_box.hide()
        else:
            uname = f"@{who['username']}" if who.get("username") else "Discord user"
            self.status.setText(f"{who.get('name', '')}  ·  {uname}  ·  custom name in "
                                f"{self._ctx.get('campaign_name') or slug}")
            self.char_edit.setText(who.get("character") or "")
        self._fill_who(self._ctx.get("current"),
                       "Who said this turn?" if not who else "Said by someone else? Give the turn to:")
        return True

    # ---------------------------------------------------------------- who said it
    def _fill_who(self, current: list[str] | None, label: str) -> bool:
        """Buttons for everyone ctx["choices"] lists; False if reassigning isn't possible here."""
        choices = self._ctx.get("choices") or []
        if not callable(self._ctx.get("assign")) or not choices:
            return False
        for b in self.who_buttons:
            self.who_grid.removeWidget(b)
            b.deleteLater()
        self.who_buttons = []
        for i, (name, speakers) in enumerate(choices):
            b = QPushButton(name)
            b.setCursor(Qt.PointingHandCursor)
            if current is not None and list(speakers) == list(current):
                b.setEnabled(False)
                b.setToolTip("Already theirs")
            b.clicked.connect(lambda _c=False, n=name, sp=list(speakers): self._assign(n, sp))
            self.who_grid.addWidget(b, i // 2, i % 2)
            self.who_buttons.append(b)
        self.who_label.setText(label)
        self.who_box.show()
        return True

    def _assign(self, name: str, speakers: list[str]) -> None:
        assign = self._ctx.get("assign")
        if callable(assign) and self.target is not None:
            assign(self.target, name, speakers)
        self.dismiss()

    def _open_range(self, t: Target) -> None:
        self.word_box.hide()
        self.speaker_box.hide()
        text = " ".join(t.text.split())
        self.title.setText("Who said this?")
        self.status.setText(f"“{text[:90]}{'…' if len(text) > 90 else ''}”")
        if not self._fill_who(self._ctx.get("current"), "Give it to:"):
            self.status.setText("Open the session in Sessions to change who said what.")

    def _save_character(self) -> None:
        who = self._ctx.get("speaker")
        if not who:
            return
        self.character_set.emit(who.get("uid"), who.get("username") or "", self.char_edit.text().strip())
        self.dismiss()
