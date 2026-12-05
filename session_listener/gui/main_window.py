"""Main window: a navigation rail and pages. Nothing opens a new window.

  Live        record / stop, the live transcript (hover a word to fix it), who's in the call
  Sessions    earlier transcripts: read, fix words, set characters, export to the wiki
  Vocabulary  hint words, corrections, ignored words
  Campaign    name, wiki folder, characters
  Settings    config.toml + start with Windows

Messages, confirmations and progress appear inline (gui/notice.py). The tray balloon is only
used while the window is hidden.

Talks to the engine ONLY through the controller (see controller.py). Controller signals
are emitted from worker threads and delivered queued, so every slot here runs on the GUI
thread. Nothing here blocks.
"""
from __future__ import annotations

import html
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QSizePolicy, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QPlainTextEdit, QScrollArea, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from ..campaign import list_campaigns, load_campaign
from ..session_store import LOGS_DIR, SessionStore, find_resumable, pending_sessions
from .hover_card import HoverCard
from .icons import app_icon, state_icon
from .library_page import LibraryPage
from .notice import Notice
from .combo import Combo
from .theme import tokens
from .transcript_view import MAX_LINES, TranscriptView  # noqa: F401  (MAX_LINES re-exported)
from .tray import STATE_TEXT, TrayIcon
from .widgets import HeightAnimator, PulseDot, RecordButton

BUSY = ("starting", "recording", "finishing")
NEW_CAMPAIGN = "__new__"
PAGES = ("Live", "Sessions", "Vocabulary", "Group", "Settings")
LIVE, SESSIONS, VOCABULARY, CAMPAIGN, SETTINGS = range(5)

HEADLINE = {"loading": "Loading the speech model", "idle": "Ready to record", "starting": "Starting",
            "recording": "Recording", "finishing": "Finishing", "error": "Something went wrong"}


def _muted(text: str = "") -> QLabel:
    lab = QLabel(text)
    lab.setProperty("muted", True)
    return lab


class _FitLabel(QLabel):
    """A one-line label that shortens with "…" instead of widening its column (full text on hover)."""

    def __init__(self, muted: bool = False):
        super().__init__()
        if muted:
            self.setProperty("muted", True)
        self._full = ""
        self.setMinimumWidth(20)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_full_text(self, text: str) -> None:
        self._full = text
        self._fit()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def _fit(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(0, self.width()))
        self.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
        self.setText(shown)
        self.setToolTip(self._full if shown != self._full else "")


class PlayerRow(QWidget):
    """name  @username            [ character ]"""

    def __init__(self, key: str, on_commit, parent=None):
        super().__init__(parent)
        self.key = key
        self.info: dict = {}
        self._on_commit = on_commit
        g = QGridLayout(self)
        g.setContentsMargins(0, 4, 0, 4)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(0)
        self.dot = PulseDot(6)
        self.name = _FitLabel()
        self.user = _FitLabel(muted=True)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Custom name")
        self.edit.setFixedWidth(118)
        self.edit.editingFinished.connect(self._commit)
        g.addWidget(self.dot, 0, 0, 2, 1)
        g.addWidget(self.name, 0, 1)
        g.addWidget(self.user, 1, 1)
        g.addWidget(self.edit, 0, 2, 2, 1)
        g.setColumnStretch(1, 1)

    def set_info(self, info: dict) -> None:
        self.info = dict(info)
        t = tokens()
        self.name.set_full_text((info.get("name") or info.get("username") or "?")
                                + (" (you)" if info.get("self") else ""))
        self.user.set_full_text(f"@{info['username']}" if info.get("username") else "")
        self.user.setVisible(bool(info.get("username")))
        self.dot.set_state(t.success if info.get("live") else t.line, False)
        self.dot.setToolTip("In the voice channel" if info.get("live") else "Not in the call")
        if not self.edit.hasFocus():
            self.edit.setText(info.get("character") or "")

    def _commit(self) -> None:
        new = self.edit.text().strip()
        if new != (self.info.get("character") or ""):
            self.info["character"] = new
            self._on_commit(self.info, new)


class NavRow(QWidget):
    def __init__(self, text: str):
        super().__init__()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        self.label = QLabel(text)
        self.count = QLabel()
        lay.addWidget(self.label, 1)
        lay.addWidget(self.count)
        self.set_selected(False)
        self.set_count(0)

    def set_selected(self, on: bool) -> None:
        t = tokens()
        self.label.setStyleSheet(f"color: {t.accent_hover if on else t.text}; font-weight: {600 if on else 400};")

    def set_count(self, n: int) -> None:
        t = tokens()
        self.count.setText(str(n) if n else "")
        self.count.setStyleSheet(f"color: {t.accent}; font-weight: 600; font-size: 9pt;")
        self.count.setToolTip(f"{n} not exported yet" if n else "")


