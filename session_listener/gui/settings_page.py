"""Settings page (inside the main window): edits config.toml via config.save_config and the
start-with-Windows flag. Errors and "Saved" appear in the page's inline notice."""
from __future__ import annotations

import copy
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from .. import config as config_mod
from . import autostart
from .combo import Combo
from .page_kit import FormGrid, PageFrame, button, section, with_button

MODELS = ["auto", "tiny", "base", "small", "medium", "large-v3", "distil-large-v3"]
NAME_SOURCES = [
    ("display_name", "Display name (same in every server)"),
    ("nickname", "Server nickname (falls back to display name)"),
    ("username", "Unique @username"),
]
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8})?$")


def input_device_names() -> list[str]:
    """Unique input device names (the same mic shows up once per host API). [] on error."""
    try:
        from ..mic import list_input_devices
        names: list[str] = []
        for _i, name, _api, _sr in list_input_devices():
            if name not in names:
                names.append(name)
        return names
    except Exception:
        return []



from .help_popover import HelpButton  # noqa: E402

DISCORD_SETUP = (
    "<b>Set up Discord</b> (once, about 2 minutes)"
    "<ol style='margin-left: -20px'>"
    "<li>Open <a href='https://discord.com/developers/applications'>discord.com/developers/applications</a> "
    "and click <b>New Application</b>. Any name works.</li>"
    "<li>In the left menu, click <b>OAuth2</b>.</li>"
    "<li>Copy the <b>Client ID</b> and paste it below.</li>"
    "<li>Click <b>Reset Secret</b>. Copy the secret and paste it below. Discord shows it only once.</li>"
    "<li>Under <b>Redirects</b>, click <b>Add Redirect</b>, type <b>http://localhost</b> and click "
    "<b>Save Changes</b>. It must match <i>Redirect URI</i> below.</li>"
    "<li>Click <b>Save changes</b> here. The first time you press <b>Start</b>, Discord asks you to "
    "<b>Authorize</b>. Click it.</li>"
    "</ol>"
    "<span style='color:#6b5e54'>No bot is needed. Changed the ID or secret later? Delete "
    "<b>token.json</b> in the app folder so Discord asks again.</span>"
)

class _SpinBox(QSpinBox):
    """The mouse wheel scrolls the page, never changes the number (type or use the arrows)."""

    def wheelEvent(self, e) -> None:
        e.ignore()


class _DoubleSpinBox(QDoubleSpinBox):
    def wheelEvent(self, e) -> None:
        e.ignore()

