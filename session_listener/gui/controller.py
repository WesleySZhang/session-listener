"""Bridge between the session engine (background threads) and the Qt UI (main thread).

Rules (keep them!):
  * Engine/RPC/Whisper callbacks run on background threads. They ONLY emit signals here;
    signals are delivered to widgets on the GUI thread (queued automatically).
  * Slow work (model load, engine.start, draining transcription, finalize) runs in a
    worker thread, never on the GUI thread.

Signals
  state_changed(str)     one of STATES (see below)
  line(dict)             {"time": "HH:MM:SS", "label": str, "text": str, "stream": "mic"|"discord",
                          "speakers": [user id | "me" | "?"]}
  log(str)               status/log text (app.py mirrors it into logs/app.log)
  error(str)             something the user must see (show a notification)
  session_finished(str)  session folder path, ready for review
  status(dict)           every second: {"discord": str, "channel": str|None, "people": [str],
                          "backlog": int, "session": str|None, "campaign": str|None,
                          "model": str|None, "resumed": bool,
                          "members": [{"uid", "name", "username", "character", "self"}]}
  characters_changed()   a player's character was set (labels changed)
"""
from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from ..campaign import load_campaign
from ..config import load_config
from .. import session_store as ss
from ..engine import SessionEngine
from ..gpu import choose_whisper
from ..transcriber import WhisperWorker
from ..vocabulary import Vocabulary

LOADING, IDLE, STARTING, RECORDING, FINISHING, ERROR = (
    "loading", "idle", "starting", "recording", "finishing", "error")
STATES = (LOADING, IDLE, STARTING, RECORDING, FINISHING, ERROR)