class MainWindow(QMainWindow):
    def __init__(self, controller, settings: QSettings | None = None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.settings = settings or QSettings("SessionListener", "SessionListener")
        self.state = getattr(controller, "state", "loading")
        self.last_status: dict = {}
        self._quitting = False
        self._tray_hint_shown = bool(self.settings.value("tray_hint_shown", False, type=bool))
        self._final_quit: Callable[[], None] = QApplication.quit   # replaced in tests
        self._shutdown_thread: threading.Thread | None = None
        self._people: dict[str, dict] = {}      # uid -> member info seen this run
        self._player_rows: dict[str, PlayerRow] = {}
        self._rec_started: float | None = None
        self._elapsed_before = 0.0             # continued session: time recorded before the pause
        self._resume_loaded: str | None = None  # continued session whose earlier lines are shown
        self._pending_pause: str | None = None  # pause note for the next live line
        self._pages: dict[int, QWidget] = {}

        self.setWindowTitle("Session Listener")
        self.setWindowIcon(app_icon())
        self.resize(1180, 760)
        self.setMinimumSize(900, 560)
        self._build_ui()
        self.tray = TrayIcon(self)
        self.tray.show()

        c = controller
        c.state_changed.connect(self._on_state)
        c.line.connect(self._on_line)
        c.log.connect(self._on_log)
        c.error.connect(self._on_error)
        c.session_finished.connect(self._on_session_finished)
        c.status.connect(self._on_status)
        if hasattr(c, "characters_changed"):
            c.characters_changed.connect(self._on_characters_changed)

        self._clock = QTimer(self, timeout=self._tick)
        self._clock.start(1000)
        self.reload_campaigns()
        self.library.refresh()
        self._on_state(self.state)
        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        for i, key in enumerate(("Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5")):
            QShortcut(QKeySequence(key), self, activated=lambda i=i: self.go(i))

    # ================================================================== shell
    def _build_ui(self) -> None:
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- navigation rail (tinted ground)
        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(220)
        rl = QVBoxLayout(rail)
        rl.setContentsMargins(14, 22, 14, 16)
        rl.setSpacing(0)
        brand = QLabel("Session Listener")
        brand.setStyleSheet("font-size: 11pt; font-weight: 600;")
        rl.addWidget(brand)
        rl.addSpacing(22)
        rl.addWidget(_muted("Group"))
        rl.addSpacing(6)
        self.campaign_combo = Combo()
        self.campaign_combo.currentIndexChanged.connect(self._campaign_chosen)
        rl.addWidget(self.campaign_combo)
        rl.addSpacing(20)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._nav_rows: list[NavRow] = []
        for name in PAGES:
            it = QListWidgetItem()
            it.setSizeHint(QSize(180, 36))
            self.nav.addItem(it)
            row = NavRow(name)
            self.nav.setItemWidget(it, row)
            self._nav_rows.append(row)
        self.nav.setFixedHeight(36 * len(PAGES) + 12)
        self.nav.currentRowChanged.connect(self._nav_changed)
        rl.addWidget(self.nav)
        rl.addStretch(1)
        st = QHBoxLayout()
        st.setSpacing(6)
        self.rail_dot = PulseDot(7)
        st.addWidget(self.rail_dot)
        self.rail_state = _muted()
        st.addWidget(self.rail_state, 1)
        rl.addLayout(st)
        root.addWidget(rail)

        # --- content: window-level notice + pages
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        nbox = QHBoxLayout()
        nbox.setContentsMargins(40, 14, 40, 0)
        self.notice = Notice()
        nbox.addWidget(self.notice)
        cl.addLayout(nbox)
        self.stack = QStackedWidget()
        cl.addWidget(self.stack, 1)
        root.addWidget(content, 1)

        self.stack.addWidget(self._build_live())
        self.library = LibraryPage(self.controller)
        self.library.count_changed.connect(lambda n: self._nav_rows[SESSIONS].set_count(n))
        self.library.vocab_changed.connect(self._reload_live_vocab)
        self.library.sessions_changed.connect(lambda: self._refresh_name(force=True))
        self.library.character_set.connect(
            lambda slug, uid, user, ch: self._set_character_for(slug, {"uid": uid, "username": user}, ch))
        self.stack.addWidget(self.library)
        for _ in (VOCABULARY, CAMPAIGN, SETTINGS):      # built on first visit
            self.stack.addWidget(QWidget())
        self.setCentralWidget(central)
        self.nav.setCurrentRow(LIVE)
        self._vocab_stamp = None
        self._vocab_timer = QTimer(self, interval=3000, timeout=self._check_vocab_files)
        self._vocab_timer.start()

    def _build_live(self) -> QWidget:
        page = QWidget()
        page.setObjectName("page")
        root = QVBoxLayout(page)
        root.setContentsMargins(40, 28, 40, 14)
        root.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(16)
        tcol = QVBoxLayout()
        tcol.setSpacing(4)
        # the session's name (editable; "Session #n" by default), then the state, smaller
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("titleEdit")
        self.name_edit.setToolTip("Click to rename this session")
        self.name_edit.setMaxLength(80)
        self.name_edit.editingFinished.connect(self._name_edited)
        self._name_custom: str | None = None     # the name you typed (None = the default)
        self._name_pending_set = False           # typed before Start: given to the session once it starts
        self._name_key = None
        self._name_default = ""
        self._live_dir = None                     # folder of the session being recorded
        self._preloaded = 0                       # lines of a continued session shown before it started
        self._resume_exact = False
        tcol.addWidget(self.name_edit)
        self.state_label = QLabel()
        self.state_label.setObjectName("stateTitle")
        tcol.addWidget(self.state_label)
        meta = QHBoxLayout()
        meta.setSpacing(0)
        self.discord_label = _muted()
        self.model_label = _muted()
        self.session_label = _muted()
        self._sep1, self._sep2 = _muted("  ·  "), _muted("  ·  ")
        for w in (self.discord_label, self._sep1, self.model_label, self._sep2, self.session_label):
            meta.addWidget(w)
        meta.addStretch(1)
        tcol.addLayout(meta)
        head.addLayout(tcol, 1)
        self.start_btn = RecordButton()
        self.start_btn.setText("Start")
        self.start_btn.clicked.connect(self._start_stop_clicked)
        head.addWidget(self.start_btn, 0, Qt.AlignVCenter)
        root.addLayout(head)
        root.addSpacing(14)
        self.live_notice = Notice()
        root.addWidget(self.live_notice)
        root.addSpacing(14)

        body = QHBoxLayout()
        body.setSpacing(40)
        self.transcript = TranscriptView(placeholder=(
            "Press Start when the session begins. What people say appears here, under their names.\n\n"
            "Hover a word to fix its spelling, or a name to give that person a custom name."))
        self.transcript.setMaximumWidth(860)
        body.addWidget(self.transcript, 1)

        side = QVBoxLayout()
        side.setSpacing(6)
        self.players_title = QLabel("People")
        self.players_title.setObjectName("sectionTitle")
        side.addWidget(self.players_title)
        self.players_hint = _muted()
        self.players_hint.setWordWrap(True)
        side.addWidget(self.players_hint)
        side.addSpacing(6)
        self.players_box = QWidget()
        self.players_layout = QVBoxLayout(self.players_box)
        self.players_layout.setContentsMargins(0, 0, 0, 0)
        self.players_layout.setSpacing(2)
        self.players_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.players_box)
        side.addWidget(scroll, 1)
        side.addSpacing(14)
        side.addWidget(self._build_quick_settings())
        sw = QWidget()
        sw.setFixedWidth(270)
        sw.setLayout(side)
        body.addWidget(sw)
        root.addLayout(body, 1)

        root.addSpacing(8)
        self.log_toggle = QToolButton()
        self.log_toggle.setText("Show activity log")
        self.log_toggle.setCheckable(True)
        self.log_toggle.setCursor(Qt.PointingHandCursor)
        self.log_toggle.toggled.connect(self._toggle_log)
        root.addWidget(self.log_toggle, 0, Qt.AlignLeft)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        self._log_anim = HeightAnimator(self.log_view, 160)
        self._log_anim.set_open(False, animate=False)
        root.addWidget(self.log_view)

        self.hover_card = HoverCard(page)
        self.transcript.hovered.connect(lambda t: self.hover_card.on_hover(t, self._hover_ctx(t)))
        self.transcript.clicked.connect(lambda t: self.hover_card.on_click(t, self._hover_ctx(t)))
        self.transcript.play_requested.connect(self._play_live_line)
        self.transcript.remove_requested.connect(self._remove_live_line)
        self.hover_card.closed.connect(self.transcript.clear_hover)
        self.hover_card.vocab_changed.connect(self._on_vocab_edited)
        self.hover_card.fixed_here.connect(self._on_fixed_here)
        self.hover_card.character_set.connect(
            lambda uid, user, ch: self.set_character({"uid": uid, "username": user}, ch))
        return page

    def _toggle_log(self, on: bool) -> None:
        self._log_anim.set_open(on)
        self.log_toggle.setText("Hide activity log" if on else "Show activity log")

    # ================================================================== navigation
    def go(self, index: int) -> None:
        self.nav.setCurrentRow(index)

    def _nav_changed(self, index: int) -> None:
        for i, row in enumerate(self._nav_rows):
            row.set_selected(i == index)
        if index < 0:
            return
        page = self._page(index)
        if index == SESSIONS:
            self.library.refresh()
        elif index == VOCABULARY and hasattr(page, "load"):
            page.load(self._players_campaign()[0])
        elif index == CAMPAIGN and hasattr(page, "load") and not getattr(self, "_campaign_new", False):
            page.load(self.selected_campaign())
        self._campaign_new = False
        self.stack.setCurrentIndex(index)

    def _page(self, index: int) -> QWidget:
        if index in (LIVE, SESSIONS):
            return self.stack.widget(index)
        if index in self._pages:
            return self._pages[index]
        try:
            if index == VOCABULARY:
                from .vocabulary_page import VocabularyPage
                page = VocabularyPage(parent=self)
                page.changed.connect(lambda _p: self._reload_live_vocab())
                page.campaign_changed.connect(self._campaign_saved)
            elif index == CAMPAIGN:
                from .campaign_page import CampaignPage
                page = CampaignPage(parent=self)
                page.saved.connect(self._campaign_saved)
            else:
                from .settings_page import SettingsPage
                import copy
                page = SettingsPage(copy.deepcopy(self.controller.cfg), parent=self)
                page.saved.connect(self._settings_saved)
                page.gpu_ready.connect(self._gpu_ready)
        except Exception as e:  # noqa: BLE001
            page = QWidget()
            page.setObjectName("page")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(40, 28, 40, 28)
            lay.addWidget(_muted(f"This page couldn't be loaded: {html.escape(str(e))}"), 0, Qt.AlignTop)
            self._on_log(f"Page {PAGES[index]} failed to load: {e}")
        old = self.stack.widget(index)
        self.stack.removeWidget(old)
        old.deleteLater()
        self.stack.insertWidget(index, page)
        self._pages[index] = page
        return page

    # ================================================================== campaigns
    def reload_campaigns(self, select: str | None = "__keep__") -> None:
        if select == "__keep__":
            select = self.selected_campaign() if self.campaign_combo.count() else \
                (self.settings.value("campaign", "") or None)
        self.campaign_combo.blockSignals(True)
        self.campaign_combo.clear()
        self.campaign_combo.addItem("No group", None)
        try:
            slugs = list_campaigns()
        except Exception as e:  # noqa: BLE001
            self._on_log(f"Could not list groups: {e}")
            slugs = []
        for slug in slugs:
            try:
                name = load_campaign(slug).name
            except Exception:  # noqa: BLE001
                name = slug
            self.campaign_combo.addItem(name, slug)
        self.campaign_combo.insertSeparator(self.campaign_combo.count())
        self.campaign_combo.addItem("New group ...", NEW_CAMPAIGN)
        idx = self.campaign_combo.findData(select) if select else 0
        self.campaign_combo.setCurrentIndex(max(idx, 0))
        self._last_campaign_index = self.campaign_combo.currentIndex()
        self.campaign_combo.blockSignals(False)
        self._campaign_chosen()

    def selected_campaign(self) -> str | None:
        d = self.campaign_combo.currentData()
        return None if d in (None, NEW_CAMPAIGN) else d

    def _campaign_chosen(self, *_):
        if self.campaign_combo.currentData() == NEW_CAMPAIGN:
            self.campaign_combo.blockSignals(True)
            self.campaign_combo.setCurrentIndex(getattr(self, "_last_campaign_index", 0))
            self.campaign_combo.blockSignals(False)
            self.open_campaign_page(None)
            return
        if self.state == "recording" and not self._move_session():
            return
        self._last_campaign_index = self.campaign_combo.currentIndex()
        self.settings.setValue("campaign", self.selected_campaign() or "")
        if self.state not in BUSY and hasattr(self, "tray"):
            self.tray.update_state(self.state, self.campaign_combo.currentText() if self.selected_campaign() else "")
        if self.state not in BUSY:
            self.refresh_players()
            self._update_meta()
        self._load_quick_settings()
        cur = self.stack.currentIndex() if hasattr(self, "stack") else -1
        if cur in (VOCABULARY, CAMPAIGN) and cur in self._pages and hasattr(self._pages[cur], "load"):
            self._pages[cur].load(self.selected_campaign())

    def _move_session(self) -> bool:
        """Group changed while recording: the whole session moves to it. False = it couldn't
        (the picker goes back)."""
        slug = self.selected_campaign()
        if slug == getattr(self.controller, "active_campaign_slug", None):
            return True
        mover = getattr(self.controller, "set_campaign", None)
        try:
            if mover is None:
                raise RuntimeError("not supported")
            mover(slug)
        except Exception as e:  # noqa: BLE001
            self.campaign_combo.blockSignals(True)
            self.campaign_combo.setCurrentIndex(getattr(self, "_last_campaign_index", 0))
            self.campaign_combo.blockSignals(False)
            self.notice.show_message(f"Could not move the session: {html.escape(str(e))}", "error")
            return False
        name = self.campaign_combo.currentText() if slug else "No group"
        self.last_status["campaign"] = name if slug else None
        if hasattr(self, "tray"):
            self.tray.update_state(self.state, name if slug else "")
        self._on_characters_changed()        # relabel the live lines with this group's names
        self._refresh_name(force=True)       # its number in the new group
        self.notice.show_message(f"This session now belongs to <b>{html.escape(name)}</b>.", timeout_ms=4000)
        return True

    def open_campaign_page(self, slug: str | None) -> None:
        page = self._page(CAMPAIGN)
        if hasattr(page, "load"):
            page.load(slug)
        self._campaign_new = slug is None
        self.show_window()
        self.go(CAMPAIGN)

    open_campaign_dialog = open_campaign_page     # old name (tray, tests)

    def _campaign_saved(self, slug: str) -> None:
        self.reload_campaigns(slug)
        self.refresh_players()
        refresh = getattr(self.controller, "refresh_campaign", None)
        if refresh:
            try:
                refresh(slug)
            except Exception as e:  # noqa: BLE001
                self._on_log(f"Could not apply the group's settings to this session: {e}")

    def _check_vocab_files(self) -> None:
        """A vocabulary file was changed outside the app (an editor, another tool keeping the
        list) while recording: use it from the next line on."""
        files = getattr(self.controller, "vocab_files", lambda: [])()
        stamp = []
        for f in files:
            try:
                stamp.append((str(f), Path(f).stat().st_mtime))
            except OSError:
                stamp.append((str(f), None))
        if files and self._vocab_stamp is not None and stamp != self._vocab_stamp                 and [x[0] for x in stamp] == [x[0] for x in self._vocab_stamp]:
            self._reload_live_vocab()
            self._on_log("Vocabulary file changed: using the new version.")
        self._vocab_stamp = stamp if files else None

    def _gpu_ready(self) -> None:
        """GPU support was downloaded: load the speech model again so it runs on the GPU."""
        self.controller._model_setting = None
        if self.state in ("idle", "error"):
            self.controller.load_model_async()
            self.notice.show_message("GPU support is ready. Loading the speech model on your graphics card ...",
                                     "success", timeout_ms=6000)
        else:
            self.notice.show_message("GPU support is ready. It's used from the next session.", "success",
                                     timeout_ms=6000)

    def _settings_saved(self, cfg: dict) -> None:
        self.controller.apply_config(cfg)
        self._on_log("Settings saved.")
        self._load_quick_settings()

    # ================================================================== audio + export (live page)
    def _build_quick_settings(self) -> QWidget:
        from .page_kit import button
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        title = QLabel("Audio and export")
        title.setObjectName("sectionTitle")
        lay.addWidget(title)
        self.q_record = QCheckBox("Audio Replay")
        self.q_record.setToolTip("Saves the call's audio with the transcript, so the speaker icon next to a "
                                 "line plays what was said. Off = only the text is saved. "
                                 "Applies from the next session.")
        self.q_record.toggled.connect(lambda on: self._quick_save("audio", "record_audio", on))
        lay.addWidget(self.q_record)
        self.q_keep = QCheckBox("Save Audio")
        self.q_keep.setToolTip("Keeps the audio after the session is exported. Off = it's deleted then.")
        self.q_keep.toggled.connect(lambda on: self._quick_save("audio", "save_audio", on))
        lay.addWidget(self.q_keep)
        lay.addSpacing(4)
        self.q_export_label = _muted("Export folder")
        lay.addWidget(self.q_export_label)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.q_export = QLineEdit()
        self.q_export.setPlaceholderText("Don't export")
        self.q_export.editingFinished.connect(self._quick_export_edited)
        row.addWidget(self.q_export, 1)
        self.q_browse = button("Browse…", "", self._quick_browse)
        row.addWidget(self.q_browse)
        lay.addLayout(row)
        self._load_quick_settings()
        return box

    def _quick_cfg(self) -> dict:
        return getattr(self.controller, "cfg", {}) or {}

    def _quick_group(self):
        """The group whose own export folder is shown (if it has one), else None."""
        slug = self._players_campaign()[0]
        if not slug:
            return None
        try:
            c = load_campaign(slug)
        except Exception:  # noqa: BLE001
            return None
        return c if (c.wiki_raw_dir or "").strip() else None

    def _load_quick_settings(self) -> None:
        if not hasattr(self, "q_record"):
            return
        cfg = self._quick_cfg()
        audio = cfg.get("audio") or {}
        for cb, on in ((self.q_record, bool(audio.get("record_audio", True))),
                       (self.q_keep, bool(audio.get("save_audio", False)))):
            cb.blockSignals(True)
            cb.setChecked(on)
            cb.blockSignals(False)
        self.q_keep.setEnabled(self.q_record.isChecked())
        self.q_record.setEnabled(self.state not in BUSY)    # applies when a session starts
        g = self._quick_group()
        if self.q_export.hasFocus():
            pass                                        # don't overwrite what's being typed
        elif g is not None:
            self.q_export.setText(g.wiki_raw_dir)
        else:
            self.q_export.setText(str((cfg.get("export") or {}).get("wiki_raw_dir", "") or ""))
        self.q_export_label.setText(f"Export folder for {html.escape(g.name)}" if g is not None
                                    else "Export folder")

    def _quick_save(self, section: str, key: str, value) -> None:
        """Change one setting from the live page: saved to config.toml like the Settings page."""
        import copy
        from .. import config as config_mod
        cfg = copy.deepcopy(self._quick_cfg())
        cfg.setdefault(section, {})[key] = value
        try:
            config_mod.save_config(cfg)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not save the setting: {html.escape(str(e))}", "error")
            self._load_quick_settings()
            return
        self.controller.apply_config(cfg)
        page = self._pages.get(SETTINGS)
        if page is not None and hasattr(page, "load"):
            page.load(copy.deepcopy(cfg))               # the Settings page shows the same values
        self._load_quick_settings()

    def _quick_export_edited(self) -> None:
        path = self.q_export.text().strip()
        g = self._quick_group()
        if g is not None:                               # this group has its own folder: change that
            if path == g.wiki_raw_dir.strip():
                return
            from ..campaign import save_campaign
            g.wiki_raw_dir = path
            try:
                save_campaign(g)
            except Exception as e:  # noqa: BLE001
                self.notice.show_message(f"Could not save the folder: {html.escape(str(e))}", "error")
            self._load_quick_settings()
            return
        if path != str((self._quick_cfg().get("export") or {}).get("wiki_raw_dir", "") or ""):
            self._quick_save("export", "wiki_raw_dir", path)

    def _quick_browse(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self, "Export folder", self.q_export.text())
        if d:
            self.q_export.setText(d)
            self._quick_export_edited()

    # ================================================================== session name
    def _name_target(self) -> tuple[str | None, str | None]:
        """(group slug, session folder) the name belongs to: the live session, else the next one."""
        if self.state in BUSY and self._live_dir:
            slug = getattr(self.controller, "active_campaign_slug", None)
            return (slug if self.state == "recording" else self.selected_campaign()), self._live_dir
        return self.selected_campaign(), None

    def _refresh_name(self, force: bool = False) -> None:
        if not hasattr(self, "name_edit"):
            return
        slug, d = self._name_target()
        key = (slug, d)
        if force or key != self._name_key:
            self._name_key = key
            try:
                from ..library import default_name, session_number
                self._name_default = default_name(session_number(slug, Path(d) if d else None))
            except Exception:  # noqa: BLE001
                self._name_default = "Session"
            if d and not self._name_pending_set:       # a continued session may have its name
                try:
                    self._name_custom = str(SessionStore(Path(d)).meta.get("name") or "").strip() or None
                except Exception:  # noqa: BLE001
                    pass
        if not self.name_edit.hasFocus():
            self.name_edit.setText(self._name_custom or self._name_default)

    def _name_edited(self) -> None:
        text = " ".join(self.name_edit.text().split())
        name = None if not text or text == self._name_default else text
        if name == self._name_custom:
            self.name_edit.setText(name or self._name_default)
            return
        self._name_custom = name
        self.name_edit.setText(name or self._name_default)
        if self.state == "recording" and self._live_dir:
            try:
                self.controller.set_session_name(name)
            except Exception as e:  # noqa: BLE001
                self.notice.show_message(f"Could not rename the session: {html.escape(str(e))}", "error")
        else:
            self._name_pending_set = True               # given to the session when it starts
        self.name_edit.clearFocus()

    def _apply_pending_name(self) -> None:
        """The session started (or got its folder): give it the name typed before Start."""
        if getattr(self, "_name_pending_set", False) and self.state == "recording" and self._live_dir:
            self._name_pending_set = False
            try:
                self.controller.set_session_name(self._name_custom)
            except Exception:  # noqa: BLE001
                pass

    # ================================================================== start / stop
    def _start_stop_clicked(self) -> None:
        if self.state == "recording":
            self.stop_recording()
        elif self.state == "idle":
            self.start_recording(self.selected_campaign())

    def _resumable(self, slug: str | None) -> Path | None:
        cfg = getattr(self.controller, "cfg", {}) or {}
        within = float(cfg.get("session", {}).get("resume_within_min", 30)) * 60
        if within <= 0:
            return None
        try:
            return find_resumable(slug, None, within)
        except Exception:  # noqa: BLE001
            return None

    def start_recording(self, slug: str | None, resume: bool | None = None, prev: Path | None = None) -> None:
        if self.state != "idle":
            return
        if slug != self.selected_campaign():
            idx = self.campaign_combo.findData(slug) if slug else 0
            if idx >= 0:
                self.campaign_combo.setCurrentIndex(idx)
        if resume is None:
            prev = self._resumable(slug)
            if prev is not None:
                self._ask_resume(slug, prev)
                return
            resume = False
        self.live_notice.clear()
        self.hover_card.dismiss()
        cfg = getattr(self.controller, "cfg", {}) or {}
        self.transcript.line_audio = bool((cfg.get("audio") or {}).get("record_audio", True))
        self.transcript.clear_lines()
        self._elapsed_before, self._resume_loaded, self._pending_pause = 0.0, None, None
        self._live_dir = None
        self._preloaded = 0
        self._resume_exact = False
        self._people.clear()
        self._recording_notified = False
        if resume:                    # continuing: show that session now, not a new one first
            self._preload_resume(prev if prev is not None else self._resumable(slug))
        self.controller.start(slug, resume) if _accepts_resume(self.controller) else self.controller.start(slug)

    def _ask_resume(self, slug: str | None, prev: Path) -> None:
        try:
            st = SessionStore(prev)
            started = datetime.fromtimestamp(st.meta["wall0"]).strftime("%H:%M")
            ago = max(1, round((time.time() - st.last_activity()) / 60))
        except Exception:  # noqa: BLE001
            started, ago = "earlier", "a few"
        self.show_window()
        self.go(LIVE)
        self.live_notice.show_message(
            f"The session that started at <b>{started}</b> stopped {ago} min ago without being exported. "
            f"Continue it, so this recording is added to the same transcript?",
            actions=[("Continue session", lambda: self.start_recording(slug, True, prev), "accent"),
                     ("Start a new one", lambda: self.start_recording(slug, False), ""),
                     ("Cancel", None, "flat")])

    def stop_recording(self) -> None:
        if self.state == "recording":
            self.controller.stop()

    # ================================================================== controller slots
    def _on_state(self, state: str) -> None:
        prev, self.state = self.state, state
        busy = state in BUSY
        t = tokens()
        self.start_btn.setEnabled(state in ("idle", "recording"))
        self.start_btn.set_kind("stop" if state == "recording" else "start" if state == "idle" else "busy")
        self.start_btn.setText({"recording": "Stop", "finishing": "Finishing", "starting": "Starting",
                                "loading": "Loading"}.get(state, "Start"))
        # while recording the group can still change: the session moves to it
        self.campaign_combo.setEnabled(not busy or state == "recording")
        self.players_title.setText("In the call" if busy else "People")
        self.state_label.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
        self.state_label.setText(self._headline())
        dot = {"recording": t.danger, "idle": t.success, "error": t.danger}.get(state, t.warning)
        pulsing = state in ("recording", "loading", "starting", "finishing")
        self.rail_dot.set_state(dot, pulsing)
        self.rail_state.setText(STATE_TEXT.get(state, state))
        camp = self.campaign_combo.currentText() if self.selected_campaign() else ""
        if busy and self.last_status.get("campaign"):
            camp = self.last_status["campaign"]
        self.tray.update_state(state, camp)
        self.setWindowIcon(state_icon(state) if state in ("recording", "error") else app_icon())
        if state == "recording" and prev != "recording":
            self._rec_started = time.time()
            self._recording_notified = False
            QTimer.singleShot(1500, self._notify_recording)
        if state != "recording":
            self._rec_started = None
        if state == "idle" and prev == "starting" and self._preloaded:
            self.transcript.clear_lines()               # it didn't start: no half-continued session
            self._preloaded = 0
        if state == "idle" and prev in BUSY:
            self.session_label.setText("")
            self.refresh_players()
            self._live_dir = None                       # the next session gets the next number
            self._name_custom, self._name_pending_set = None, False
        self._load_quick_settings()
        if prev == "loading" and state == "idle":
            self.live_notice.clear() if self.live_notice.is_showing() and not self.live_notice.buttons else None
        self._update_meta()

    def _headline(self) -> str:
        if self.state == "recording" and self._rec_started:
            s = int(self._elapsed_before + time.time() - self._rec_started)
            h, rem = divmod(s, 3600)
            return f"Recording  {h:d}:{rem // 60:02d}:{rem % 60:02d}" if h else \
                f"Recording  {rem // 60:d}:{rem % 60:02d}"
        if self.state == "starting" and self._preloaded:
            return "Continuing"
        if self.state == "finishing":
            n = int(self.last_status.get("backlog") or 0)
            return f"Finishing ({n} left)" if n else "Finishing"
        return HEADLINE.get(self.state, self.state)

    def _tick(self) -> None:
        if self.state in ("recording", "finishing"):
            self.state_label.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
            self.state_label.setText(self._headline())

    def _notify_recording(self) -> None:
        if self.state != "recording" or getattr(self, "_recording_notified", False):
            return
        self._recording_notified = True
        if self.isVisible() and not self.isMinimized():
            return                                    # the window already says it
        st = self.last_status
        text = "Recording started"
        if st.get("campaign"):
            text += f" - {st['campaign']}"
        if st.get("resumed"):
            text += " (continued previous session)"
        self.tray.notify("Session Listener", text + ".")

    def _finishing_text(self) -> str:
        n = int(self.last_status.get("backlog") or 0)
        return f"Finishing... ({n} left)"

    def _on_line(self, ln: dict) -> None:
        if self._pending_pause:
            ln = dict(ln, pause=self._pending_pause)
            self._pending_pause = None
        self.transcript.add_line(ln)

    def _remove_live_line(self, n: int) -> None:
        """"Remove" under a faint live line: it's left out of the session (Undo puts it back)."""
        from ..library import remove_line, unremove_line
        d = getattr(self, "_live_dir", None)
        if not d or not (0 <= n < len(self.transcript.lines)):
            return
        ln = self.transcript.lines[n]
        try:
            if not remove_line(Path(d), ln, self.state in BUSY):
                return
        except Exception as e:  # noqa: BLE001
            self.live_notice.show_message(f"Could not remove the line: {html.escape(str(e))}", "error")
            return
        lines = list(self.transcript.lines)
        del lines[n]
        self.transcript.set_lines(lines)

        def undo():
            try:
                unremove_line(Path(d), ln)
            except Exception:  # noqa: BLE001
                return
            back = list(self.transcript.lines)
            back.insert(min(n, len(back)), ln)
            self.transcript.set_lines(back)
        self.live_notice.show_message("Line removed.", "success", timeout_ms=6000, actions=[("Undo", undo, "flat")])

    def _play_live_line(self, n: int) -> None:
        """Speaker icon next to a live line: play it from the recording (being written)."""
        from ..library import line_clip
        from .line_audio import play_clip
        d = getattr(self, "_live_dir", None)
        if not d or not (0 <= n < len(self.transcript.lines)):
            return
        try:
            clip = line_clip(SessionStore(Path(d)), self.transcript.lines[n])
        except Exception:  # noqa: BLE001
            clip = None
        if clip is None:
            self.live_notice.show_message("There's no audio for this line (yet).", timeout_ms=4000)
            return
        play_clip(clip, self.transcript, n, self.live_notice)

    def _preload_resume(self, prev: Path | None) -> None:
        """Continue session: show the session being continued right away (its lines, name,
        recorded time and the pause note), while the engine is still starting."""
        if prev is None:
            return
        try:
            from .. import library
            from ..session_store import pause_text, pauses
            store = SessionStore(Path(prev))
            meta = store.meta
            stopped = min(meta.get("wall_end") or store.last_activity(), time.time())
            elapsed = max(0.0, stopped - meta["wall0"] - sum(b - a for _o, a, b in pauses(meta)))
            lines = [dict(ln) for ln in library.load_for_reading(self.controller.cfg, Path(prev)).lines]
        except Exception as e:  # noqa: BLE001
            self._on_log(f"Could not show the session being continued: {e}")
            return
        self._live_dir = str(prev)
        self._resume_loaded = str(prev)
        self._preloaded = len(lines)
        self._elapsed_before = elapsed
        self._pending_pause = pause_text(stopped, time.time())
        self.transcript.set_lines(lines)
        self.transcript.verticalScrollBar().setValue(self.transcript.verticalScrollBar().maximum())
        self._refresh_name(force=True)

    def _drop_preload(self) -> None:
        """The engine started a new session after all (another channel...): remove the preview."""
        n, self._preloaded = self._preloaded, 0
        self._resume_loaded, self._elapsed_before, self._pending_pause = None, 0.0, None
        self.transcript.set_lines([dict(ln) for ln in self.transcript.lines[n:]])
        if self.transcript.lines:
            self.transcript.lines[0].pop("pause", None)
            self.transcript.set_lines(list(self.transcript.lines))
        self._refresh_name(force=True)

    def _show_continued(self, st: dict) -> None:
        """A continued session: show what was said before the pause above the new lines, with a
        small note where it paused, and let the timer go on from where it stopped."""
        d = st.get("session_dir")
        if not d or self.state != "recording":
            return
        if self._preloaded and (not st.get("resumed") or self._resume_loaded != d):
            self._drop_preload()
        if not st.get("resumed"):
            return
        if self._resume_loaded == d:                    # already shown: just take the exact numbers
            if self._preloaded and not getattr(self, "_resume_exact", False):
                self._resume_exact = True
                self._elapsed_before = float(st.get("elapsed_before") or self._elapsed_before)
                if st.get("pause"):
                    if self._pending_pause:
                        self._pending_pause = st["pause"]
                    elif len(self.transcript.lines) > self._preloaded:
                        self.transcript.lines[self._preloaded]["pause"] = st["pause"]
                        self.transcript.set_lines(list(self.transcript.lines), keep_position=True)
            return
        self._resume_loaded = d
        self._elapsed_before = float(st.get("elapsed_before") or 0.0)
        try:
            from .. import library
            from ..session_store import pauses
            store = SessionStore(Path(d))
            cut = pauses(store.meta)[-1][0] if pauses(store.meta) else float("inf")
            reading = library.load_for_reading(self.controller.cfg, Path(d))
            earlier = [dict(ln) for ln in reading.lines if float(ln.get("start", 0)) < cut - 0.5]
        except Exception as e:  # noqa: BLE001
            self._on_log(f"Could not show the earlier part of the session: {e}")
            return
        live =[dict(ln) for ln in self.transcript.lines]
        if live:
            live[0]["pause"] = st.get("pause")
        else:
            self._pending_pause = st.get("pause")
        self.transcript.set_lines(earlier + live, keep_position=True)
        self.transcript.verticalScrollBar().setValue(self.transcript.verticalScrollBar().maximum())

    def _on_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{ts}] {msg}")

    def _on_error(self, msg: str) -> None:
        self._on_log(f"ERROR: {msg}")
        self.live_notice.show_message(html.escape(msg), "error")
        if not self.isVisible() or self.isMinimized():
            self.tray.notify("Session Listener - error", msg, "error",
                             on_click=lambda: (self.show_window(), self.go(LIVE)))

    def _update_meta(self) -> None:
        st = self.last_status
        busy = self.state in BUSY
        if busy and st.get("discord"):
            d = st["discord"]
            d = {"connected": "Discord connected"}.get(d, f"Discord {d}")
            if st.get("channel"):
                d += f" to #{st['channel']}"
            people = st.get("people") or []
            if people:
                d += f", {len(people)} {'person' if len(people) == 1 else 'people'}"
            self.discord_label.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
            self.discord_label.setText(d)
            self.discord_label.setToolTip("In the call: " + ", ".join(people) if people else "")
        else:
            camp = self.campaign_combo.currentText() if self.selected_campaign() else "No group"
            self.discord_label.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
            self.discord_label.setText(camp)
            self.discord_label.setToolTip("")
        model = st.get("model") or getattr(self.controller, "model_name", None)
        self.model_label.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
        self.model_label.setText(f"{model}" if model else "")
        self._sep1.setVisible(bool(model))
        sess = self.session_label.text()
        self._sep2.setVisible(bool(sess))
        self._refresh_name()

    def _on_status(self, st: dict) -> None:
        self.last_status = dict(st)
        if st.get("session_dir"):
            self._live_dir = st["session_dir"]       # where the live lines' audio is
        if st.get("session") and self.state in BUSY:
            name = st["session"]
            try:
                when = datetime.strptime(name.split("_")[1] + name.split("_")[2], "%Y-%m-%d%H-%M-%S")
                label = f"session from {when:%H:%M}"
            except (IndexError, ValueError):
                label = name
            self.session_label.setTextFormat(Qt.PlainText)        # names may contain ' & < (shown as typed)
            self.session_label.setText(label + (" (continued)" if st.get("resumed") else ""))
            self.session_label.setToolTip(name)
        elif self.state not in BUSY:
            self.session_label.setText("")
        self._show_continued(st)
        self._apply_pending_name()
        self._update_meta()
        self._tick()
        if self.state in BUSY and st.get("campaign") and st["campaign"] != self.tray.campaign:
            self.tray.update_state(self.state, st["campaign"])
        members = st.get("members") or []
        live = {m["uid"] for m in members}
        for m in members:
            self._people[m["uid"]] = dict(m)
        for uid, m in self._people.items():
            m["live"] = uid in live
        if members or self.state in BUSY:
            self.refresh_players()

    def _on_session_finished(self, session_dir: str) -> None:
        self.library.refresh()
        d = Path(session_dir)

        def open_it():
            self.show_window()
            self.go(SESSIONS)
            self.library.select(d)
        self.live_notice.show_message(
            "Saved. Open it in Sessions to check the highlighted words, then export it.",
            "success", actions=[("Open in Sessions", open_it, "accent"), ("Later", None, "flat")])
        if not self.isVisible() or self.isMinimized():
            self.tray.notify("Session saved", "Open it in Sessions to check words and export it.",
                             on_click=open_it)

    # ================================================================== players / characters
    def _players_campaign(self) -> tuple[str | None, str]:
        """Campaign being edited: the recording one, else the selected one."""
        slug = getattr(self.controller, "active_campaign_slug", None) if self.state in BUSY else None
        slug = slug or self.selected_campaign()
        name = self.campaign_combo.currentText() if slug == self.selected_campaign() else (
            self.last_status.get("campaign") or slug or "")
        return slug, name

    def refresh_players(self) -> None:
        slug, cname = self._players_campaign()
        chars: dict[str, str] = {}
        if slug:
            try:
                chars = dict(load_campaign(slug).characters)
            except Exception:  # noqa: BLE001
                chars = {}
        rows: dict[str, dict] = {}
        for uid, m in self._people.items():
            info = dict(m)
            info["character"] = next((chars[k] for k in (uid, m.get("username"),
                                      (m.get("username") or "").lower()) if k and k in chars), "")
            rows[uid] = info
        known_users = {(m.get("username") or "").lower() for m in self._people.values()} | set(self._people)
        for key, ch in chars.items():
            if key.lower() not in known_users and key not in known_users:
                rows["user:" + key] = {"uid": None, "username": key, "name": key, "character": ch,
                                       "live": False}
        self.players_title.setText("In the call" if self.state in BUSY else "People")
        if not slug:
            self.players_hint.setText("Pick a group to give people custom names.")
        elif not rows:
            self.players_hint.setText("People in the voice channel show up here once you start. "
                                      "Type a custom name next to anyone's name.")
        else:
            self.players_hint.setText(f"Custom names in {html.escape(cname)}. Lines show as "
                                      f"“Custom name (Discord name)”.")
        if set(rows) != set(self._player_rows):          # rebuild only when people change
            for key in list(self._player_rows):
                if key not in rows:
                    self._player_rows.pop(key).deleteLater()
            for key in rows:
                if key not in self._player_rows:
                    row = PlayerRow(key, self.set_character)
                    self._player_rows[key] = row
                    self.players_layout.insertWidget(self.players_layout.count() - 1, row)
        for key, info in rows.items():
            row = self._player_rows[key]
            row.set_info(info)
            row.edit.setEnabled(bool(slug))

    def set_character(self, who: dict, character: str) -> None:
        self._set_character_for(self._players_campaign()[0], who, character)

    def _set_character_for(self, slug: str | None, who: dict, character: str) -> None:
        setter = getattr(self.controller, "set_character", None)
        if not setter:
            return
        try:
            setter(slug, who.get("uid"), who.get("username") or "", character)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not save the custom name: {html.escape(str(e))}", "error")
            return
        self._on_characters_changed()

    def _on_characters_changed(self) -> None:
        """Relabel the live transcript with the new character names."""
        label_for = getattr(self.controller, "label_for", None)
        if label_for and self.transcript.lines:
            lines, changed = [], False
            for ln in self.transcript.lines:
                new = label_for(ln.get("speakers") or []) if ln.get("speakers") else None
                if new and new != ln.get("label"):
                    ln = dict(ln, label=new)
                    changed = True
                lines.append(ln)
            if changed:
                self.transcript.set_lines(lines)
        self.refresh_players()

    # ================================================================== hover editor (live)
    def _hover_ctx(self, t) -> dict:
        slug, cname = self._players_campaign()
        ctx = {"campaign_slug": slug, "campaign_name": cname}
        if t is not None and t.kind == "speaker" and t.line < len(self.transcript.lines):
            sp = self.transcript.lines[t.line].get("speakers") or []
            if sp == ["me"]:
                me = next((m for m in self._people.values() if m.get("self")), None)
                sp = [me["uid"]] if me else []
            if len(sp) == 1 and sp[0] in self._people:
                m = self._people[sp[0]]
                row = self._player_rows.get(sp[0])
                ctx["speaker"] = dict(m, character=row.info.get("character") if row else m.get("character"))
        return ctx

    def _reload_live_vocab(self) -> None:
        reload_vocab = getattr(self.controller, "reload_vocabulary", None)
        if reload_vocab:
            reload_vocab()

    def _on_fixed_here(self, t, heard: str, new: str) -> None:
        """Fix on a live line: that spot only (kept with the session in fixes.jsonl)."""
        from ..library import fix_here
        if not (0 <= t.line < len(self.transcript.lines)):
            return
        ln = self.transcript.lines[t.line]
        d = self._live_dir
        try:
            text = fix_here(Path(d) if d else None, ln, heard, new, t.start, t.end, self.state in BUSY)
        except Exception as e:  # noqa: BLE001
            self.live_notice.show_message(f"Could not save the fix: {html.escape(str(e))}", "error")
            return
        if text is None:
            return
        lines = list(self.transcript.lines)
        lines[t.line] = dict(ln, text=text)
        self.transcript.set_lines(lines)
        self._on_log(f"Fixed here: “{heard}” → “{new}”")

    def _on_vocab_edited(self, heard: str, new_text, path: str) -> None:
        from ..vocab_edit import fixed_lines
        self._reload_live_vocab()
        t = self.hover_card.fixed_target if new_text else None
        self.hover_card.fixed_target = None
        if new_text:
            _gated, forced = fixed_lines(self.transcript.lines, heard, new_text, t)
            if t is not None and forced != _gated and self._live_dir and 0 <= t.line < len(self.transcript.lines):
                from ..library import fix_here           # a clearly heard everyday word: keep this one
                try:
                    fix_here(Path(self._live_dir), self.transcript.lines[t.line], heard, new_text,
                             t.start, t.end, True)
                except Exception:  # noqa: BLE001
                    pass
            lines = [dict(ln, text=f) for ln, f in zip(self.transcript.lines, forced)]
            if any(a["text"] != b["text"] for a, b in zip(lines, self.transcript.lines)):
                self.transcript.set_lines(lines)
            self._on_log(f"Vocabulary: “{heard}” → “{new_text}” ({Path(path).parent.name or 'common'})")
        else:
            self._on_log(f"Vocabulary updated: {heard} ({Path(path).name})")
        page = self._pages.get(VOCABULARY)
        if page is not None and hasattr(page, "reload"):
            page.reload()

    def on_theme_changed(self) -> None:          # light only; kept for callers
        self.transcript.restyle()
        self.start_btn.animate_color()
        self._on_state(self.state)

    # ================================================================== sessions (old API names)
    def refresh_pending(self) -> list[Path]:
        self.library.refresh()
        try:
            return pending_sessions()
        except Exception:  # noqa: BLE001
            return []

    def review_latest_pending(self) -> None:
        pend = self.refresh_pending()
        self.show_window()
        self.go(SESSIONS)
        if pend:
            self.library.select(pend[0])

    def open_review(self, session_dir: str) -> None:
        """Show a session in the library (there is no separate review window any more)."""
        self.show_window()
        self.go(SESSIONS)
        self.library.select(Path(session_dir))

    def open_settings(self) -> None:
        self.show_window()
        self.go(SETTINGS)

    def open_vocabulary(self) -> None:
        self.show_window()
        self.go(VOCABULARY)

    def open_logs_folder(self) -> None:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(LOGS_DIR))  # noqa: S606 (Windows)

    def first_run_prompt(self) -> None:
        self.show_window()
        self.go(SETTINGS)
        self.notice.show_message("Welcome. Set up your Discord application and the export folder here; "
                                 "everything else can stay as it is.")

    # ================================================================== window / tray
    def startup(self) -> None:
        """Called once by app.main(): load the model and mention sessions not exported yet."""
        self.controller.load_model_async()
        pend = self.refresh_pending()
        if pend and (not self.isVisible() or self.isMinimized()):
            n = len(pend)
            self.tray.notify("Session Listener",
                             f"{n} session{'s' if n != 1 else ''} not exported yet.",
                             on_click=self.review_latest_pending)

    def show_window(self) -> None:
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def toggle_window(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_window()

    def closeEvent(self, e: QCloseEvent) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        if self._quitting:
            e.accept()
            return
        e.ignore()
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.settings.setValue("tray_hint_shown", True)
            self.tray.notify("Session Listener", "Still running in the tray. Right-click the icon to quit.")

    # ================================================================== quit
    def quit_app(self, confirmed: bool = False) -> None:
        if self._quitting:
            return
        if self.state in BUSY and not confirmed:
            self.show_window()
            self.go(LIVE)
            self.live_notice.show_message(
                "A session is being recorded. Stop it and quit? What's still being transcribed is "
                "finished and saved first.", "error",
                actions=[("Stop and quit", lambda: self.quit_app(True), "danger"), ("Keep recording", None, "flat")])
            return
        self._quitting = True
        self.settings.setValue("geometry", self.saveGeometry())
        self.hover_card.dismiss()
        if self.isVisible():
            self.go(LIVE)
            self.live_notice.show_progress("Finishing and closing ...")

        def run():
            try:
                self.controller.shutdown()
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
        self._shutdown_thread = threading.Thread(target=run, name="shutdown", daemon=True)
        self._shutdown_thread.start()
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._poll_shutdown)
        self._poll.start(100)

    def _poll_shutdown(self) -> None:
        if self._shutdown_thread and self._shutdown_thread.is_alive():
            n = int(self.last_status.get("backlog") or 0)
            if n:
                self.live_notice.label.setText(f"Finishing and closing ... ({n} left)")
            return
        self._poll.stop()
        self.tray.hide()
        self.close()
        self._final_quit()


def _accepts_resume(controller) -> bool:
    import inspect
    try:
        return "resume" in inspect.signature(controller.start).parameters
    except (TypeError, ValueError):
        return False
