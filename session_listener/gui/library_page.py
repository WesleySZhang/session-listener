"""Sessions: browse earlier transcripts, fix words, set custom names, export them.

Left: the sessions, grouped by group (newest first; pick one group or see all, search). Right: the reader. Words that may be
misheard are highlighted; hover one to fix it (same editor as the live view). "Edit text" makes
the transcript editable in place (type, drag text between lines, split/join lines); right-click
text or click a name to change who said it. Edits are saved as you go (edited.jsonl) and are
what gets exported. Export writes the transcript to the export folder; nothing here opens a new
window.

Sessions move between groups by drag and drop (hold Ctrl to copy), Cut / Copy / Paste (Ctrl+X/C/V
in the list) or the right-click menu. Under a session's title: its place in its group's
numbering (counted, a number of its own that later sessions continue from, or an extra session).
"""
from __future__ import annotations

import html
import os
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QGraphicsOpacityEffect, QGridLayout, QMenu, QSpinBox,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .. import library
from .combo import Combo
from ..library import has_audio, line_clip
from .line_audio import play_clip
from .hover_card import HoverCard
from .notice import Notice
from .tasks import run_task
from .theme import tokens
from .transcript_view import TranscriptView, word_key

STATUS_TEXT = {library.NEEDS_REVIEW: "Not exported", library.EXPORTED: "Exported",
               library.REVIEWED: "Reviewed", library.EMPTY: "Nothing said",
               library.EDITED: "Edited since export"}
UNEXPORTED = (library.NEEDS_REVIEW, library.EDITED)
EDIT_HINT = ("Editing. Type to fix the text, drag a selection to move it, Enter splits a line and "
             "Backspace at its start joins it to the line above. Right-click text or click a name to "
             "change who said it. Ctrl+Z undoes. Saved as you go.")


class SessionRow(QWidget):
    """Two lines: its title ("Session #7", its own name, "Extra session") or the date /
    date · duration · status."""

    def __init__(self, s: library.SessionSummary, recording: bool = False, label: str | None = None,
                 show_group: bool = True):
        super().__init__()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        from datetime import datetime
        yr = f" {s.start:%Y}" if s.start and s.start.year != datetime.now().year else ""
        when = f"{s.start:%a %d %b}{yr} · {s.start:%H:%M}" if s.start else s.dir.name
        self.title = QLabel(label or when)
        self.title.setStyleSheet("font-weight: 600;")
        top.addWidget(self.title, 1)
        t = tokens()
        if recording:
            st, color = "Recording", t.danger
        else:
            st = STATUS_TEXT.get(s.status, "")
            color = t.accent if s.status in UNEXPORTED else t.muted
        self.status = QLabel(st)
        self.status.setStyleSheet(f"color: {color}; font-size: 9pt;")
        top.addWidget(self.status)
        lay.addLayout(top)
        bits = ([when] if label else []) + ([s.title] if show_group and not label else [])
        if s.duration_s:
            bits.append(library.duration_text(s.duration_s))
        self.sub = QLabel(" · ".join(bits))
        self.sub.setProperty("muted", True)
        lay.addWidget(self.sub)


class _NumberSpin(QSpinBox):
    """The mouse wheel scrolls the page, never changes the number."""

    def wheelEvent(self, e) -> None:
        e.ignore()


class GroupHeader(QWidget):
    """A group's heading in the list: name, how many sessions, how many not exported. Click to fold."""

    def __init__(self, name: str, n: int, pending: int, folded: bool, on_click):
        super().__init__()
        self._on_click = on_click
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click to fold or unfold this group")
        grid = QGridLayout(self)
        grid.setContentsMargins(4, 14, 10, 6)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(1)
        t = tokens()
        self.chevron = QLabel("▸" if folded else "▾")
        self.chevron.setStyleSheet(f"color: {t.muted};")
        grid.addWidget(self.chevron, 0, 0)
        self.name = QLabel(name)
        self.name.setStyleSheet("font-weight: 600; font-size: 10.5pt;")
        self.name.setWordWrap(True)
        grid.addWidget(self.name, 0, 1)
        info = f"{n} session{'s' if n != 1 else ''}" if n else "No sessions"
        if pending:
            info += f" · <span style='color:{t.accent}'>{pending} to export</span>"
        self.count = QLabel(info)
        self.count.setProperty("muted", True)
        self.count.setStyleSheet("font-size: 9pt;")
        grid.addWidget(self.count, 1, 1)
        grid.setColumnStretch(1, 1)
        self.ensurePolished()
        for w in (self.chevron, self.name, self.count):
            w.ensurePolished()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._on_click()


ALL = "__all__"
MIME = "application/x-session-listener-sessions"


