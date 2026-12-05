"""A recording session: capture -> VAD -> Whisper -> speaker attribution -> session files."""
from __future__ import annotations

import shutil
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from .attribution import UNATTRIBUTED, Line, SpeakerTimeline, attribute
from .campaign import Campaign
from .clock import now
from .discord_process import find_discord_root_pid
from .gpu import WhisperChoice, choose_whisper
from .loopback import ProcessLoopbackCapture
from .mic import MicCapture
from .rpc import DiscordRPC, RPCError, SpeakingEvent
from .session_store import LOGS_DIR, SessionStore, find_resumable
from .transcriber import Segment, StreamTranscriber, WhisperWorker
from .vocabulary import load_vocabulary

from .paths import SOURCE_ROOT as ROOT  # noqa: E402


class SessionEngine:
    def __init__(self, cfg: dict, on_line: Callable[[Line], None] = lambda ln: None,
                 log: Callable[[str], None] = print, whisper: WhisperChoice | None = None,
                 campaign: Campaign | None = None, use_rpc: bool = True,
                 worker: WhisperWorker | None = None, resume: bool | None = None):
        """worker: a preloaded WhisperWorker shared across sessions (the GUI keeps one warm);
        the engine then drains it at shutdown instead of closing it.
        resume: continue the previous session if it was the same call (None = per config)."""
        self.cfg = cfg
        self.on_line = on_line
        self.log = log
        self.campaign = campaign
        self.use_rpc = use_rpc
        self._choice = whisper
        self.worker: WhisperWorker | None = worker
        self._own_worker = worker is None
        self.resume = resume
        self.resumed = False
        self.loop: ProcessLoopbackCapture | None = None
        self.mic: MicCapture | None = None
        self.rpc: DiscordRPC | None = None
        self.streams: list[StreamTranscriber] = []
        self.store: SessionStore | None = None
        self.timeline = SpeakerTimeline(cfg["attribution"]["latency_offset_ms"] / 1000)
        self.base_vocab = load_vocabulary(campaign.vocab_path if campaign else None)
        self._known: dict[str, tuple[str, str]] = {}   # uid -> (name, username), kept all session
        self._warned = 0.0
        self.t0 = 0.0
        self.wall0 = 0.0
        self.running = False

    # ------------------------------------------------ labels
    def person(self, uid: str) -> tuple[str, str, str | None]:
        """(player name, @username, character) for a Discord user id."""
        rpc = self.rpc
        if rpc and uid in rpc.names:
            username = rpc.usernames.get(uid, "")
            if uid == rpc.self_id:
                name = self.cfg["user"]["display_name"] or rpc.name_for(uid)
            else:
                name = rpc.name_for(uid)
            self._known[uid] = (name, username)
        elif uid in self._known:
            # Left the channel (or you hung up) before their last words were transcribed.
            name, username = self._known[uid]
        else:
            username = rpc.usernames.get(uid, "") if rpc else ""
            if rpc and uid == rpc.self_id:
                name = self.cfg["user"]["display_name"] or rpc.name_for(uid)
            else:
                name = rpc.name_for(uid) if rpc else f"user-{uid[-4:]}"
        character = self.campaign.character_for(uid, username) if self.campaign else None
        return name, username, character

    def label_one(self, uid: str) -> str:
        if uid == UNATTRIBUTED:
            return "Discord"
        name, _, character = self.person(uid)
        return f"{character} ({name})" if character else name

    def label_for(self, uids: list[str]) -> str:
        return " + ".join(self.label_one(u) for u in uids)

    def me_label(self) -> str:
        if self.rpc and self.rpc.self_id:
            return self.label_one(self.rpc.self_id)
        return self.cfg["user"]["display_name"] or "Me"

    def wall(self, t: float) -> datetime:
        return datetime.fromtimestamp(self.wall0 + (t - self.t0))

    # ------------------------------------------------ lifecycle
    def load_model(self) -> None:
        """Slow (model download/load); call once before start()."""
        if self.worker:
            if not self._own_worker:      # shared worker: route its output to this session
                self._choice = self._choice or self.worker.choice
                self.worker.on_segment = self._on_segment
                self.worker.vocabulary = self.base_vocab
            return
        if self._choice is None:
            self.log("Detecting hardware ...")
            self._choice = choose_whisper(self.cfg["transcription"]["model"], self.cfg["transcription"].get("device", "auto"))
            self.log(f"Whisper: {self._choice.model} on {self._choice.device} - {self._choice.reason}")
        v = self.base_vocab
        if v.words or v.replacements:
            self.log(f"Vocabulary: {len(v.words)} hint words, {len(v.replacements)} replacements")
        self.worker = WhisperWorker(self._choice, self._on_segment,
                                    language=self.cfg["transcription"]["language"], log=self.log,
                                    vocabulary=v)

    def start(self) -> None:
        self.load_model()
        names = tuple(n.lower() for n in self.cfg["discord"]["process_names"])
        pid = find_discord_root_pid(names)
        if pid is None:
            raise RuntimeError("Discord is not running")

        self.mic = MicCapture(self._on_mic, device=self.cfg["audio"]["mic_device"] or None)

        # Discord first: the voice channel tells us whether this is the same call as before.
        self._start_rpc()
        channel_id = self._wait_for_channel(4.0)

        self.t0 = now()
        self.wall0 = time.time()
        slug = self.campaign.slug if self.campaign else None
        within = float(self.cfg.get("session", {}).get("resume_within_min", 30)) * 60
        prev = None
        if self.resume is not False and within > 0:
            prev = find_resumable(slug, channel_id, within)
        if prev:
            d = prev
            self.resumed = True
        else:
            d = LOGS_DIR / f"session_{datetime.now():%Y-%m-%d_%H-%M-%S}{'_' + slug if slug else ''}"
        self.store = SessionStore(d)
        before = dict(self.store.meta)
        self.store.begin_part(self.t0, self.wall0, campaign_slug=slug,
                              campaign=self.campaign.name if self.campaign else None,
                              model=self._choice.model, device=self._choice.device,
                              **({"channel_id": channel_id} if channel_id else {}))

        me = self.cfg["user"]["display_name"] or "Me"
        rec = bool(self.cfg["audio"].get("record_audio", True))   # off: no audio written, only text
        floor = float(self.cfg["audio"].get("mic_min_level_db", 0) or 0)
        self.mic_stream = StreamTranscriber("mic", me, self.mic.sample_rate, 1, self.t0, self.worker,
                                            wav_path=self.store.audio_path("mic") if rec else None,
                                            min_level_db=floor if floor < 0 else None, log=self.log)
        self.discord_stream = StreamTranscriber("discord", "Discord", 48000, 2, self.t0, self.worker,
                                                wav_path=self.store.audio_path("discord") if rec else None)
        self.streams = [self.mic_stream, self.discord_stream]

        self.loop = ProcessLoopbackCapture(pid, self.discord_stream.push, log=self.log)
        self.loop.start()
        self.mic.start()
        if not self.loop.started.wait(10) or self.loop.error:
            err = self.loop.error
            self.stop()
            if self.rpc:
                self.rpc.stop()
                self.rpc = None
            if self.resumed:   # undo the part we just added; the earlier recording stays as it was
                for s in ("mic", "discord"):
                    self.store.audio_path(s).unlink(missing_ok=True)
                self.store.meta = before
                self.store.save_meta()
            else:              # nothing recorded: don't leave an "unreviewed" session
                shutil.rmtree(d, ignore_errors=True)
            self.store = None
            raise RuntimeError(f"Discord capture failed: {err}")
        self.running = True
        how = "Continuing session" if self.resumed else "Recording to"
        self.log(f"{how} {d.name}  (Discord PID {pid}, mic '{self.mic.device_name}')")

    def _wait_for_channel(self, timeout: float) -> str | None:
        if not self.rpc:
            return None
        end = time.time() + timeout
        while time.time() < end and not self.rpc.fatal_error:
            ch = self.rpc.channel
            if ch:
                return str(ch.get("id"))
            time.sleep(0.1)
        return None

    def _start_rpc(self) -> None:
        d = self.cfg["discord"]
        if not self.use_rpc or not d.get("client_id"):
            self.log("Discord RPC not configured - other speakers will be labelled 'Discord'")
            return
        try:
            self.rpc = DiscordRPC(d["client_id"], d["client_secret"], d["redirect_uri"],
                                  on_speaking=self._on_speaking, on_channel=self._on_channel,
                                  on_status=lambda m: self.log(f"[discord] {m}"),
                                  name_source=d.get("name_source", "display_name"))
            self.rpc.start()
        except RPCError as e:
            self.log(f"[discord] {e} - continuing without speaker names")
            self.rpc = None

    def stop(self) -> None:
        """Stop capturing. Pending transcriptions still finish (see shutdown)."""
        self.running = False
        if self.mic:
            self.mic.stop()
        if self.loop:
            self.loop.stop()
        for s in self.streams:
            s.close()   # flushes the last utterance into the worker
        mic = getattr(self, "mic_stream", None)
        if self.store and mic is not None and mic.normal_level is not None:
            self.store.save_meta(mic_level_db=round(mic.normal_level, 1))   # shown in Settings, Audio
        self.streams = []

    def shutdown(self) -> None:
        """Stop, wait for pending transcriptions, disconnect from Discord."""
        self.stop()
        if self.worker:
            if self._own_worker:
                self.worker.close()
                self.worker = None
            else:
                self.worker.drain()   # shared worker keeps running for the next session
        if self.rpc:
            self.rpc.stop()
        if self.store:
            self.store.save_meta(wall_end=time.time())

    # ------------------------------------------------ callbacks
    def _on_mic(self, samples, t, flags):
        self.mic_stream.push(samples, t, flags)

    def _on_speaking(self, e: SpeakingEvent) -> None:
        if e.is_self:
            return  # your voice is not in the Discord stream; your mic covers you
        self.timeline.event(e.user_id, e.kind, e.t)
        if self.store:
            self.store.append_speaking(e.user_id, e.kind, e.t)
            self._note_participant(e.user_id)

    def _on_channel(self, channel: dict | None) -> None:
        if not self.rpc or not self.worker:
            return
        names = []
        for uid in list(self.rpc.names):
            name, _, character = self.person(uid)
            names += [character, name] if character else [name]
            self._note_participant(uid)
        if self.campaign:
            names += list(self.campaign.characters.values())
        if self.store and channel and channel.get("id") and not self.store.meta.get("channel_id"):
            self.store.save_meta(channel_id=str(channel["id"]))
        # Channel members' names and characters become hint words.
        self.worker.vocabulary = self.base_vocab.with_names(names)

    def reload_vocabulary(self) -> None:
        """Vocabulary files were edited during the session: use them from the next line on."""
        self.base_vocab = load_vocabulary(self.campaign.vocab_path if self.campaign else None)
        if self.rpc and self.worker and self.rpc.channel:
            self._on_channel(self.rpc.channel)      # re-adds channel names as hint words
        elif self.worker:
            self.worker.vocabulary = self.base_vocab

    def set_campaign(self, campaign: Campaign | None) -> None:
        """Move the session being recorded to another group (or none): from now on labels,
        custom names and hint words come from it, and the whole session belongs to it (its
        lines are relabelled from the group when read or exported)."""
        self.campaign = campaign
        if self.store:
            from .campaign import campaign_meta
            self.store.save_meta(**campaign_meta(self.store.meta, campaign))
        self.reload_vocabulary()

    def set_character(self, uid: str, character: str) -> None:
        """Map a player (Discord user) to a character in this session's campaign, live.
        Saved by @username (stable across sessions); "" removes the mapping."""
        if not self.campaign:
            raise RuntimeError("No group selected - custom names belong to a group")
        from .campaign import save_campaign
        _, username, _ = self.person(uid)
        key = username or uid
        chars = self.campaign.characters
        for k in [k for k in chars if k in (uid, username, (username or "").lower())]:
            del chars[k]
        if character.strip():
            chars[key] = character.strip()
        save_campaign(self.campaign)
        if self.store and uid in self.store.meta.get("participants", {}):
            name, username, ch = self.person(uid)
            info = {"name": name, "username": username}
            if ch:
                info["character"] = ch
            self.store.add_participant(uid, info)
        self.reload_vocabulary()      # character names are hint words

    def _note_participant(self, uid: str) -> None:
        if self.store and self.rpc and uid == self.rpc.self_id and self.store.meta.get("self_id") != uid:
            self.store.save_meta(self_id=uid)
        if not self.store or uid in self.store.meta.get("participants", {}):
            return
        name, username, character = self.person(uid)
        info = {"name": name, "username": username}
        if character:
            info["character"] = character
        self.store.add_participant(uid, info)

    def _on_segment(self, seg: Segment) -> None:
        if seg.stream == "mic" and self.rpc and self.rpc.self_id:
            self._note_participant(self.rpc.self_id)
        rpc = self.rpc
        live = bool(rpc and rpc.connected.is_set() and rpc.channel)   # speaking events are flowing
        # With Discord RPC set up, audio nobody's speaking light explains is app sound
        # (join/leave chimes, soundboard, streams, noise) - only people's speech is kept.
        # Without RPC (not configured / failed to authorize) everything is "Discord".
        named_only = bool(rpc and not rpc.fatal_error)
        for line in attribute(seg, self.timeline, self.label_for, self.me_label(), require_voice=live):
            if named_only and line.speakers == [UNATTRIBUTED]:
                if not live and time.time() - self._warned > 60:
                    self._warned = time.time()
                    self.log("[discord] not connected to a voice channel via RPC - "
                             "other people's speech is skipped until it reconnects")
                continue
            if self.store:
                self.store.append_line(line)   # raw Whisper text; replacements applied at review
            vocab = self.worker.vocabulary if self.worker else self.base_vocab
            self.on_line(replace(line, text=vocab.apply(line.text, line.words)))
