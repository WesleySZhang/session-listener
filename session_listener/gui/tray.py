"""System-tray icon: state icon + tooltip, context menu, balloon notifications."""
from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ..campaign import list_campaigns, load_campaign
from ..session_store import pending_sessions
from .icons import state_icon

STATE_TEXT = {
    "loading": "Loading speech model",
    "idle": "Ready",
    "starting": "Starting",
    "recording": "Recording",
    "finishing": "Finishing transcription",
    "error": "Error",
}


class TrayIcon(QSystemTrayIcon):
    """Owned by the MainWindow; all actions go back through the window."""

    def __init__(self, window):
        super().__init__(state_icon("loading"), window)
        self.window = window
        self.state = "loading"
        self.campaign: str | None = None
        self._on_click: Callable[[], None] | None = None   # what clicking the last balloon does
        self.last_message: tuple[str, str] | None = None

        self.menu = QMenu()
        self.menu.aboutToShow.connect(self.rebuild_menu)
        self.setContextMenu(self.menu)
        self.activated.connect(self._activated)
        self.messageClicked.connect(self._message_clicked)
        self.rebuild_menu()
        self.update_state("loading")

    # ------------------------------------------------------------------ state
    def update_state(self, state: str, campaign: str | None = None) -> None:
        self.state = state
        if campaign is not None:
            self.campaign = campaign or None
        self.setIcon(state_icon(state))
        tip = f"Session Listener - {STATE_TEXT.get(state, state)}"
        if self.campaign:
            tip += f"\nGroup: {self.campaign}"
        self.setToolTip(tip)

    # ------------------------------------------------------------------ menu
    def rebuild_menu(self) -> None:
        w = self.window
        m = self.menu
        m.clear()
        idle = self.state == "idle"
        recording = self.state == "recording"

        start = m.addMenu("Start recording")
        start.setEnabled(idle)
        a = start.addAction("No group")
        a.triggered.connect(lambda: w.start_recording(None))
        try:
            slugs = list_campaigns()
        except Exception:  # noqa: BLE001
            slugs = []
        for slug in slugs:
            try:
                name = load_campaign(slug).name
            except Exception:  # noqa: BLE001
                name = slug
            a = start.addAction(name)
            a.triggered.connect(lambda _=False, s=slug: w.start_recording(s))

        a = m.addAction("Stop recording")
        a.setEnabled(recording)
        a.triggered.connect(w.stop_recording)
        m.addSeparator()
        m.addAction("Show window").triggered.connect(w.show_window)
        try:
            n = len(pending_sessions())
        except Exception:  # noqa: BLE001
            n = 0
        a = m.addAction(f"Sessions ({n} not exported)" if n else "Sessions")
        a.triggered.connect(w.review_latest_pending)
        m.addAction("Vocabulary").triggered.connect(w.open_vocabulary)
        m.addAction("Settings").triggered.connect(w.open_settings)
        m.addSeparator()
        m.addAction("Quit").triggered.connect(w.quit_app)

    def action_texts(self) -> list[str]:
        return [a.text() for a in self.menu.actions() if not a.isSeparator()]

    # ------------------------------------------------------------------ clicks
    def _activated(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.window.toggle_window()
        elif reason == QSystemTrayIcon.DoubleClick:
            # Windows sends Trigger then DoubleClick: make a double-click always end "shown".
            self.window.show_window()

    # ------------------------------------------------------------------ balloons
    def notify(self, title: str, text: str, kind: str = "info",
               on_click: Callable[[], None] | None = None, msecs: int = 8000) -> None:
        icon = {"info": QSystemTrayIcon.Information, "warning": QSystemTrayIcon.Warning,
                "error": QSystemTrayIcon.Critical}.get(kind, QSystemTrayIcon.Information)
        self._on_click = on_click
        self.last_message = (title, text)
        self.showMessage(title, text, icon, msecs)

    def _message_clicked(self) -> None:
        cb, self._on_click = self._on_click, None
        if cb:
            cb()
        else:
            self.window.show_window()