class SettingsPage(QWidget):
    """Edit settings in place. "Save changes" validates, writes with save_config() and emits
    `saved(new_cfg)`; `cfg` then holds the saved dict. The dict passed in is never modified."""

    saved = Signal(dict)

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.frame = PageFrame(self, "Settings",
                               "Stored in config.toml. Every setting is explained in config.example.toml.")
        self.notice = self.frame.notice
        b = self.frame.body
        self._build_general(b)
        self._build_discord(b)
        self._build_audio(b)
        self._build_transcription(b)
        self._build_sessions(b)

        f = self.frame.footer
        self.save_btn = button("Save changes", "accent", self.save)
        self.revert_btn = button("Revert", "flat", self.revert, "Discard unsaved changes")
        f.addWidget(self.save_btn)
        f.addWidget(self.revert_btn)
        f.addStretch(1)

        for w in (self.display_name, self.client_id, self.client_secret, self.redirect_uri,
                  self.process_names, self.language, self.wiki_dir):
            w.textChanged.connect(self._update_buttons)
        for w in (self.autostart_cb, self.record_audio, self.save_audio):
            w.toggled.connect(self._update_buttons)
        for w in (self.name_source, self.mic_device, self.mic_floor):
            w.currentIndexChanged.connect(self._update_buttons)
        self.model.currentTextChanged.connect(self._update_buttons)
        self.device.currentIndexChanged.connect(self._update_buttons)
        self._gpu_cancel = None
        self._gpu_count = None
        self._gpu_refresh()
        for w in (self.latency, self.resume, self.threshold):
            w.valueChanged.connect(self._update_buttons)
            w.setButtonSymbols(QAbstractSpinBox.NoButtons)   # type or arrow keys; no fiddly steppers
        self.load(cfg)

    def _show_mic_level(self) -> None:
        """How loud your speech usually is (measured in your latest session), to pick a level."""
        level = None
        try:
            from ..session_store import list_sessions
            import json
            for d in list_sessions()[:10]:
                v = json.loads((d / "session.json").read_text("utf-8")).get("mic_level_db")
                if isinstance(v, (int, float)):
                    level = float(v)
                    break
        except Exception:  # noqa: BLE001
            level = None
        text = ("Clicks and breathing on your mic can become made-up words. Sounds quieter than this are ignored; "
                "too high and quiet speech is lost too.")
        if level is not None:
            text += f" In your latest session your speech was around {level:.0f} dB: pick at least 10 dB below that."
        lab = getattr(self, "mic_floor_help", None)
        if hasattr(lab, "setText"):
            lab.setText(text)

    # ------------------------------------------------------------------ GPU support
    gpu_progress = Signal(int, int)
    gpu_finished = Signal(str)          # "" = done, else the error ("cancelled")

    def _gpu_refresh(self) -> None:
        from .. import gpu_runtime
        if self._gpu_count is None:
            try:
                from ..gpu import nvidia_gpus
                self._gpu_count = nvidia_gpus()
            except Exception:  # noqa: BLE001
                self._gpu_count = 0
        busy = self._gpu_cancel is not None
        self.gpu_bar.setVisible(busy)
        muted = "color: palette(placeholder-text);"
        if busy:
            return
        if gpu_runtime.downloaded():
            self.gpu_status.setText("Downloaded. The speech model runs on your NVIDIA graphics card.")
            self.gpu_btn.setText("Remove GPU support")
            self.gpu_btn.setVisible(True)
        elif gpu_runtime.env_libraries():
            self.gpu_status.setText("Included (running from source).")
            self.gpu_btn.setVisible(False)
        elif self._gpu_count:
            self.gpu_status.setText(f"An NVIDIA graphics card was found. Download GPU support "
                                    f"({gpu_runtime.size_text(gpu_runtime.DOWNLOAD_BYTES)}, once) to transcribe "
                                    f"much faster with the most accurate model.")
            self.gpu_btn.setText("Download GPU support")
            self.gpu_btn.setVisible(True)
        else:
            self.gpu_status.setText("No NVIDIA graphics card found: the speech model runs on the processor. "
                                    "(AMD and Intel graphics cards aren't supported by the speech engine.)")
            self.gpu_btn.setVisible(False)
        self.gpu_status.setStyleSheet("" if self._gpu_count else muted)

    def _gpu_clicked(self) -> None:
        from .. import gpu_runtime
        if self._gpu_cancel is not None:
            self._gpu_cancel.set()
            return
        if gpu_runtime.downloaded():
            gpu_runtime.remove()
            self.gpu_status.setText("Removed. Fully gone after Session Listener restarts.")
            self.gpu_btn.setVisible(False)
            return
        import threading
        self._gpu_cancel = threading.Event()
        cancel = self._gpu_cancel
        self.gpu_btn.setText("Cancel")
        self.gpu_bar.setValue(0)
        self.gpu_bar.setVisible(True)
        self.gpu_status.setText("Downloading GPU support ...")
        try:
            self.gpu_progress.disconnect()
            self.gpu_finished.disconnect()
        except (RuntimeError, TypeError):
            pass
        self.gpu_progress.connect(self._gpu_progress)
        self.gpu_finished.connect(self._gpu_done)

        def work():
            try:
                gpu_runtime.download(lambda d, t: self.gpu_progress.emit(d, t), cancel)
                self.gpu_finished.emit("")
            except gpu_runtime.Cancelled:
                self.gpu_finished.emit("cancelled")
            except Exception as e:  # noqa: BLE001
                self.gpu_finished.emit(f"{type(e).__name__}: {e}")
        threading.Thread(target=work, name="gpu-download", daemon=True).start()

    def _gpu_progress(self, done: int, total: int) -> None:
        from .. import gpu_runtime
        self.gpu_bar.setValue(int(1000 * done / max(1, total)))
        self.gpu_status.setText(f"Downloading GPU support ... {gpu_runtime.size_text(done)} of "
                                f"{gpu_runtime.size_text(total)}")

    def _gpu_done(self, err: str) -> None:
        self._gpu_cancel = None
        self._gpu_refresh()
        if err == "cancelled":
            self.gpu_status.setText("Download cancelled. Download again to continue where it stopped.")
        elif err:
            self.gpu_status.setText(f"Download failed: {err}")
        else:
            self.gpu_ready.emit()

    gpu_ready = Signal()                 # downloaded: reload the model to use the GPU

    # ------------------------------------------------------------------ building
    def _build_general(self, b) -> None:
        section(b, "You", first=True)
        g = FormGrid()
        self.display_name = QLineEdit()
        g.add("Display name", self.display_name, "How your own lines are labelled in transcripts.")
        self.autostart_cb = QCheckBox("Start Session Listener when Windows starts")
        self.autostart_cb.setToolTip("Adds a 'SessionListener' entry under your user's Run registry key.")
        g.add("", self.autostart_cb)
        b.addLayout(g)

    def _build_discord(self, b) -> None:
        section(b, "Discord", "Your own Discord app shows who is talking. It never joins a call.")
        self.setup_help = HelpButton("How to set up Discord", DISCORD_SETUP)
        b.addWidget(self.setup_help, 0, Qt.AlignLeft)
        b.addSpacing(12)
        g = FormGrid()
        self.client_id = QLineEdit()
        g.add("Client ID", self.client_id)
        self.client_secret = QLineEdit()
        self.client_secret.setEchoMode(QLineEdit.Password)
        self.show_secret = QCheckBox("Show")
        self.show_secret.toggled.connect(self._toggle_secret)   # bound methods, not lambdas: no ref cycles
        row = with_button(self.client_secret, self.show_secret)
        g.add("Client secret", row)
        self.redirect_uri = QLineEdit()
        g.add("Redirect URI", self.redirect_uri, "Must match a Redirect in the Developer Portal exactly.")
        self.name_source = Combo()
        g.add("Label speakers by", self.name_source)
        self.process_names = QLineEdit()
        g.add("Process names", self.process_names, "Comma separated. The first one running is used.")
        b.addLayout(g)

    def _toggle_secret(self, on: bool) -> None:
        self.client_secret.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)

    def _build_audio(self, b) -> None:
        section(b, "Audio")
        g = FormGrid()
        self.mic_device = Combo()
        g.add("Microphone", self.mic_device, "Windows default follows the default input device.")
        self.mic_floor = Combo()
        for label, v in (("Off: transcribe every sound", 0), ("Very quiet sounds (below −55 dB)", -55),
                         ("Quiet sounds (below −50 dB)", -50), ("Faint sounds (below −45 dB)", -45),
                         ("Everything but clear speech (below −40 dB)", -40)):
            self.mic_floor.addItem(label, v)
        self.mic_floor_help = g.add("Ignore on your mic", self.mic_floor, "Clicks and breathing on your mic can become made-up words.")
        self.mic_floor.setToolTip("Clicks, breathing and keyboard sounds on your microphone can be turned into "
                                  "made-up words. Sounds quieter than this are ignored. Too high, and quiet "
                                  "speech is lost too.")
        self.record_audio = QCheckBox("Audio Replay")
        self.record_audio.setToolTip("Saves the call's audio with the transcript, so the speaker icon next to "
                                     "a line plays what was said. Applies from the next session.")
        g.add("", self.record_audio, "The speaker icon next to a line plays what was said. Off = only the "
              "text is saved. Applies from the next session.")
        self.save_audio = QCheckBox("Save Audio")
        self.save_audio.setToolTip("Keeps the audio after the session is exported. Off = it's deleted then.")
        g.add("", self.save_audio, "Keeps the audio after the session is exported. Off = it's deleted then.")
        self.record_audio.toggled.connect(self.save_audio.setEnabled)
        b.addLayout(g)

    def _build_transcription(self, b) -> None:
        section(b, "Transcription", "Model changes take effect after the model is reloaded.")
        g = FormGrid()
        self.device = Combo()
        for label, key in (("Automatic", "auto"), ("NVIDIA graphics card (GPU)", "gpu"), ("Processor (CPU)", "cpu")):
            self.device.addItem(label, key)
        g.add("Run on", self.device, "Automatic uses an NVIDIA graphics card when GPU support is downloaded, "
                                     "otherwise the processor. AMD and Intel graphics cards run on the processor.")
        gw = QWidget()
        gl = QVBoxLayout(gw)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(6)
        self.gpu_status = QLabel()
        self.gpu_status.setWordWrap(True)
        gl.addWidget(self.gpu_status)
        row = QHBoxLayout()
        self.gpu_btn = QPushButton()
        self.gpu_btn.setCursor(Qt.PointingHandCursor)
        self.gpu_btn.clicked.connect(self._gpu_clicked)
        row.addWidget(self.gpu_btn)
        self.gpu_bar = QProgressBar()
        self.gpu_bar.setRange(0, 1000)
        self.gpu_bar.setTextVisible(False)
        self.gpu_bar.setMaximumHeight(8)
        row.addWidget(self.gpu_bar, 1)
        gl.addLayout(row)
        g.add("GPU support", gw, "")
        self.model = Combo()
        self.model.setEditable(True)
        self.model.addItems(MODELS)
        g.add("Whisper model", self.model,
              '"auto" picks by where it runs: the GPU gets large-v3 (most accurate), the processor gets small. '
              "Bigger models are more accurate but slower: tiny, base, small, medium, large-v3.")
        self.language = QLineEdit()
        self.language.setPlaceholderText("Auto-detect")
        g.add("Language", self.language, 'A language code such as "en". Empty = auto-detect.')
        self.latency = _SpinBox()
        self.latency.setRange(-1000, 1000)
        self.latency.setSuffix(" ms")
        self.latency.setMaximumWidth(140)
        g.add("Speaker latency offset", self.latency,
              "Leave at 0 unless the first word of a turn lands on the previous speaker (then try 100-200).")
        b.addLayout(g)

    def _build_sessions(self, b) -> None:
        section(b, "Sessions and export")
        g = FormGrid()
        self.resume = _SpinBox()
        self.resume.setRange(0, 24 * 60)
        self.resume.setSuffix(" min")
        self.resume.setMaximumWidth(140)
        g.add("Resume a session within", self.resume,
              "Restarting during the same call continues the same transcript. 0 = always start new.")
        self.threshold = _DoubleSpinBox()
        self.threshold.setRange(0.0, 7.0)
        self.threshold.setSingleStep(0.1)
        self.threshold.setDecimals(2)
        self.threshold.setMaximumWidth(140)
        g.add("Unknown-word threshold", self.threshold,
              'How rare a word must be to be asked about (0 = unknown, 3 = "kayak", 7 = "the").')
        self.wiki_dir = QLineEdit()
        self.wiki_dir.setPlaceholderText("Don't export")
        browse = button("Browse…", "", self._browse_wiki)
        g.add("Export folder", with_button(self.wiki_dir, browse),
              "Finished transcripts are written here after review. A group's own folder wins.")
        b.addLayout(g)

    def _browse_wiki(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Export folder", self.wiki_dir.text())
        if d:
            self.wiki_dir.setText(d)

    # ------------------------------------------------------------------ data
    def _get(self, section_: str, key: str, default=None):
        sec = self._orig.get(section_)
        return sec.get(key, default) if isinstance(sec, dict) else default

    def load(self, cfg: dict) -> None:
        """Fill every field from `cfg` (copied) and the current start-with-Windows state."""
        self._orig = copy.deepcopy(cfg)
        self.cfg = copy.deepcopy(cfg)
        self._autostart_initial = autostart.is_enabled()
        self._loading = True
        try:
            self.display_name.setText(str(self._get("user", "display_name", "Me")))
            self.autostart_cb.setChecked(self._autostart_initial)

            self.client_id.setText(str(self._get("discord", "client_id", "")))
            self.client_secret.setText(str(self._get("discord", "client_secret", "")))
            self.show_secret.setChecked(False)
            self.redirect_uri.setText(str(self._get("discord", "redirect_uri", "http://localhost")))
            self.name_source.clear()
            for key, text in NAME_SOURCES:
                self.name_source.addItem(text, key)
            cur = str(self._get("discord", "name_source", "display_name"))
            idx = self.name_source.findData(cur)
            if idx < 0:
                self.name_source.addItem(cur, cur)
                idx = self.name_source.count() - 1
            self.name_source.setCurrentIndex(idx)
            procs = self._get("discord", "process_names", []) or []
            self.process_names.setText(", ".join(str(p) for p in procs))

            self.mic_device.clear()
            self.mic_device.addItem("Windows default", "")
            for name in input_device_names():
                self.mic_device.addItem(name, name)
            cur = str(self._get("audio", "mic_device", "") or "")
            idx = self.mic_device.findData(cur)
            if idx < 0:   # unplugged device, an index, or part of a name: keep it
                self.mic_device.addItem(f"{cur} (current setting)", cur)
                idx = self.mic_device.count() - 1
            self.mic_device.setCurrentIndex(idx)
            self.record_audio.setChecked(bool(self._get("audio", "record_audio", True)))
            floor = int(float(self._get("audio", "mic_min_level_db", 0) or 0))
            i = self.mic_floor.findData(floor)
            if i < 0:
                self.mic_floor.addItem(f"Below {floor} dB", floor)
                i = self.mic_floor.count() - 1
            self.mic_floor.setCurrentIndex(i)
            self._show_mic_level()
            self.save_audio.setChecked(bool(self._get("audio", "save_audio", False)))
            self.save_audio.setEnabled(self.record_audio.isChecked())

            self.model.setCurrentText(str(self._get("transcription", "model", "auto")))
            i = self.device.findData(str(self._get("transcription", "device", "auto")))
            self.device.setCurrentIndex(max(0, i))
            self.language.setText(str(self._get("transcription", "language", "") or ""))
            self.latency.setValue(int(self._get("attribution", "latency_offset_ms", 0) or 0))

            self.resume.setValue(int(self._get("session", "resume_within_min", 30) or 0))
            self.threshold.setValue(float(self._get("review", "unknown_threshold", 2.0)))
            self.wiki_dir.setText(str(self._get("export", "wiki_raw_dir", "") or ""))
        finally:
            self._loading = False
        self._baseline = self.collect()
        self._update_buttons()

    def collect(self) -> dict:
        """The new settings dict (deep copy of the loaded one with this page's fields set)."""
        cfg = copy.deepcopy(self._orig)

        def sec(name: str) -> dict:
            if not isinstance(cfg.get(name), dict):
                cfg[name] = {}
            return cfg[name]

        sec("user")["display_name"] = self.display_name.text().strip() or "Me"
        d = sec("discord")
        d["client_id"] = self.client_id.text().strip()
        d["client_secret"] = self.client_secret.text().strip()
        d["redirect_uri"] = self.redirect_uri.text().strip()
        d["name_source"] = self.name_source.currentData()
        d["process_names"] = [p.strip() for p in self.process_names.text().split(",") if p.strip()]
        a = sec("audio")
        a["mic_device"] = self.mic_device.currentData() or ""
        a["record_audio"] = self.record_audio.isChecked()
        a["save_audio"] = self.save_audio.isChecked()
        a["mic_min_level_db"] = int(self.mic_floor.currentData() or 0)
        sec("export")["wiki_raw_dir"] = self.wiki_dir.text().strip()
        sec("session")["resume_within_min"] = int(self.resume.value())
        sec("review")["unknown_threshold"] = round(float(self.threshold.value()), 2)
        t = sec("transcription")
        t["model"] = self.model.currentText().strip() or "auto"
        t["device"] = self.device.currentData() or "auto"
        t["language"] = self.language.text().strip()
        sec("attribution")["latency_offset_ms"] = int(self.latency.value())
        return cfg

    def is_dirty(self) -> bool:
        return (self.collect() != self._baseline
                or self.autostart_cb.isChecked() != self._autostart_initial)

    def _update_buttons(self, *_) -> None:
        if getattr(self, "_loading", False) or not hasattr(self, "_baseline"):
            return
        dirty = self.is_dirty()
        self.save_btn.setEnabled(dirty)
        self.revert_btn.setEnabled(dirty)

    def validate(self) -> tuple[str, QWidget] | None:
        """(message, field) for the first invalid field, else None."""
        uri = self.redirect_uri.text().strip()
        if not uri:
            return "Enter a redirect URI (for example http://localhost).", self.redirect_uri
        if not re.match(r"^https?://\S+$", uri):
            return "The redirect URI must start with http:// or https://.", self.redirect_uri
        lang = self.language.text().strip()
        if lang and not _LANG_RE.match(lang):
            return f'"{lang}" is not a language code. Use a code such as "en", or leave it empty.', self.language
        if not [p for p in self.process_names.text().split(",") if p.strip()]:
            return "Enter at least one Discord process name, such as Discord.exe.", self.process_names
        return None

    # ------------------------------------------------------------------ actions
    def save(self) -> bool:
        bad = self.validate()
        if bad:
            msg, field = bad
            self.notice.show_message(msg, kind="error")
            field.setFocus()
            return False
        new_cfg = self.collect()
        try:
            config_mod.save_config(new_cfg)
        except Exception as e:
            self.notice.show_message(f"Could not save config.toml: {e}", kind="error")
            return False
        self.cfg = new_cfg
        problem = ""
        want = self.autostart_cb.isChecked()
        if want != self._autostart_initial:
            try:
                autostart.set_enabled(want)
            except Exception as e:
                problem = f"Settings saved, but 'start with Windows' could not be changed: {e}"
        self.load(new_cfg)           # new baseline (re-reads the autostart state)
        if problem:
            self.notice.show_message(problem, kind="error")
        else:
            self.notice.show_message("Settings saved.", kind="success", timeout_ms=2500)
        self.saved.emit(copy.deepcopy(new_cfg))
        return True

    def revert(self) -> None:
        self.load(self._orig)
        self.notice.clear()