class SessionList(QListWidget):
    """The sessions list: drag sessions onto another group to move them (Ctrl: copy). The group
    under the pointer is outlined while dragging."""
    dropped = Signal(list, str, bool)          # session folders, group key ("" = no group), copy

    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDropIndicatorShown(False)
        self.setDefaultDropAction(Qt.MoveAction)
        self.hot: str | None = None            # group being dragged over

    def chosen(self) -> list[Path]:
        """The selected sessions (the current one if none is selected)."""
        out = [Path(it.data(Qt.UserRole)) for it in self.selectedItems() if it.data(Qt.UserRole)]
        cur = self.currentItem()
        if not out and cur is not None and cur.data(Qt.UserRole):
            out = [Path(cur.data(Qt.UserRole))]
        return out

    def group_at(self, pos) -> str | None:
        it = self.itemAt(pos)
        return None if it is None else (it.data(Qt.UserRole + 1) or "")

    def startDrag(self, actions) -> None:
        items = [it for it in self.selectedItems() if it.data(Qt.UserRole)]
        if not items:
            return
        mime = QMimeData()
        mime.setData(MIME, "\n".join(str(it.data(Qt.UserRole)) for it in items).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        w = self.itemWidget(items[0])
        if w is not None:
            pm = w.grab()
            drag.setPixmap(pm)
            drag.setHotSpot(QPoint(24, pm.height() // 2))
        drag.exec(Qt.MoveAction | Qt.CopyAction, Qt.MoveAction)
        self._set_hot(None)

    def _set_hot(self, key: str | None) -> None:
        if key != self.hot:
            self.hot = key
            self.viewport().update()

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasFormat(MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        key = self.group_at(e.position().toPoint()) if e.mimeData().hasFormat(MIME) else None
        self._set_hot(key)
        if key is None:
            e.ignore()
            return
        e.setDropAction(Qt.CopyAction if e.modifiers() & Qt.ControlModifier else Qt.MoveAction)
        e.accept()

    def dragLeaveEvent(self, e) -> None:
        self._set_hot(None)
        super().dragLeaveEvent(e)

    def dropEvent(self, e) -> None:
        key = self.group_at(e.position().toPoint())
        self._set_hot(None)
        if key is None or not e.mimeData().hasFormat(MIME):
            e.ignore()
            return
        dirs = [Path(x) for x in bytes(e.mimeData().data(MIME)).decode("utf-8").split("\n") if x]
        copy = bool(e.modifiers() & Qt.ControlModifier)
        e.setDropAction(Qt.CopyAction if copy else Qt.MoveAction)
        e.accept()                              # never let the list reorder its own items
        self.dropped.emit(dirs, key, copy)

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.hot is None:
            return
        rect = None
        for i in range(self.count()):
            it = self.item(i)
            if not it.isHidden() and (it.data(Qt.UserRole + 1) or "") == self.hot:
                r = self.visualItemRect(it)
                rect = r if rect is None else rect.united(r)
        if rect is None:
            return
        t = tokens()
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        fill = QColor(t.accent_soft)
        fill.setAlpha(150)
        p.setBrush(fill)
        p.setPen(QPen(QColor(t.accent), 2))
        p.drawRoundedRect(rect.adjusted(1, 1, -2, -2), 8, 8)
        p.end()


class LibraryPage(QWidget):
    """signals: character_set(campaign_slug, uid, username, character), vocab_changed()"""
    character_set = Signal(object, object, str, str)
    vocab_changed = Signal()
    count_changed = Signal(int)          # sessions not exported yet
    sessions_changed = Signal()          # moved, copied or renumbered (the live page's number may change)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("page")
        self.controller = controller
        self.current: Path | None = None
        self.reading: library.Reading | None = None
        self.summaries: list[library.SessionSummary] = []
        self._search_cache: dict[Path, str] = {}
        self._loading_for: Path | None = None
        self._next_idx = -1
        self.editing = False
        self._editing_for: Path | None = None
        self._save_timer = QTimer(self, singleShot=True, interval=700, timeout=self._save_edits)
        self._clip: tuple[str, list[Path]] | None = None      # ("cut" | "copy", session folders)
        self._num_timer = QTimer(self, singleShot=True, interval=700, timeout=self._number_typed)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- list column
        left = QWidget()
        left.setFixedWidth(300)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(24, 28, 12, 16)
        ll.setSpacing(12)
        title = QLabel("Sessions")
        title.setObjectName("pageTitle")
        ll.addWidget(title)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search what was said")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        ll.addWidget(self.search)
        self.group_pick = Combo()
        self.group_pick.setToolTip("Show one group's sessions, or all of them by group")
        self.group_pick.currentIndexChanged.connect(lambda *_: self._fill_list())
        ll.addWidget(self.group_pick)
        self.folded: set[str] = set()          # groups folded away in the "All groups" list
        self.list = SessionList()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setSpacing(1)
        self.list.currentItemChanged.connect(self._selected)
        self.list.dropped.connect(lambda dirs, key, copy: self.transfer(dirs, key, copy))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        self.list.setToolTip("Drag sessions onto another group to move them (hold Ctrl to copy). "
                             "Right-click for more.")
        for keys, fn in ((QKeySequence.Cut, lambda: self.clip("cut")), (QKeySequence.Copy, lambda: self.clip("copy")),
                         (QKeySequence.Paste, lambda: self.paste())):
            QShortcut(keys, self.list, fn, context=Qt.WidgetShortcut)
        ll.addWidget(self.list, 1)
        self.list_empty = QLabel("No sessions yet.\nRecordings appear here when you press Stop.")
        self.list_empty.setProperty("muted", True)
        self.list_empty.setWordWrap(True)
        ll.addWidget(self.list_empty)
        ll.addStretch(0)
        root.addWidget(left)

        sep = QFrame()
        sep.setObjectName("vhairline")
        root.addWidget(sep)

        # --- reader column
        self.reader_stack = QStackedWidget()
        root.addWidget(self.reader_stack, 1)

        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(40, 28, 40, 28)
        self.empty_label = QLabel("Choose a session to read it.")
        self.empty_label.setProperty("muted", True)
        el.addWidget(self.empty_label, 0, Qt.AlignTop)
        self.reader_stack.addWidget(empty)

        reader = QWidget()
        rl = QVBoxLayout(reader)
        rl.setContentsMargins(40, 28, 40, 16)
        rl.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(8)
        tcol = QVBoxLayout()
        tcol.setSpacing(4)
        self.r_title = QLabel()
        self.r_title.setObjectName("pageTitle")
        tcol.addWidget(self.r_title)
        self.r_meta = QLabel()
        self.r_meta.setProperty("muted", True)
        self.r_meta.setWordWrap(True)
        tcol.addWidget(self.r_meta)
        self.num_row = QWidget()
        nl = QHBoxLayout(self.num_row)
        nl.setContentsMargins(0, 4, 0, 0)
        nl.setSpacing(10)
        self.num_spin = _NumberSpin()
        self.num_spin.setRange(0, 9999)
        self.num_spin.setPrefix("Session #")
        self.num_spin.setToolTip("This session's number in its group. Sessions after it continue from it.")
        self.num_spin.valueChanged.connect(lambda *_: self._num_timer.start())
        self.num_spin.editingFinished.connect(self._number_typed)
        nl.addWidget(self.num_spin)
        self.num_extra = QCheckBox("Extra session (not numbered)")
        self.num_extra.setToolTip("Leave this session out of the numbering, e.g. a one-off or a session 0 "
                                  "you don't want counted. The sessions after it keep counting on.")
        self.num_extra.toggled.connect(self._extra_toggled)
        nl.addWidget(self.num_extra)
        self.num_auto = QPushButton("Count automatically")
        self.num_auto.setProperty("flat", True)
        self.num_auto.setCursor(Qt.PointingHandCursor)
        self.num_auto.setToolTip("Forget the number you set: count this session like the others")
        self.num_auto.clicked.connect(lambda: self._set_numbering(None, True))
        nl.addWidget(self.num_auto)
        nl.addStretch(1)
        tcol.addWidget(self.num_row)
        self.num_row.hide()
        head.addLayout(tcol, 1)
        self.export_btn = QPushButton("Export")
        self.export_btn.setProperty("accent", True)
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.clicked.connect(self.export_current)
        head.addWidget(self.export_btn, 0, Qt.AlignTop)
        self.edit_btn = QPushButton("Edit text")
        self.edit_btn.setCursor(Qt.PointingHandCursor)
        self.edit_btn.setToolTip("Change the words, move text between lines, split or join lines")
        self.edit_btn.clicked.connect(lambda: self.set_editing(not self.editing))
        head.addWidget(self.edit_btn, 0, Qt.AlignTop)
        self.folder_btn = QPushButton("Open folder")
        self.folder_btn.setCursor(Qt.PointingHandCursor)
        self.folder_btn.clicked.connect(self._open_folder)
        head.addWidget(self.folder_btn, 0, Qt.AlignTop)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("flat", True)
        self.delete_btn.setCursor(Qt.PointingHandCursor)
        self.delete_btn.clicked.connect(self._ask_delete)
        head.addWidget(self.delete_btn, 0, Qt.AlignTop)
        self.restore_btn = QPushButton("Restore original")
        self.restore_btn.setProperty("flat", True)
        self.restore_btn.setCursor(Qt.PointingHandCursor)
        self.restore_btn.setToolTip("Undo all your edits: back to the transcript as it was recorded")
        self.restore_btn.clicked.connect(self._ask_restore)
        self.restore_btn.hide()
        head.addWidget(self.restore_btn, 0, Qt.AlignTop)
        rl.addLayout(head)
        rl.addSpacing(14)
        self.notice = Notice()
        rl.addWidget(self.notice)
        rl.addSpacing(6)

        review = QHBoxLayout()
        review.setSpacing(8)
        self.review_label = QLabel()
        self.review_label.setWordWrap(True)
        review.addWidget(self.review_label, 1)
        self.next_btn = QPushButton("Next word")
        self.next_btn.setProperty("flat", True)
        self.next_btn.setCursor(Qt.PointingHandCursor)
        self.next_btn.setToolTip("Jump to the next highlighted word (Ctrl+N)")
        self.next_btn.setShortcut("Ctrl+N")
        self.next_btn.clicked.connect(self.next_word)
        review.addWidget(self.next_btn)
        rl.addLayout(review)
        rl.addSpacing(10)
        line = QFrame()
        line.setObjectName("hairline")
        rl.addWidget(line)
        rl.addSpacing(12)

        self.view = TranscriptView()
        self.view.auto_follow = False
        self.view.setMaximumWidth(860)
        self.view.edited.connect(lambda: self._save_timer.start())
        rl.addWidget(self.view, 1)
        self.reader_stack.addWidget(reader)

        self.hover_card = HoverCard(self)
        self.view.hovered.connect(lambda t: self.hover_card.on_hover(t, self._ctx(t)))
        self.view.clicked.connect(lambda t: self.hover_card.on_click(t, self._ctx(t)))
        self.view.play_requested.connect(self._play_line)
        self.view.remove_requested.connect(self._remove_line)
        self.hover_card.closed.connect(self.view.clear_hover)
        self.view.context_requested.connect(lambda t: self.hover_card.on_click(t, self._ctx(t)))
        self.hover_card.vocab_changed.connect(self._vocab_edited)
        self.hover_card.fixed_here.connect(self._fixed_here)
        self.hover_card.character_set.connect(self._character_edited)

    # ================================================================== list
    def _recording_dir(self) -> Path | None:
        eng = getattr(self.controller, "engine", None)
        st = getattr(eng, "store", None) if eng else None
        return Path(st.dir) if st else None

    def refresh(self, select: Path | str | None = None) -> None:
        keep = Path(select) if select else self.current
        try:
            self.summaries = library.list_summaries()
        except Exception as e:  # noqa: BLE001
            self.summaries = []
            self.notice.show_message(f"Could not list sessions: {html.escape(str(e))}", "error")
        self._fill_groups()
        self._fill_list(select=False)
        self.list_empty.setVisible(not self.summaries)
        self.list.setVisible(bool(self.summaries))
        self.group_pick.setVisible(sum(1 for g in self._groups() if g[2]) > 1)
        pending = sum(1 for s in self.summaries if s.status in UNEXPORTED)
        self.count_changed.emit(pending)
        if keep:
            self.select(keep)
        elif not self.summaries:
            self.empty_label.setText("Nothing recorded yet. Start a session on the Live page; "
                                     "it appears here when you press Stop.")
            self.reader_stack.setCurrentIndex(0)

    # ------------------------------------------------------------------ groups
    @staticmethod
    def _gkey(s: library.SessionSummary) -> str:
        return s.campaign_slug or ""

    def _groups(self) -> list[tuple[str, str, list]]:
        """(key, name, sessions newest first) per group, the most recently used group first."""
        by: dict[str, list] = {}
        for s in self.summaries:                      # summaries are newest first
            by.setdefault(self._gkey(s), []).append(s)
        out = [(k, v[0].title, v) for k, v in by.items()]
        out.sort(key=lambda g: (g[0] == "", -max((x.start.timestamp() if x.start else 0) for x in g[2])))
        if self.summaries:                            # groups without sessions: somewhere to drop them
            for k, name in self._all_groups():
                if k and k not in by:
                    out.insert(len([g for g in out if g[0]]), (k, name, []))
        return out

    @staticmethod
    def _all_groups() -> list[tuple[str, str]]:
        """(slug, name) of every group, then ("", "No group")."""
        from ..campaign import list_campaigns, load_campaign
        out = []
        for slug in list_campaigns():
            try:
                out.append((slug, load_campaign(slug).name))
            except Exception:  # noqa: BLE001
                out.append((slug, slug))
        out.sort(key=lambda g: g[1].lower())
        return out + [("", "No group")]

    def _numbers(self) -> dict[Path, int | None]:
        """Each session's number in its group (None: an extra session); see library.number_sessions."""
        return library.number_sessions(self.summaries)

    def _label(self, s: library.SessionSummary, nums: dict | None = None) -> str | None:
        """A session's title: its own name, "Session #n" or "Extra session" (None: not numbered,
        e.g. no group: show its date)."""
        if s.name:
            return s.name
        nums = self._numbers() if nums is None else nums
        return library.default_name(nums[Path(s.dir)]) if Path(s.dir) in nums else None

    def _fill_groups(self) -> None:
        cur = self.group_pick.currentData() or ALL
        self.group_pick.blockSignals(True)
        self.group_pick.clear()
        self.group_pick.addItem(f"All groups ({len(self.summaries)})", ALL)
        for k, name, ss_ in self._groups():
            if ss_:
                self.group_pick.addItem(f"{name} ({len(ss_)})", k)
        i = self.group_pick.findData(cur)
        self.group_pick.setCurrentIndex(i if i >= 0 else 0)
        self.group_pick.blockSignals(False)

    def show_group(self, key: str | None) -> None:
        """Show one group's sessions (its slug, "" = no group) or all of them (None)."""
        i = self.group_pick.findData(ALL if key is None else key)
        if i >= 0:
            self.group_pick.setCurrentIndex(i)

    def _toggle_group(self, key: str) -> None:
        self.folded.symmetric_difference_update({key})
        self._fill_list(select=False)

    def _fill_list(self, select: bool = True) -> None:
        """Rebuild the list for the chosen group (headers per group when showing all)."""
        rec = self._recording_dir()
        pick = self.group_pick.currentData() or ALL
        nums = self._numbers()
        self.list.blockSignals(True)
        self.list.clear()
        for k, name, ss_ in self._groups():
            if pick != ALL and k != pick:
                continue
            if pick == ALL:
                pend = sum(1 for x in ss_ if x.status in UNEXPORTED)
                head = QListWidgetItem()
                head.setFlags(Qt.NoItemFlags)             # not selectable; keyboard skips it
                head.setData(Qt.UserRole + 1, k)
                w = GroupHeader(name, len(ss_), pend, k in self.folded, lambda key=k: self._toggle_group(key))
                w.setFixedWidth(max(200, self.list.viewport().width() - 4))
                h = max(w.sizeHint().height(), w.heightForWidth(w.width()) if w.hasHeightForWidth() else 0)
                head.setSizeHint(QSize(240, h + 8))       # + room the style sheet fonts need
                self.list.addItem(head)
                self.list.setItemWidget(head, w)
                if k in self.folded:
                    continue
            for s in ss_:
                it = QListWidgetItem()
                it.setData(Qt.UserRole, str(s.dir))
                it.setData(Qt.UserRole + 1, k)
                row = SessionRow(s, recording=bool(rec and Path(s.dir) == rec),
                                 label=self._label(s, nums), show_group=False)
                if self._clip and self._clip[0] == "cut" and Path(s.dir) in self._clip[1]:
                    fade = QGraphicsOpacityEffect(row)     # cut: waiting to be pasted
                    fade.setOpacity(0.45)
                    row.setGraphicsEffect(fade)
                it.setSizeHint(QSize(240, row.sizeHint().height() + 10))
                self.list.addItem(it)
                self.list.setItemWidget(it, row)
        self.list.blockSignals(False)
        self._filter()
        if self.current:
            for i, it, d in self._session_items():
                if d == Path(self.current):
                    self.list.blockSignals(True)
                    self.list.setCurrentRow(i)
                    self.list.blockSignals(False)
                    break

    def _session_items(self):
        """(row, item, session folder) for every session row (not the group headers)."""
        for i in range(self.list.count()):
            it = self.list.item(i)
            v = it.data(Qt.UserRole)
            if v:
                yield i, it, Path(v)

    def select(self, d: Path | str) -> None:
        d = Path(d)
        s = next((x for x in self.summaries if Path(x.dir) == d), None)
        if s is not None:
            pick = self.group_pick.currentData() or ALL
            if pick != ALL and pick != self._gkey(s):
                self.show_group(None)                 # it's in another group: show all
            if self._gkey(s) in self.folded:
                self.folded.discard(self._gkey(s))
                self._fill_list(select=False)
        for i, _it, sd in self._session_items():
            if sd == d:
                if self.list.currentRow() == i:
                    self.open_session(d)
                else:
                    self.list.setCurrentRow(i)
                return

    def _filter(self, *_) -> None:
        q = self.search.text().strip().lower()
        shown: dict[str, int] = {}
        for _i, it, d in self._session_items():
            if not q:
                it.setHidden(False)
            else:
                if d not in self._search_cache:
                    try:
                        self._search_cache[d] = library.search_text(d)
                    except OSError:
                        self._search_cache[d] = ""
                s = next((x for x in self.summaries if Path(x.dir) == d), None)
                extra = f"{s.title} {' '.join(s.people)}".lower() if s else ""
                it.setHidden(q not in self._search_cache[d] and q not in extra)
            if not it.isHidden():
                k = it.data(Qt.UserRole + 1)
                shown[k] = shown.get(k, 0) + 1
        for i in range(self.list.count()):           # headers: hide groups the search leaves empty
            it = self.list.item(i)
            if not it.data(Qt.UserRole):
                k = it.data(Qt.UserRole + 1)
                it.setHidden(bool(q) and not shown.get(k) and k not in self.folded)

    def _selected(self, cur, _prev) -> None:
        if cur is not None and cur.data(Qt.UserRole):
            self.open_session(Path(cur.data(Qt.UserRole)))

    # ================================================================== editing
    def _recording_current(self) -> bool:
        return bool(self.current and self._recording_dir() == Path(self.current))

    def set_editing(self, on: bool) -> None:
        on = bool(on and self.reading is not None and not self._recording_current())
        if on == self.editing:
            return
        self.hover_card.dismiss()
        self.editing = on
        self.view.set_editing(on)
        if not on:
            self.commit_edits()
        self.edit_btn.setText("Done editing" if on else "Edit text")
        self._update_review_bar()

    def commit_edits(self) -> None:
        """Write pending edits now (before reloading, switching session, exporting...)."""
        self.view.flush()
        if self._save_timer.isActive():
            self._save_edits()

    def _save_edits(self) -> None:
        self._save_timer.stop()
        d, r = self._editing_for, self.reading
        if not d or not r or d != self.current or not self.view.lines:
            return
        try:
            library.save_edits(d, self.view.lines, r.raw_count)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not save your edits: {html.escape(str(e))}", "error")
            return
        if not r.has_edits:
            r.has_edits = True
        self.restore_btn.show()
        self._search_cache.pop(d, None)
        self._mark_row_edited(d)

    def _mark_row_edited(self, d: Path) -> None:
        s = next((x for x in self.summaries if Path(x.dir) == d), None)
        if s and s.status in (library.EXPORTED, library.REVIEWED):
            s.status = library.EDITED
            nums = self._numbers()
            for _i, it, sd in self._session_items():
                if sd == d:
                    self.list.setItemWidget(it, SessionRow(s, label=self._label(s, nums), show_group=False))
            self.count_changed.emit(sum(1 for x in self.summaries if x.status in UNEXPORTED))

    def _assign(self, t, name: str, speakers: list[str]) -> None:
        """From the card: give a turn (speaker target) or a range (right-click) to someone."""
        if self.reading is None or self._recording_current():
            return
        if t.kind == "speaker":
            a, b = self.view.turn_range(t.block)
        elif t.kind == "range":
            a, b = t.start, t.end
        else:
            return
        r = self.reading
        me = speakers == ["me"] or bool(r.self_id and speakers == [r.self_id])
        self.view.assign(a, b, {"speakers": list(speakers), "label": name, "me": me})
        if not self.editing:
            self.notice.show_message(f"Given to <b>{html.escape(name)}</b>.", "success", timeout_ms=6000,
                                     actions=[("Undo", self.view.undo, "flat")])

    def _ask_restore(self) -> None:
        self.notice.show_message(
            "Go back to the transcript as it was recorded? All your edits to this session's text and "
            "speakers are removed (a backup copy is kept in the session folder).", "error",
            actions=[("Restore original", self._restore_original, "danger"), ("Cancel", None, "flat")])

    def _restore_original(self) -> None:
        d = self.current
        if not d:
            return
        self._save_timer.stop()
        self.set_editing(False)
        self._save_timer.stop()
        try:
            library.discard_edits(d)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not restore: {html.escape(str(e))}", "error")
            return
        self._search_cache.pop(d, None)
        self.restore_btn.hide()
        self.notice.show_message("Back to the recorded transcript.", "success", timeout_ms=3000)
        self._load(d, keep_position=True)

    # ================================================================== reader
    def open_session(self, d: Path) -> None:
        if self.reading is not None:
            self.commit_edits()             # also when reopening the same session (refresh)
        if self.current and Path(self.current) != Path(d):
            self.set_editing(False)
        self.current = d
        self.reading = None             # until this session has loaded (nothing stale to save)
        self.hover_card.dismiss()
        s = next((x for x in self.summaries if Path(x.dir) == d), None) or library.summarize(d)
        self._show_header(s)
        self.reader_stack.setCurrentIndex(1)
        if s.status == library.EMPTY:
            self.reading = None
            self.view.highlight_keys = set()
            self.view.clear_lines()
            self.view.setPlaceholderText("Nothing was said in this session.")
            self.review_label.setText("")
            self.next_btn.hide()
            self.export_btn.setEnabled(False)
            return
        self.view.setPlaceholderText("Loading ...")
        self.view.clear_lines()
        self.review_label.setText("")
        self.next_btn.hide()
        self._load(d, keep_position=False)

    def _load(self, d: Path, keep_position: bool = True) -> None:
        if self.reading is not None and self.current == d:
            self.commit_edits()
        self._loading_for = d
        cfg = self.controller.cfg
        run_task(self, lambda: library.load_for_reading(cfg, d),
                 on_done=lambda r, d=d, k=keep_position: self._loaded(d, r, k),
                 on_error=lambda m: self.notice.show_message(f"Could not open the session: {html.escape(m)}",
                                                             "error"),
                 name="load-session")

    def _loaded(self, d: Path, r: library.Reading, keep_position: bool) -> None:
        if d != self.current:
            return                      # the user picked another session meanwhile
        self.reading = r
        self._editing_for = d
        self.view.highlight_keys = set(r.unknown)
        self.view.line_audio = has_audio(d)      # a speaker icon next to each line to play it
        self.view.set_lines(r.lines, keep_position=keep_position)
        self.view.reset_history()
        self.restore_btn.setVisible(r.has_edits and not self._recording_current())
        self._update_review_bar()

    def _show_header(self, s: library.SessionSummary) -> None:
        self._show_title(s)
        bits = []
        if s.start:
            bits.append(f"{s.start:%A %d %B %Y}, {s.start:%H:%M}" + (f"–{s.end:%H:%M}" if s.end else ""))
        if s.duration_s:
            bits.append(library.duration_text(s.duration_s))
        if s.people:
            bits.append(", ".join(s.people))
        self.r_meta.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
        self.r_meta.setText("  ·  ".join(bits))
        recording = self._recording_dir() == Path(s.dir)
        self.export_btn.setText("Update export" if s.exported_to else "Export")
        self.export_btn.setEnabled(not recording and s.status != library.EMPTY)
        self.export_btn.setToolTip("Still recording - press Stop first" if recording else
                                   "Write the transcript (with your corrections) to the export folder")
        self.delete_btn.setEnabled(not recording)
        self.edit_btn.setEnabled(not recording and s.status != library.EMPTY)
        if recording or s.status == library.EMPTY:
            self.set_editing(False)
        self.restore_btn.hide()
        if recording:
            self.notice.show_message("This session is still recording. Export it after you press Stop.")
        elif self.notice.is_showing() and not self.notice.buttons:
            self.notice.clear()

    def _update_review_bar(self) -> None:
        if self.editing:
            self.review_label.setText(f"<span style='color:{tokens().muted};'>{html.escape(EDIT_HINT)}</span>")
            self.next_btn.hide()
            return
        n = len(self.view.word_targets())
        words = len(self.view.highlight_keys)
        if words:
            self.review_label.setText(
                f"<span style='color:{tokens().accent_hover}; font-weight:600;'>{words} "
                f"word{'s' if words != 1 else ''} may be misheard.</span> "
                f"<span style='color:{tokens().muted};'>They're highlighted. Hover one to fix it, "
                f"or mark it as spelled right.</span>")
            self.next_btn.setVisible(n > 0)
        else:
            self.review_label.setText(f"<span style='color:{tokens().muted};'>No unusual words. "
                                      f"Hover any word to correct it.</span>")
            self.next_btn.hide()

    def next_word(self) -> None:
        targets = self.view.word_targets()
        if not targets:
            return
        self._next_idx = (self._next_idx + 1) % len(targets)
        b, a, e, _w = targets[self._next_idx]
        t = self.view.target_for(b, a, e)
        QTimer.singleShot(0, lambda: self._open_target(b, a, e))
        if t:
            self.view.keep_highlight(t)

    def _open_target(self, b, a, e) -> None:
        t = self.view.target_for(b, a, e)      # rect after scrolling
        if t:
            self.view.keep_highlight(t)
            self.hover_card.on_click(t, self._ctx(t))

    # ================================================================== hover editor
    def _ctx(self, t) -> dict:
        r = self.reading
        if not r:
            return {}
        ctx = {"campaign_slug": r.rs.campaign.slug if r.rs.campaign else None,
               "campaign_name": r.rs.campaign.name if r.rs.campaign else None}
        self.hover_card.keeps_fix = not self._recording_current()
        if t is None:
            return ctx
        lines = self.view.lines
        if t.kind in ("speaker", "range") and not self._recording_current():
            ctx["choices"] = r.speaker_choices()
            ctx["assign"] = self._assign
            if t.kind == "speaker" and t.line < len(lines):
                ctx["current"] = lines[t.line].get("speakers")
            elif t.kind == "range":
                doc = self.view.document()
                n1, n2 = doc.findBlock(t.start).blockNumber(), doc.findBlock(max(t.start, t.end - 1)).blockNumber()
                who = {tuple(lines[n].get("speakers") or []) for n in range(n1, n2 + 1) if n < len(lines)}
                ctx["current"] = list(next(iter(who))) if len(who) == 1 else None
        if t.kind == "speaker" and t.line < len(lines):
            sp = lines[t.line].get("speakers") or []
            if sp == ["me"]:
                sp = [r.self_id] if r.self_id else []
            if len(sp) == 1 and sp[0] in r.people:
                ctx["speaker"] = dict(r.people[sp[0]])
        if t.kind == "word":
            ctx["play"] = self._play
        return ctx

    def _remove_line(self, n: int) -> None:
        """"Remove" under a faint line (maybe not speech): left out of the transcript and its export."""
        r, d = self.reading, self.current
        if r is None or not d or not (0 <= n < len(self.view.lines)):
            return
        self.commit_edits()
        ln = dict(self.view.lines[n])
        try:
            if not library.remove_line(Path(d), ln, self._recording_current()):
                return
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not remove the line: {html.escape(str(e))}", "error")
            return

        def undo():
            try:
                library.unremove_line(Path(d), ln)
            except Exception:  # noqa: BLE001
                return
            self._search_cache.pop(d, None)
            if self.current == d:
                self._load(d, keep_position=True)
        self._search_cache.pop(d, None)
        self._mark_row_edited(d)
        self._load(d, keep_position=True)
        self.notice.show_message("Line removed.", "success", timeout_ms=6000, actions=[("Undo", undo, "flat")])

    def _play_line(self, n: int) -> None:
        """The speaker icon next to a line: play what was said on that line."""
        r = self.reading
        if not r or not (0 <= n < len(self.view.lines)):
            return
        ln = self.view.lines[n]
        clip = line_clip(r.store, ln)
        if clip is None:
            self.notice.show_message("There's no audio for this line.", timeout_ms=4000)
            return
        play_clip(clip, self.view, n, self.notice)

    def _play(self, t) -> None:
        r = self.reading
        if not r or t.line >= len(self.view.lines):
            return
        from ..review import Occurrence, audio_clip
        ln = self.view.lines[t.line]
        t0 = r.store.meta["t0"]
        keys = [word_key(x.strip(" .,!?;:\"")) for x in t.text.split()] or [word_key(t.text)]
        ws = ln.get("words") or []
        wk = [word_key(str(w[2]).strip(" .,!?;:\"")) for w in ws]
        i = next((i for i in range(len(ws)) if wk[i:i + len(keys)] == keys), None)   # a phrase: all its words
        if i is None:
            i = next((i for i in range(len(ws)) if wk[i] == keys[0]), None)
        w = ws[i] if i is not None else None
        if w:
            start, end = w[0], ws[min(i + len(keys), len(ws)) - 1][1]
        else:
            start = float(ln.get("start", ln.get("t") or 0.0))
            end = float(ln.get("end", start))
        clip = audio_clip(r.store, Occurrence(t.line, start + t0, end + t0, 1.0, ln.get("stream") or "discord"))
        if clip is None:
            self.notice.show_message("There's no audio for this session: “Audio Replay” was off, or the "
                                     "audio was deleted after export (“Save Audio” was off).", timeout_ms=7000)
            return
        try:
            import sounddevice as sd
            sd.stop()
            sd.play(*clip)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not play audio: {html.escape(str(e))}", "error")

    def _vocab_edited(self, heard: str, new_text, _path: str) -> None:
        from ..vocabulary import is_everyday as vocab_edit_everyday
        r = self.reading
        if r is not None:
            self.commit_edits()             # a pending first edit makes this an edited session
        t = self.hover_card.fixed_target if new_text else None
        self.hover_card.fixed_target = None
        if r is not None and new_text and self.current:
            from ..vocab_edit import fixed_lines
            src = self.view.lines
            gated, forced = fixed_lines(src, heard, new_text, t)
            # Edited lines are kept as written (corrections aren't re-applied to them), so a fix
            # made now is applied to them here, once, and saved. In a recorded transcript the
            # correction applies on reload - except where it's an everyday word heard clearly
            # ("those"): the one you fixed is then kept as an edit, so your fix always shows.
            recording = self._recording_current()
            if recording:                   # never written behind the recording engine's back
                if t is not None and forced != gated and 0 <= t.line < len(src):
                    try:                        # the clicked one (heard clearly) is kept as a spot fix
                        library.fix_here(Path(self.current), src[t.line], heard, new_text, t.start, t.end, True)
                    except Exception:  # noqa: BLE001
                        pass
                    gated = forced
                forced = gated
            save = r.has_edits and forced != [str(ln.get("text", "")) for ln in src]
            save = not recording and (save or (not r.has_edits and forced != gated))
            if save:
                lines = [dict(ln, text=f) for ln, f in zip(src, forced)]
                try:
                    library.save_edits(self.current, lines, r.raw_count)
                except Exception as e:  # noqa: BLE001
                    self.notice.show_message(f"Could not save the fix: {html.escape(str(e))}", "error")
            if forced != gated:
                kept = "" if r.has_edits else " (kept as an edit to this session)"
                self.notice.show_message(
                    f"Fixed here{kept}. Elsewhere “{html.escape(heard)}” is changed only where the "
                    f"transcriber was unsure of it.", "success", timeout_ms=6000)
        self.vocab_changed.emit()
        if self.current:
            self._load(self.current, keep_position=True)

    def _fixed_here(self, t, heard: str, new: str) -> None:
        """Fix: only the spot you clicked changes; the vocabulary doesn't."""
        r = self.reading
        if r is None or not self.current or not (0 <= t.line < len(self.view.lines)):
            return
        self.commit_edits()
        try:
            done = library.fix_here(Path(self.current), self.view.lines[t.line], heard, new, t.start, t.end,
                                    self._recording_current())
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not save the fix: {html.escape(str(e))}", "error")
            return
        if done is None:
            self.notice.show_message(f"Couldn't find “{html.escape(heard)}” on that line.", timeout_ms=5000)
            return
        self._search_cache.pop(self.current, None)
        self._mark_row_edited(self.current)
        self._load(self.current, keep_position=True)

    def _character_edited(self, uid, username: str, character: str) -> None:
        r = self.reading
        slug = r.rs.campaign.slug if r and r.rs.campaign else None
        self.character_set.emit(slug, uid, username, character)
        if self.current:
            self._load(self.current, keep_position=True)

    # ================================================================== numbering
    def _show_title(self, s: library.SessionSummary) -> None:
        nums = self._numbers()
        own = self._label(s, nums) or ""
        self.r_title.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
        self.r_title.setText(s.title + (f" · {own}" if own else ""))
        numbered = bool(s.campaign_slug) and s.status != library.EMPTY
        self.num_row.setVisible(numbered)
        if not numbered:
            return
        n = nums.get(Path(s.dir))
        for w in (self.num_spin, self.num_extra):
            w.blockSignals(True)
        self.num_extra.setChecked(not s.numbered)
        self.num_spin.setEnabled(s.numbered)
        self.num_spin.setValue(n if n is not None else 0)
        self.num_spin.setSpecialValueText("")
        if not s.numbered:
            self.num_spin.setSpecialValueText("Not numbered")
            self.num_spin.setValue(0)
        for w in (self.num_spin, self.num_extra):
            w.blockSignals(False)
        self._num_timer.stop()
        self.num_auto.setVisible(s.numbered and s.number is not None)

    def _current_summary(self) -> library.SessionSummary | None:
        return next((x for x in self.summaries if self.current and Path(x.dir) == Path(self.current)), None)

    def _number_typed(self) -> None:
        self._num_timer.stop()
        s = self._current_summary()
        if s is None or not s.numbered or not self.num_spin.isEnabled():
            return
        v = self.num_spin.value()
        if v != self._numbers().get(Path(s.dir)):
            self._set_numbering(v, True)

    def _extra_toggled(self, on: bool) -> None:
        self._set_numbering(None, not on)

    def _set_numbering(self, number: int | None, numbered: bool) -> None:
        s = self._current_summary()
        if s is None:
            return
        try:
            if self._recording_dir() == Path(s.dir):      # session.json belongs to the engine
                self.controller.set_session_numbering(number, numbered)
            else:
                library.set_numbering(Path(s.dir), number, numbered)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not change the numbering: {html.escape(str(e))}", "error")
            return
        self._relist()
        self.sessions_changed.emit()

    def _relist(self) -> None:
        """Re-read the sessions and redraw the list and the open session's title (not its text)."""
        try:
            self.summaries = library.list_summaries()
        except Exception:  # noqa: BLE001
            return
        self._fill_groups()
        self._fill_list(select=False)
        s = self._current_summary()
        if s is not None:
            self._show_title(s)

    # ================================================================== moving sessions
    def clip(self, mode: str) -> None:
        """Cut or copy the selected sessions (paste them into a group with Paste)."""
        dirs = self.list.chosen()
        if not dirs:
            return
        self._clip = (mode, dirs)
        self._fill_list(select=False)
        n = len(dirs)
        what = f"{n} session{'s' if n != 1 else ''}"
        verb = "Cut" if mode == "cut" else "Copied"
        self.notice.show_message(f"{verb} {what}. Select a session in another group (or its heading) and "
                                 f"press Ctrl+V, or right-click › Paste.", timeout_ms=6000)

    def _paste_target(self) -> str | None:
        it = self.list.currentItem()
        if it is not None:
            return it.data(Qt.UserRole + 1) or ""
        pick = self.group_pick.currentData() or ALL
        return None if pick == ALL else pick

    def paste(self, key: str | None = None) -> None:
        if not self._clip:
            return
        key = self._paste_target() if key is None else key
        if key is None:
            self.notice.show_message("Select a group (or one of its sessions) to paste into.", timeout_ms=4000)
            return
        mode, dirs = self._clip
        if mode == "cut":
            self._clip = None
        self.transfer(dirs, key, copy=(mode == "copy"))

    def _group_name(self, key: str) -> str:
        return next((n for k, n in self._all_groups() if k == key), key or "No group")

    def transfer(self, dirs: list[Path], key: str, copy: bool = False) -> None:
        """Move (or copy) sessions into group `key` ("" = no group)."""
        rec = self._recording_dir()
        skipped = [d for d in dirs if rec and Path(d) == rec]
        dirs = [Path(d) for d in dirs if d not in skipped and Path(d).exists()]
        if self.current and Path(self.current) in dirs:
            self.commit_edits()
        name = self._group_name(key)
        if not dirs:
            if skipped:
                self.notice.show_message("The session being recorded can't be moved here: change its group "
                                         "in the picker on the Live page.", timeout_ms=7000)
            return
        before = {d: library.group_state(d) for d in dirs}

        def work():
            done = []
            for d in dirs:
                if copy:
                    done.append(library.copy_session(d, key or None))
                elif library.move_session(d, key or None):
                    done.append(d)
            return done

        self.notice.show_progress(("Copying" if copy else "Moving") + " ...")
        run_task(self, work, on_done=lambda done: self._transferred(done, before, name, copy, skipped),
                 on_error=lambda m: (self.notice.show_message(f"Could not {'copy' if copy else 'move'}: "
                                                              f"{html.escape(m)}", "error"), self.refresh()),
                 name="move-sessions")

    def _transferred(self, done: list[Path], before: dict, name: str, copy: bool, skipped: list) -> None:
        self._clip = None if self._clip and self._clip[0] == "cut" else self._clip
        self.refresh(select=done[0] if done else None)
        self.sessions_changed.emit()
        n = len(done)
        what = f"{n} session{'s' if n != 1 else ''}"
        note = " (not the one being recorded)" if skipped else ""
        if not done:
            self.notice.show_message(f"Already in <b>{html.escape(name)}</b>{note}.", timeout_ms=4000)
            return
        if copy:
            self.notice.show_message(f"Copied {what} to <b>{html.escape(name)}</b>{note}.", "success",
                                     timeout_ms=8000, actions=[("Undo", lambda: self._undo_copy(done), "flat")])
        else:
            self.notice.show_message(f"Moved {what} to <b>{html.escape(name)}</b>{note}.", "success",
                                     timeout_ms=8000, actions=[("Undo", lambda: self._undo_move(done, before), "flat")])

    def _undo_move(self, done: list[Path], before: dict) -> None:
        try:
            for d in done:
                library.restore_group(d, before[d])
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not undo: {html.escape(str(e))}", "error")
        self.refresh(select=done[0])
        self.sessions_changed.emit()

    def _undo_copy(self, done: list[Path]) -> None:
        if self.current and Path(self.current) in done:
            self._save_timer.stop()
            self.set_editing(False)
            self.current, self.reading = None, None
        try:
            for d in done:
                library.delete(d)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not undo: {html.escape(str(e))}", "error")
        self.refresh()
        self.sessions_changed.emit()

    def _list_menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        key = self.list.group_at(pos)
        if it is not None and it.data(Qt.UserRole) and not it.isSelected():
            self.list.setCurrentItem(it)           # right-click a session: act on that one
        dirs = self.list.chosen() if it is not None and it.data(Qt.UserRole) else []
        menu = QMenu(self)
        if dirs:
            menu.addAction("Cut", lambda: self.clip("cut"), QKeySequence.Cut)
            menu.addAction("Copy", lambda: self.clip("copy"), QKeySequence.Copy)
        if self._clip and key is not None:
            n = len(self._clip[1])
            menu.addAction(f"Paste {n} session{'s' if n != 1 else ''} into {self._group_name(key)}",
                           lambda: self.paste(key), QKeySequence.Paste)
        if dirs:
            here = {(x.campaign_slug or "") for x in self.summaries if Path(x.dir) in dirs}
            move = menu.addMenu("Move to")
            copy = menu.addMenu("Copy to")
            for k, name in self._all_groups():
                a = move.addAction(name, lambda k=k: self.transfer(dirs, k))
                a.setEnabled(here != {k})
                copy.addAction(name, lambda k=k: self.transfer(dirs, k, copy=True))
        if menu.isEmpty():
            return
        menu.exec(self.list.viewport().mapToGlobal(pos))

    # ================================================================== actions
    def export_current(self) -> None:
        d = self.current
        if not d:
            return
        self.commit_edits()
        self.export_btn.setEnabled(False)
        self.notice.show_progress("Exporting ...")
        cfg = self.controller.cfg
        run_task(self, lambda: library.export(cfg, d), on_done=lambda r, d=d: self._exported(d, r),
                 on_error=self._export_failed, name="export")

    def _exported(self, d: Path, result) -> None:
        _md, exported = result
        self.refresh(select=d)
        if exported:
            self._last_export = Path(exported)
            self.notice.show_message(
                f"Exported to <b>{html.escape(Path(exported).name)}</b> in {html.escape(str(Path(exported).parent))}",
                "success", actions=[("Open file", self._open_export, "flat"), ("Done", None, "flat")])
        else:
            self.notice.show_message("Saved. Not exported: no export folder is set for this group "
                                     "(Group page) or in Settings.", "info")

    def _export_failed(self, msg: str) -> None:
        self.export_btn.setEnabled(True)
        self.notice.show_message(f"Export failed: {html.escape(msg)}. Nothing was marked as done; "
                                 f"try again.", "error")

    def _open_export(self) -> None:
        p = getattr(self, "_last_export", None)
        if p and p.exists():
            os.startfile(str(p))  # noqa: S606

    def _open_folder(self) -> None:
        if self.current and self.current.exists():
            os.startfile(str(self.current))  # noqa: S606

    def _ask_delete(self) -> None:
        if not self.current:
            return
        self.notice.show_message(
            "Delete this session's recording and transcript from Session Listener? "
            "A transcript already exported is kept.", "error",
            actions=[("Delete session", self._delete, "danger"), ("Cancel", None, "flat")])

    def _delete(self) -> None:
        self._save_timer.stop()
        self.set_editing(False)
        self._save_timer.stop()
        d = self.current
        try:
            library.delete(d)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not delete: {html.escape(str(e))}", "error")
            return
        self.current = None
        self.reading = None
        self._search_cache.pop(d, None)
        self.refresh()
        first = next(iter(self._session_items()), None)
        if first:
            self.list.setCurrentRow(first[0])
        self.notice.show_message("Session deleted.", "success", timeout_ms=3000)
