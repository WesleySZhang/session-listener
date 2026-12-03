"""A small "help" button that shows instructions in a card while you hover it.

The card is an overlay inside the window (no separate window). It stays open while the mouse
is on the button or the card (so links in it can be clicked); clicking the button pins it open
until you click it again or press Esc.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtWidgets import QFrame, QGraphicsDropShadowEffect, QLabel, QPushButton, QVBoxLayout, QWidget

from .theme import with_alpha

HIDE_DELAY_MS = 300      # time to move the mouse from the button onto the card


class HelpCard(QFrame):
    def __init__(self, host: QWidget, html: str, width: int = 400):
        super().__init__(host)
        self.setObjectName("popover")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(width)
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(32)
        sh.setOffset(0, 8)
        sh.setColor(with_alpha("#5a3a1e", 0.18))
        self.setGraphicsEffect(sh)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        self.label = QLabel(html)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setOpenExternalLinks(True)
        self.label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        lay.addWidget(self.label)
        self.hide()


class HelpButton(QPushButton):
    """Flat button; hover (or click) shows `html` in a card below it."""

    def __init__(self, text: str, html: str, width: int = 400):
        super().__init__(text)
        self.setProperty("flat", True)
        self.setCursor(Qt.PointingHandCursor)
        self._html, self._width = html, width
        self.card: HelpCard | None = None
        self.pinned = False
        self._hide = QTimer(self, singleShot=True, interval=HIDE_DELAY_MS, timeout=self._maybe_hide)
        self.clicked.connect(self._toggle_pin)

    def _ensure_card(self) -> HelpCard:
        if self.card is None:
            self.card = HelpCard(self.window(), self._html, self._width)
            self.card.installEventFilter(self)
        return self.card

    def show_card(self) -> None:
        card = self._ensure_card()
        host = card.parentWidget()
        card.adjustSize()
        p = self.mapTo(host, QPoint(0, self.height() + 6))
        x = min(max(8, p.x()), host.width() - card.width() - 8)
        y = p.y()
        if y + card.height() > host.height() - 8:            # no room below: above the button
            y = self.mapTo(host, QPoint(0, 0)).y() - card.height() - 6
        card.move(x, max(8, y))
        card.show()
        card.raise_()

    def hide_card(self) -> None:
        self.pinned = False
        if self.card is not None:
            self.card.hide()

    def _maybe_hide(self) -> None:
        if self.pinned or self.underMouse() or (self.card is not None and self.card.underMouse()):
            return
        self.hide_card()

    def _toggle_pin(self) -> None:
        if self.pinned:
            self.hide_card()
        else:
            self.show_card()
            self.pinned = True

    def enterEvent(self, e) -> None:
        self._hide.stop()
        self.show_card()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hide.start()
        super().leaveEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self.hide_card()
        else:
            super().keyPressEvent(e)

    def eventFilter(self, obj, e) -> bool:
        if obj is self.card:
            if e.type() == QEvent.Enter:
                self._hide.stop()
            elif e.type() == QEvent.Leave:
                self._hide.start()
        return super().eventFilter(obj, e)

    def hideEvent(self, e) -> None:      # page switched away: don't leave the card floating
        self.hide_card()
        super().hideEvent(e)
