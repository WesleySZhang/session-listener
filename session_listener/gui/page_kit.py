"""Building blocks shared by the in-window pages (Settings, Campaign, Vocabulary).

A page is: a fixed header (title, muted subtitle, inline Notice), a body (scrolling or not),
and optionally a fixed footer with the page's actions, separated by one hairline.
Content sits in a left-aligned column of at most COLUMN_W px. Spacing is on a 4px grid:
tight inside a group, generous between sections. No boxes.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
    QWidget,
)

from .notice import Notice

MARGIN_X = 32
MARGIN_TOP = 28
COLUMN_W = 640
LABEL_W = 168          # label column of a form grid
SECTION_GAP = 36       # between sections
GROUP_GAP = 12         # between rows of a section


def muted(text: str = "", wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    lab.setProperty("muted", True)
    lab.setWordWrap(wrap)
    return lab


def hairline() -> QFrame:
    f = QFrame()
    f.setObjectName("hairline")
    f.setFrameShape(QFrame.NoFrame)
    return f


def button(text: str, kind: str = "", slot=None, tip: str = "") -> QPushButton:
    """kind: "accent" | "flat" | "danger" | "" (plain)."""
    b = QPushButton(text)
    if kind:
        b.setProperty(kind, True)
    b.setCursor(Qt.PointingHandCursor)
    if slot is not None:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def _column(parent_layout, top: int, bottom: int, stretch: int = 0) -> QVBoxLayout:
    """A left-aligned column (max COLUMN_W) with the page's side margins."""
    row = QHBoxLayout()
    row.setContentsMargins(MARGIN_X, top, MARGIN_X, bottom)
    row.setSpacing(0)
    col_w = QWidget()
    col_w.setMaximumWidth(COLUMN_W)
    col_w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred if not stretch else QSizePolicy.Expanding)
    col = QVBoxLayout(col_w)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(0)
    row.addWidget(col_w, 1)
    row.addStretch(0)
    parent_layout.addLayout(row, stretch)
    return col


class PageFrame:
    """Lays out `page` (objectName "page") and exposes .title, .subtitle, .notice, .body, .footer."""

    def __init__(self, page: QWidget, title: str, subtitle: str = "", scroll: bool = True,
                 footer: bool = True):
        page.setObjectName("page")
        page.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = _column(outer, MARGIN_TOP, 0)
        self.title = QLabel(title)
        self.title.setObjectName("pageTitle")
        head.addWidget(self.title)
        self.subtitle = muted(subtitle)
        self.subtitle.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.subtitle.setVisible(bool(subtitle))
        head.addSpacing(4)
        head.addWidget(self.subtitle)
        self.notice = Notice()
        self._notice_gap = QWidget()
        self._notice_gap.setFixedHeight(12)
        head.addWidget(self._notice_gap)
        head.addWidget(self.notice)

        if scroll:
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            inner = QWidget()
            inner_lay = QVBoxLayout(inner)
            inner_lay.setContentsMargins(0, 0, 0, 0)
            inner_lay.setSpacing(0)
            self.body = _column(inner_lay, 16, 28)
            inner_lay.addStretch(1)
            self.scroll.setWidget(inner)
            outer.addWidget(self.scroll, 1)
        else:
            self.scroll = None
            self.body = _column(outer, 16, 0 if footer else 24, stretch=1)

        self.footer: QHBoxLayout | None = None
        if footer:
            outer.addWidget(hairline())
            frow = QHBoxLayout()
            frow.setContentsMargins(MARGIN_X, 14, MARGIN_X, 16)
            frow.setSpacing(8)
            outer.addLayout(frow)
            self.footer = frow


def section(layout: QVBoxLayout, title: str, help_text: str = "", first: bool = False) -> QLabel:
    """Section heading + optional muted help, added to `layout`. Returns the help label."""
    if not first:
        layout.addSpacing(SECTION_GAP)
    t = QLabel(title)
    t.setObjectName("sectionTitle")
    layout.addWidget(t)
    h = muted(help_text)
    h.setVisible(bool(help_text))
    if help_text:
        layout.addSpacing(4)
    layout.addWidget(h)
    layout.addSpacing(16)
    return h


class FormGrid(QGridLayout):
    """Two columns: label (fixed width, muted-free, top-aligned to the field) | field (+ hint below)."""

    def __init__(self):
        super().__init__()
        self.setContentsMargins(0, 0, 0, 0)
        self.setHorizontalSpacing(16)
        self.setVerticalSpacing(0)
        self.setColumnMinimumWidth(0, LABEL_W)
        self.setColumnStretch(1, 1)
        self._row = 0

    def add(self, label: str, field, hint: str = "") -> QLabel | None:
        if self._row:
            self.setRowMinimumHeight(self._row, GROUP_GAP)
            self._row += 1
        lab = QLabel(label)
        lab.setFixedWidth(LABEL_W)
        lab.setMinimumHeight(32)
        lab.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        if label:
            self.addWidget(lab, self._row, 0, Qt.AlignTop)
        if isinstance(field, (QHBoxLayout, QVBoxLayout, QGridLayout)):
            self.addLayout(field, self._row, 1)
        else:
            self.addWidget(field, self._row, 1)
        self._row += 1
        h = None
        if hint:
            h = muted(hint)
            self.setRowMinimumHeight(self._row, 0)
            box = QVBoxLayout()
            box.setContentsMargins(0, 4, 0, 0)
            box.addWidget(h)
            self.addLayout(box, self._row, 1)
            self._row += 1
        return h


def with_button(field: QWidget, btn: QPushButton) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    row.addWidget(field, 1)
    row.addWidget(btn)
    return row
