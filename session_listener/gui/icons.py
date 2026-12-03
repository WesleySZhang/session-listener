"""Tray / window icons, painted with QPainter (no asset files).

state_icon(state)  -> QIcon for one of the controller states
app_icon()         -> the application/window icon

Needs a QGuiApplication to exist before the first call.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap

COLORS = {
    "idle": "#8f8178",        # warm grey (matches the theme's neutrals)
    "loading": "#e0a020",     # amber
    "starting": "#e0a020",
    "finishing": "#e0a020",
    "recording": "#d93025",   # red
    "error": "#8b0000",       # dark red
}
APP_COLOR = "#c2410c"      # the theme's accent
SIZES = (16, 20, 24, 32, 48, 64, 128, 256)

_cache: dict[str, QIcon] = {}


def _mic(p: QPainter, s: float, color: QColor) -> None:
    """A microphone glyph filling an s x s square."""
    pen = QPen(color, max(1.0, s * 0.08))
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    # capsule
    p.setBrush(QBrush(color))
    w, h = s * 0.34, s * 0.52
    p.drawRoundedRect(QRectF((s - w) / 2, s * 0.08, w, h), w / 2, w / 2)
    # cradle
    p.setBrush(Qt.NoBrush)
    cw = s * 0.56
    path = QPainterPath()
    path.moveTo((s - cw) / 2, s * 0.40)
    path.cubicTo((s - cw) / 2, s * 0.80, (s + cw) / 2, s * 0.80, (s + cw) / 2, s * 0.40)
    p.drawPath(path)
    # stand
    p.drawLine(QPointF(s / 2, s * 0.70), QPointF(s / 2, s * 0.88))
    p.drawLine(QPointF(s * 0.32, s * 0.90), QPointF(s * 0.68, s * 0.90))


def _paint(size: int, state: str) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    color = QColor(COLORS.get(state, COLORS["idle"]))
    if state == "recording":
        # red disc with a white mic: unmistakable "on air"
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
        p.save()
        p.translate(size * 0.18, size * 0.18)
        _mic(p, size * 0.64, QColor("white"))
        p.restore()
    else:
        _mic(p, size, color)
    if state in ("loading", "starting", "finishing"):
        # small amber dot (busy)
        r = size * 0.30
        p.setPen(QPen(QColor("white"), max(1.0, size * 0.04)))
        p.setBrush(color)
        p.drawEllipse(QRectF(size - r - 0.5, size - r - 0.5, r, r))
    elif state == "error":
        r = size * 0.48
        rect = QRectF(size - r, size - r, r, r)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(COLORS["error"]))
        p.drawEllipse(rect)
        p.setPen(QColor("white"))
        f = QFont()
        f.setBold(True)
        f.setPixelSize(max(6, int(r * 0.8)))
        p.setFont(f)
        p.drawText(rect, Qt.AlignCenter, "!")
    p.end()
    return pm


def state_icon(state: str) -> QIcon:
    key = state if state in COLORS else "idle"
    if key not in _cache:
        icon = QIcon()
        for s in SIZES:
            icon.addPixmap(_paint(s, key))
        _cache[key] = icon
    return _cache[key]


def app_icon() -> QIcon:
    if "_app" not in _cache:
        icon = QIcon()
        for s in SIZES:
            pm = QPixmap(s, s)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(APP_COLOR))
            p.drawRoundedRect(QRectF(0.5, 0.5, s - 1, s - 1), s * 0.22, s * 0.22)
            p.translate(s * 0.18, s * 0.16)
            _mic(p, s * 0.64, QColor("white"))
            p.end()
            icon.addPixmap(pm)
        _cache["_app"] = icon
    return _cache["_app"]


def close_icon(color: str, size: int = 16) -> QIcon:
    """A thin drawn cross, for remove buttons."""
    icon = QIcon()
    for scale in (1, 2):
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        pm.setDevicePixelRatio(scale)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(color), 1.5)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        a, b = size * 0.3, size * 0.7
        p.drawLine(QPointF(a, a), QPointF(b, b))
        p.drawLine(QPointF(b, a), QPointF(a, b))
        p.end()
        icon.addPixmap(pm)
    return icon
