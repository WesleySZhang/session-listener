"""Inline notice bar: messages, confirmations and progress inside the page, never a new window.

    n = Notice()                          # put it in a layout; hidden until used
    n.show_message("Saved.", kind="success", timeout_ms=2500)
    n.show_message("Delete this session?", kind="error",
                   actions=[("Delete", do_delete, "danger"), ("Cancel", None, "flat")])
    n.show_progress("Exporting ...")      # indeterminate bar, until show_message/clear

kind: "info" (orange tint) | "success" | "error". An action with callback None just closes.
Action style: "accent" | "danger" | "flat" | "" (plain).
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton

from .widgets import HeightAnimator


class Notice(QFrame):
    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("notice")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 10, 9)
        lay.setSpacing(10)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setOpenExternalLinks(False)
        lay.addWidget(self.label, 1)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedWidth(120)
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)
        self._actions_lay = QHBoxLayout()
        self._actions_lay.setSpacing(6)
        lay.addLayout(self._actions_lay)
        self.close_btn = QPushButton("Dismiss")
        self.close_btn.setProperty("flat", True)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.clear)
        lay.addWidget(self.close_btn)
        self._timer = QTimer(self, singleShot=True, timeout=self.clear)
        self._anim = HeightAnimator(self, 80)
        self._anim.set_open(False, animate=False)
        self.buttons: list[QPushButton] = []

    @property
    def text(self) -> str:
        return self.label.text()

    def _kind(self, kind: str) -> None:
        self.setProperty("kind", kind)
        self.style().unpolish(self)
        self.style().polish(self)

    def show_message(self, text: str, kind: str = "info",
                     actions: list[tuple[str, Callable | None, str]] | None = None,
                     timeout_ms: int | None = None, closable: bool = True) -> None:
        self._timer.stop()
        self._kind(kind)
        self.label.setText(text)
        self.bar.hide()
        self._set_actions(actions or [])
        self.close_btn.setVisible(closable and not actions)
        self._open()
        if timeout_ms:
            self._timer.start(timeout_ms)

    def show_progress(self, text: str) -> None:
        self._timer.stop()
        self._kind("info")
        self.label.setText(text)
        self._set_actions([])
        self.close_btn.hide()
        self.bar.show()
        self._open()

    def _open(self) -> None:
        self.adjustSize()
        self._anim.open_height = max(44, self.sizeHint().height())
        self._anim.set_open(True)

    def _set_actions(self, actions) -> None:
        for b in self.buttons:
            b.deleteLater()
        self.buttons = []
        for label, cb, style in actions:
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            if style:
                b.setProperty(style, True)
            b.clicked.connect(lambda _=False, cb=cb: self._run(cb))
            self._actions_lay.addWidget(b)
            self.buttons.append(b)

    def _run(self, cb) -> None:
        self.clear()
        if cb:
            cb()

    def clear(self) -> None:
        self._timer.stop()
        if self.isVisible():
            self._anim.set_open(False)
        self.closed.emit()

    def is_showing(self) -> bool:
        return self.isVisible() and self._anim._target_open