class Controller(QObject):
    state_changed = Signal(str)
    line = Signal(dict)
    log = Signal(str)
    error = Signal(str)
    session_finished = Signal(str)
    status = Signal(dict)
    characters_changed = Signal()

    def __init__(self, cfg: dict | None = None, parent=None):
        super().__init__(parent)
        self.cfg = cfg or load_config()
        self.state = LOADING
        self.worker: WhisperWorker | None = None
        self.engine: SessionEngine | None = None
        self.model_name: str | None = None
        self._model_setting: str | None = None
        self._busy = threading.Lock()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._emit_status)
        self._timer.start(1000)

    # ------------------------------------------------------------------ helpers
    def _set_state(self, s: str) -> None:
        self.state = s
        self.state_changed.emit(s)

    def _log(self, msg: str) -> None:          # any thread
        self.log.emit(msg)

    def _thread(self, target, name: str) -> None:
        def run():
            try:
                target()
            except Exception as e:  # noqa: BLE001
                self._log(f"{name} failed:\n{traceback.format_exc()}")
                self.error.emit(f"{name} failed: {e}")
        threading.Thread(target=run, name=name, daemon=True).start()

    # ------------------------------------------------------------------ model
    def load_model_async(self) -> None:
        """Load (or reload after a settings change) the Whisper model in the background."""
        if self.state in (STARTING, RECORDING, FINISHING):
            return
        self._set_state(LOADING)

        def work():
            with self._busy:
                setting = (self.cfg["transcription"]["model"], self.cfg["transcription"].get("device", "auto"))
                if self.worker and setting == self._model_setting:
                    self._set_state(IDLE)
                    return
                if self.worker:
                    self.worker.close()
                    self.worker = None
                self._log("Detecting hardware ...")
                choice = choose_whisper(*setting)
                self._log(f"Whisper: {choice.model} on {choice.device} - {choice.reason}")
                self.worker = WhisperWorker(choice, lambda seg: None,
                                            language=self.cfg["transcription"]["language"],
                                            log=self._log, vocabulary=Vocabulary())
                self._model_setting = setting
                self.model_name = f"{choice.model} ({choice.device})"
                self._log("Ready.")
                self._set_state(IDLE)

        def guarded():
            try:
                work()
            except Exception:
                self._set_state(ERROR)
                raise
        self._thread(guarded, "Loading the speech model")

    def apply_config(self, cfg: dict) -> None:
        """New settings (from the settings dialog). Reloads the model if that setting changed."""
        key = lambda c: (c["transcription"]["model"], c["transcription"]["language"],
                         c["transcription"].get("device", "auto"))
        old_model = key(self.cfg)
        self.cfg = cfg
        if key(cfg) != old_model:
            self._model_setting = None          # force reload
            if self.state in (IDLE, ERROR):
                self.load_model_async()
        elif self.worker:
            self.worker.language = cfg["transcription"]["language"] or None

    # ------------------------------------------------------------------ sessions
    def start(self, campaign_slug: str | None, resume: bool | None = None) -> None:
        """resume: True = continue the interrupted session if it's the same call, False = always
        start a new one, None = per config."""
        if self.state != IDLE or not self.worker:
            self.error.emit("Not ready yet - the speech model is still loading." if self.state == LOADING
                            else f"Can't start while {self.state}.")
            return
        self._set_state(STARTING)
        campaign = load_campaign(campaign_slug) if campaign_slug else None

        def on_line(ln):
            eng = self.engine
            t = eng.wall(ln.start).strftime("%H:%M:%S") if eng else ""
            st = eng.store if eng else None
            base = (st.part_t0 - st.part_offset) if st else None     # -> seconds into the session
            times = {"start": round(ln.start - base, 3), "end": round(ln.end - base, 3)} if st else {}
            self.line.emit({"time": t, "label": ln.label, "text": ln.text, "stream": ln.stream, **times,
                            "speakers": list(ln.speakers),
                            # raw words with probabilities: a fix made from the hover card is applied
                            # to everyday words only where the transcriber was unsure
                            "words": [[w.start, w.end, w.text, w.prob] for w in ln.words],
                            **({"faint": True} if getattr(ln, "faint", False) else {})})

        def work():
            with self._busy:
                eng = SessionEngine(self.cfg, on_line, log=self._log, campaign=campaign, worker=self.worker,
                                    resume=resume)
                self.engine = eng
                try:
                    eng.load_model()            # routes the shared worker to this session
                    eng.start()
                except Exception:
                    self.engine = None
                    self._set_state(IDLE)
                    raise
                self._set_state(RECORDING)
        self._thread(work, "Starting the session")

    def stop(self) -> None:
        if self.state != RECORDING or not self.engine:
            return
        self._set_state(FINISHING)
        eng = self.engine

        def work():
            with self._busy:
                try:
                    eng.shutdown()               # flush + drain (may take a while on CPU)
                finally:
                    self.engine = None
                    self._set_state(IDLE)
            if self._model_setting is None:      # model changed in Settings while recording
                self.load_model_async()
            if eng.store and (eng.store.dir / "lines.jsonl").exists():
                self.session_finished.emit(str(eng.store.dir))
            else:
                self._log("Nothing was said - no transcript to review.")
        self._thread(work, "Finishing the session")

    def reload_vocabulary(self) -> None:
        """A vocabulary file was edited: the running session picks it up immediately."""
        eng = self.engine
        if eng and self.state == RECORDING:
            try:
                eng.reload_vocabulary()
            except Exception as e:  # noqa: BLE001
                self._log(f"Could not reload the vocabulary: {e}")

    def set_character(self, campaign_slug: str | None, uid: str | None, username: str,
                      character: str) -> None:
        """Assign a character to a player. While recording that campaign, labels change live;
        otherwise the campaign file is updated (used at the next session / review)."""
        eng = self.engine
        if eng and eng.campaign and eng.campaign.slug == campaign_slug and uid:
            eng.set_character(uid, character)
        else:
            if not campaign_slug:
                raise RuntimeError("Choose a group first - custom names belong to a group.")
            from ..campaign import save_campaign
            c = load_campaign(campaign_slug)
            key = username or uid
            for k in [k for k in c.characters if k in (uid, username, (username or "").lower())]:
                del c.characters[k]
            if character.strip():
                c.characters[key] = character.strip()
            save_campaign(c)
            if eng and eng.campaign and eng.campaign.slug == campaign_slug:
                eng.campaign.characters = dict(c.characters)   # keep the live session in sync
                eng.reload_vocabulary()
        self._log(f"Custom name: {username or uid} = {character.strip() or '(none)'}")
        self.characters_changed.emit()
        self._emit_status()

    def set_campaign(self, campaign_slug: str | None) -> None:
        """Move the session being recorded to another group (picked the wrong one at Start)."""
        eng = self.engine
        if not eng or self.state != RECORDING:
            raise RuntimeError("Not recording.")
        campaign = load_campaign(campaign_slug) if campaign_slug else None
        eng.set_campaign(campaign)
        self._log(f"Session moved to {campaign.name if campaign else 'No group'}.")
        self.characters_changed.emit()
        self._emit_status()

    def refresh_campaign(self, campaign_slug: str) -> None:
        """A group's settings were saved: the session being recorded in it uses them now
        (e.g. its vocabulary is now kept in another file)."""
        eng = self.engine
        if eng and eng.campaign and eng.campaign.slug == campaign_slug:
            eng.campaign = load_campaign(campaign_slug)
            eng.reload_vocabulary()

    def vocab_files(self) -> list:
        """The vocabulary files the session being recorded uses (to notice outside edits)."""
        from ..vocabulary import COMMON_VOCAB_PATH
        eng = self.engine
        if not eng or self.state != RECORDING:
            return []
        return ([eng.campaign.vocab_path] if eng.campaign else []) + [COMMON_VOCAB_PATH]

    def set_session_name(self, name: str | None) -> None:
        """Name the session being recorded (None = back to "Session #n")."""
        eng = self.engine
        if not eng or not eng.store:
            raise RuntimeError("Not recording.")
        eng.store.save_meta(name=(name or "").strip() or None)

    def set_session_numbering(self, number: int | None, numbered: bool) -> None:
        """The recording session's place in the numbering (see library.set_numbering)."""
        eng = self.engine
        if not eng or not eng.store:
            raise RuntimeError("Not recording.")
        eng.store.save_meta(number=number if numbered else None, numbered=bool(numbered))

    def label_for(self, speakers: list[str]) -> str | None:
        """Current label for a line's speakers (None when not recording)."""
        eng = self.engine
        if not eng:
            return None
        try:
            if speakers == ["me"]:
                return eng.me_label()
            return eng.label_for(speakers)
        except Exception:  # noqa: BLE001
            return None

    @property
    def active_campaign_slug(self) -> str | None:
        eng = self.engine
        return eng.campaign.slug if eng and eng.campaign else None

    def shutdown(self) -> None:
        """Blocking - call on quit (after the user confirmed), from a worker thread.
        The status timer keeps running so the UI can show the remaining backlog."""
        eng = self.engine
        if eng:
            try:
                eng.shutdown()
            except Exception:  # noqa: BLE001
                pass
        if self.worker:
            self.worker.close()
            self.worker = None

    # ------------------------------------------------------------------ status
    def _emit_status(self) -> None:
        eng = self.engine
        rpc = eng.rpc if eng else None
        if not eng:
            discord = "-"
        elif rpc is None:
            discord = "not configured"
        elif rpc.fatal_error:
            discord = f"error: {rpc.fatal_error}"
        elif not rpc.connected.is_set():
            discord = "connecting"
        elif not rpc.channel:
            discord = "not in a voice channel"
        else:
            discord = "connected"
        people, members = [], []
        if rpc:
            for uid in list(rpc.names):
                try:
                    people.append(eng.label_one(uid))
                    name, username, character = eng.person(uid)
                    members.append({"uid": uid, "name": name, "username": username,
                                    "character": character, "self": uid == rpc.self_id})
                except Exception:  # noqa: BLE001
                    pass
        self.status.emit({
            "discord": discord,
            "channel": (rpc.channel or {}).get("name") if rpc else None,
            "people": people,
            "backlog": self.worker.backlog if self.worker else 0,
            "session": Path(eng.store.dir).name if eng and eng.store else None,
            "campaign": eng.campaign.name if eng and eng.campaign else None,
            "model": self.model_name,
            "resumed": bool(eng and eng.resumed),
            "session_dir": str(eng.store.dir) if eng and eng.store else None,
            # continued session: time recorded before (the timer goes on from there) and the pause
            "elapsed_before": eng.store.elapsed_before if eng and eng.store else 0.0,
            "pause": (ss.pause_text(*ss.pauses(eng.store.meta)[-1][1:])
                      if eng and eng.resumed and eng.store and ss.pauses(eng.store.meta) else None),
            "members": members,
        })
