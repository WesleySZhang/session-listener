"""A dropdown whose list opens inside the window, styled as an extension of the box.

Qt's own combo popup is a separate top-level window that covers the box and is styled
differently. `Combo` keeps QComboBox's API (model, currentIndex, signals) but shows its
list as a child overlay of the window, just below the box (or above it near the bottom
edge), revealed with a short height animation.
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFrame, QGraphicsDropShadowEffect, QListView,
    QStyledItemDelegate, QWidget,
)

from .theme import tokens, with_alpha

GAP = 4            # between the box and the list
INSET = 4          # list inset inside the panel's border
ROW_H = 28
OPEN_MS = 170
CLOSE_MS = 110
EDGE = 8           # keep this far from the window's edges


SEP_H = 9


def _is_separator(index) -> bool:
    return index.data(Qt.AccessibleDescriptionRole) == "separator"


class _Delegate(QStyledItemDelegate):
    """Separators (QComboBox.insertSeparator) as a thin line instead of an empty row."""

    def sizeHint(self, option, index) -> QSize:
        if _is_separator(index):
            return QSize(10, SEP_H)
        sz = super().sizeHint(option, index)
        return QSize(sz.width(), max(ROW_H, sz.height()))

    def paint(self, painter, option, index) -> None:
        if _is_separator(index):
            y = option.rect.center().y()
            painter.save()
            painter.setPen(QColor(tokens().line))
            painter.drawLine(option.rect.left() + 4, y, option.rect.right() - 4, y)
            painter.restore()
            return
        super().paint(painter, option, index)


class _Panel(QFrame):
    def __init__(self, combo: "Combo", host: QWidget):
        super().__init__(host)
        self.setObjectName("comboPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.combo = combo
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(24)
        sh.setOffset(0, 6)
        sh.setColor(with_alpha("#5a3a1e", 0.16))
        self.setGraphicsEffect(sh)
        self.list = QListView(self)
        self.list.setObjectName("comboList")
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setItemDelegate(_Delegate(self.list))
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setMouseTracking(True)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setFocusPolicy(Qt.StrongFocus)
        self.list.clicked.connect(lambda idx: combo._pick(idx.row()))
        self.list.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, ev) -> bool:
        if obj is self.list and ev.type() == QEvent.KeyPress:
            k = ev.key()
            if k in (Qt.Key_Return, Qt.Key_Enter):
                idx = self.list.currentIndex()
                if idx.isValid():
                    self.combo._pick(idx.row())
                return True
            if k == Qt.Key_Escape or (k == Qt.Key_Up and ev.modifiers() & Qt.AltModifier):
                self.combo.hidePopup()
                return True
            if k in (Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_F4):
                self.combo.hidePopup()
                return True
        return super().eventFilter(obj, ev)


class Combo(QComboBox):
    """QComboBox with an in-window list (see module docstring)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._panel: _Panel | None = None
        self._host: QWidget | None = None
        self._open = False
        self._up = False
        self._full = QRect()
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._frame)
        self._anim.finished.connect(self._anim_done)

    # ------------------------------------------------------------------ state
    def popup_open(self) -> bool:
        return self._open

    @property
    def panel(self) -> _Panel | None:
        return self._panel

    # ------------------------------------------------------------------ open / close
    def showPopup(self) -> None:
        if self._open or self.count() == 0 or not self.isEnabled():
            return
        host = self.window()
        if self._panel is None or self._host is not host:
            if self._panel is not None:
                self._panel.deleteLater()
            self._host = host
            self._panel = _Panel(self, host)
        p = self._panel
        lst = p.list
        if lst.model() is not self.model():
            lst.setModel(self.model())
            m = self.model()
            for sig in (m.rowsInserted, m.rowsRemoved, m.modelReset, m.layoutChanged):
                sig.connect(self._model_changed)
        lst.setModelColumn(self.modelColumn())
        lst.setRootIndex(self.rootModelIndex())
        self._geometry()
        cur = self.model().index(self.currentIndex(), self.modelColumn(), self.rootModelIndex())
        lst.setCurrentIndex(cur)
        lst.scrollTo(cur, QAbstractItemView.PositionAtCenter)
        self._open = True
        app = QApplication.instance()
        app.installEventFilter(self)
        p.raise_()
        p.show()
        self._run(0.0, 1.0, OPEN_MS, QEasingCurve.OutExpo)
        lst.setFocus(Qt.PopupFocusReason)

    def hidePopup(self, animate: bool = True) -> None:
        if not self._open:
            return
        self._open = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self.isVisible() and self.isEnabled():
            self.setFocus(Qt.PopupFocusReason)
        if animate and self._panel is not None and self._panel.isVisible():
            start = self._anim.currentValue() if self._anim.state() == QVariantAnimation.Running else 1.0
            self._run(float(start or 1.0), 0.0, CLOSE_MS, QEasingCurve.InCubic)
        elif self._panel is not None:
            self._anim.stop()
            self._panel.hide()

    def _run(self, a: float, b: float, ms: int, curve) -> None:
        self._anim.stop()
        self._anim.setStartValue(a)
        self._anim.setEndValue(b)
        self._anim.setDuration(ms)
        self._anim.setEasingCurve(curve)
        self._frame(a)
        self._anim.start()

    def _anim_done(self) -> None:
        if not self._open and self._panel is not None:
            self._panel.hide()

    def _frame(self, f) -> None:
        p = self._panel
        if p is None or self._full.isNull():
            return
        full = self._full
        h = max(1, round(full.height() * float(f)))
        if self._up:
            p.setGeometry(full.x(), full.bottom() + 1 - h, full.width(), h)
            p.list.move(1 + INSET, h - full.height() + 1 + INSET)      # anchored to the box side
        else:
            p.setGeometry(full.x(), full.y(), full.width(), h)
            p.list.move(1 + INSET, 1 + INSET)

    def _geometry(self) -> None:
        host, p = self._host, self._panel
        lst = p.list
        n = self.count()
        rows = min(n, max(1, self.maxVisibleItems()))
        row_h = ROW_H
        chrome = 2 * (1 + INSET)
        want_h = sum(lst.sizeHintForRow(i) for i in range(rows)) + chrome
        box = QRect(self.mapTo(host, QPoint(0, 0)), self.size())
        below = host.height() - EDGE - (box.bottom() + 1 + GAP)
        above = box.top() - GAP - EDGE
        self._up = want_h > below and above > below
        h = min(want_h, max(row_h * min(3, rows) + chrome, above if self._up else below))
        h = max(row_h + chrome, h)
        w = min(box.width(), host.width() - 2 * EDGE)      # one piece with the box; long items elide
        x = min(max(EDGE, box.x()), host.width() - EDGE - w)
        y = box.top() - GAP - h if self._up else box.bottom() + 1 + GAP
        self._full = QRect(x, y, w, h)
        lst.setFixedSize(w - chrome, h - chrome)

    # ------------------------------------------------------------------ picking
    def _pick(self, row: int) -> None:
        idx = self.model().index(row, self.modelColumn(), self.rootModelIndex())
        if idx.isValid() and not (idx.flags() & Qt.ItemIsEnabled):
            return                                         # separator / disabled item: stay open
        if 0 <= row < self.count():
            self.setCurrentIndex(row)
            self.hidePopup()
            self.activated.emit(row)
            self.textActivated.emit(self.itemText(row))
        else:
            self.hidePopup()

    def _model_changed(self, *_a) -> None:
        if self._open:
            self.hidePopup(animate=False)

    # ------------------------------------------------------------------ closing triggers
    def eventFilter(self, obj, ev) -> bool:
        if not self._open:
            return False
        t = ev.type()
        if t == QEvent.MouseButtonPress:
            gp = ev.globalPosition().toPoint()
            p = self._panel
            in_panel = p is not None and QRect(p.mapToGlobal(QPoint(0, 0)), p.size()).contains(gp)
            in_box = QRect(self.mapToGlobal(QPoint(0, 0)), self.size()).contains(gp)
            if in_box:
                self.hidePopup()             # toggle: clicking the box closes it
                return True
            if not in_panel:
                self.hidePopup()             # outside: close, but let the click through
        elif t == QEvent.Wheel and obj is not None and isinstance(obj, QWidget) and self._panel is not None \
                and not (obj is self._panel or self._panel.isAncestorOf(obj)):
            self.hidePopup(animate=False)    # the page scrolls: the list would be left floating
        elif obj is self._host and t in (QEvent.Resize, QEvent.Move, QEvent.WindowDeactivate, QEvent.Hide):
            self.hidePopup(animate=False)
        return False

    def hideEvent(self, e) -> None:
        self.hidePopup(animate=False)
        super().hideEvent(e)

    def changeEvent(self, e) -> None:
        if e.type() == QEvent.EnabledChange and not self.isEnabled():
            self.hidePopup(animate=False)
        super().changeEvent(e)

    def wheelEvent(self, e) -> None:
        # The wheel never changes the choice: scrolling a page past a closed dropdown must scroll
        # the page, not pick another option. (The open list scrolls itself.)
        e.ignore()
