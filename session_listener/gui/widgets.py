"""Small animated widgets used by the main window."""
from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPropertyAnimation, QRectF, QSize, Qt, QVariantAnimation,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QScrollBar, QSizePolicy, QWidget,
)

from .theme import tokens


def _mix(a: QColor, b: QColor, f: float) -> QColor:
    return QColor(round(a.red() + (b.red() - a.red()) * f), round(a.green() + (b.green() - a.green()) * f),
                  round(a.blue() + (b.blue() - a.blue()) * f), round(a.alpha() + (b.alpha() - a.alpha()) * f))


class PulseDot(QWidget):
    """A coloured dot; pulses while `pulsing` (recording, loading)."""

    def __init__(self, size: int = 10, parent=None):
        super().__init__(parent)
        self._color = QColor(tokens().muted)
        self._glow = 0.0
        self.setFixedSize(size + 8, size + 8)
        self._d = size
        self._anim = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=1100, loopCount=-1)
        self._anim.setEasingCurve(QEasingCurve.InOutSine)
        self._anim.valueChanged.connect(self._tick)

    def _tick(self, v) -> None:
        self._glow = 1 - abs(v * 2 - 1)        # 0 -> 1 -> 0
        self.update()

    def set_state(self, color: str, pulsing: bool) -> None:
        self._color = QColor(color)
        if pulsing and self._anim.state() != QVariantAnimation.Running:
            self._anim.start()
        elif not pulsing:
            self._anim.stop()
            self._glow = 0.0
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QRectF(self.rect()).center()
        if self._glow > 0:
            halo = QColor(self._color)
            halo.setAlphaF(0.35 * self._glow)
            p.setBrush(halo)
            p.setPen(Qt.NoPen)
            r = self._d / 2 + 3 * self._glow + 1
            p.drawEllipse(c, r, r)
        p.setBrush(self._color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(c, self._d / 2, self._d / 2)


class Chip(QFrame):
    """Rounded status chip: [● Title  value]."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("chip")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 12, 4)
        lay.setSpacing(6)
        self.dot = PulseDot(7)
        self.title = QLabel(title)
        self.title.setProperty("muted", True)
        self.value = QLabel("-")
        self.value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.value.setMaximumWidth(340)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        lay.addWidget(self.dot)
        lay.addWidget(self.title)
        lay.addWidget(self.value, 1)
        self.restyle()

    def restyle(self) -> None:
        pass      # styled by the app stylesheet (QFrame#chip)

    def set(self, value: str, color: str | None = None, pulsing: bool = False, tip: str = "") -> None:
        fm = self.value.fontMetrics()
        self.value.setText(fm.elidedText(value, Qt.ElideMiddle, self.value.maximumWidth()))
        self.setToolTip(tip or value)
        self.dot.set_state(color or tokens().muted, pulsing)


class RecordButton(QPushButton):
    """Big pill button: Start (accent) / Stop (red) with a smooth colour change."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(QSize(176, 46))
        f = self.font()
        f.setPointSizeF(f.pointSizeF() + 2)
        f.setWeight(QFont.DemiBold)
        self.setFont(f)
        self._kind = "start"
        self._color = QColor(tokens().accent)
        self._hover = 0.0
        self._color_anim = QVariantAnimation(self, duration=260)
        self._color_anim.setEasingCurve(QEasingCurve.OutExpo)
        self._color_anim.valueChanged.connect(self._set_color)
        self._hover_anim = QVariantAnimation(self, duration=140)
        self._hover_anim.valueChanged.connect(self._set_hover)

    def _set_color(self, c) -> None:
        self._color = QColor(c)
        self.update()

    def _set_hover(self, v) -> None:
        self._hover = float(v)
        self.update()

    def target_color(self) -> QColor:
        t = tokens()
        if not self.isEnabled():
            return QColor(t.hover)
        return QColor(t.danger if self._kind == "stop" else t.accent)

    def set_kind(self, kind: str) -> None:
        """'start' | 'stop' | 'busy'"""
        self._kind = kind
        self.animate_color()

    def animate_color(self) -> None:
        self._color_anim.stop()
        self._color_anim.setStartValue(self._color)
        self._color_anim.setEndValue(self.target_color())
        self._color_anim.start()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.EnabledChange:
            self.animate_color()

    def enterEvent(self, e) -> None:
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:
        t = tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        c = self._color
        if self.isEnabled() and self._hover:
            c = _mix(c, QColor("#ffffff"), 0.10 * self._hover)
        if self.isDown():
            c = c.darker(112)
        path = QPainterPath()
        path.addRoundedRect(r, r.height() / 2, r.height() / 2)
        p.fillPath(path, c)
        fg = QColor((t.text if self._kind == "stop" and t.dark else "#ffffff") if self._kind == "stop"
                     else t.accent_text) if self.isEnabled() else QColor(t.muted)
        # glyph: ● start, ■ stop, nothing while busy
        fm = p.fontMetrics()
        text = self.text()
        gw = 12 if self._kind in ("start", "stop") and self.isEnabled() else 0
        total = fm.horizontalAdvance(text) + (gw + 10 if gw else 0)
        x = r.center().x() - total / 2
        cy = r.center().y()
        p.setPen(Qt.NoPen)
        p.setBrush(fg)
        if gw and self._kind == "start":
            p.drawEllipse(QRectF(x, cy - 6, 12, 12))
        elif gw:
            p.drawRoundedRect(QRectF(x + 1, cy - 5, 10, 10), 2, 2)
        p.setPen(fg)
        p.drawText(QRectF(x + (gw + 10 if gw else 0), r.top(), total, r.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, text)


def fade_in(w: QWidget, ms: int = 160) -> None:
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    a = QPropertyAnimation(eff, b"opacity", w)
    a.setDuration(ms)
    a.setStartValue(0.0)
    a.setEndValue(1.0)
    a.setEasingCurve(QEasingCurve.OutExpo)
    a.finished.connect(lambda: w.setGraphicsEffect(None))
    w.show()
    a.start()


def fade_out(w: QWidget, ms: int = 140, then=None) -> None:
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    a = QPropertyAnimation(eff, b"opacity", w)
    a.setDuration(ms)
    a.setStartValue(1.0)
    a.setEndValue(0.0)

    def done():
        w.hide()
        w.setGraphicsEffect(None)
        if then:
            then()
    a.finished.connect(done)
    a.start()


class SmoothScroller:
    """Animates a scrollbar to a value (used to glide to the newest transcript line)."""

    def __init__(self, bar: QScrollBar):
        self.bar = bar
        self.anim = QPropertyAnimation(bar, b"value", bar)
        self.anim.setDuration(220)
        self.anim.setEasingCurve(QEasingCurve.OutExpo)

    def to(self, value: int) -> None:
        self.anim.stop()
        if abs(self.bar.value() - value) < 2:
            self.bar.setValue(value)
            return
        self.anim.setStartValue(self.bar.value())
        self.anim.setEndValue(value)
        self.anim.start()

    @property
    def running(self) -> bool:
        return self.anim.state() == QPropertyAnimation.Running


class HeightAnimator:
    """Slide a widget open/closed by animating maximumHeight."""

    def __init__(self, w: QWidget, open_height: int = 180):
        self.w = w
        self.open_height = open_height
        self.anim = QPropertyAnimation(w, b"maximumHeight", w)
        self.anim.setDuration(200)
        self.anim.setEasingCurve(QEasingCurve.OutExpo)
        self.anim.finished.connect(self._done)
        self._target_open = False

    def set_open(self, on: bool, animate: bool = True) -> None:
        self._target_open = on
        self.anim.stop()
        if on:
            self.w.setVisible(True)
        if not animate:
            self.w.setMaximumHeight(self.open_height if on else 0)
            self.w.setVisible(on)
            return
        self.anim.setStartValue(self.w.maximumHeight() if self.w.isVisible() else 0)
        self.anim.setEndValue(self.open_height if on else 0)
        self.anim.start()

    def _done(self) -> None:
        if not self._target_open:
            self.w.setVisible(False)




class EmptyHint(QObject):
    """Paints a muted hint inside an item view while it shows no rows:
    `empty` when there are none, `no_match` when a filter hides them all."""

    def __init__(self, view, empty: str, no_match: str = "No matches."):
        super().__init__(view)
        self.view, self.empty, self.no_match = view, empty, no_match
        view.viewport().installEventFilter(self)
        m = view.model()
        vp = view.viewport()
        for sig in (m.rowsInserted, m.rowsRemoved, m.modelReset):
            sig.connect(vp.update)          # a slot of the viewport: disconnects when it's gone

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.Paint:
            n = self.view.model().rowCount()
            text = self.empty if n == 0 else (
                self.no_match if all(self.view.isRowHidden(r) for r in range(n)) else "")
            if text:                                    # no visible rows: nothing else to paint
                p = QPainter(obj)
                p.setPen(QColor(tokens().muted))
                r = obj.rect().adjusted(8, 10, -8, -8)
                p.drawText(r, int(Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap), text)
                p.end()
                return True
        return False
