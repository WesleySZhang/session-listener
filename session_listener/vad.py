"""Streaming voice activity detection + utterance segmentation at 16 kHz.

Uses the Silero VAD ONNX model bundled with faster-whisper, but keeps its
recurrent state across calls so it can run on a live stream.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

SR = 16000
FRAME = 512          # 32 ms per VAD frame
CONTEXT = 64


class StreamingSilero:
    def __init__(self):
        from faster_whisper.vad import get_vad_model
        self.session = get_vad_model().session
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros(CONTEXT, dtype=np.float32)

    def __call__(self, frames: np.ndarray) -> np.ndarray:
        """frames: float32, length multiple of FRAME. Returns one speech prob per frame."""
        batch = frames.reshape(-1, FRAME)
        ctx = np.empty((len(batch), CONTEXT), dtype=np.float32)
        ctx[0] = self.context
        ctx[1:] = batch[:-1, -CONTEXT:]
        self.context = batch[-1, -CONTEXT:].copy()
        x = np.concatenate([ctx, batch], axis=1)
        probs, self.h, self.c = self.session.run(None, {"input": x, "h": self.h, "c": self.c})
        return np.asarray(probs).reshape(-1)


@dataclass
class Utterance:
    start_idx: int          # sample index on the stream's 16 kHz timeline
    audio: np.ndarray       # float32 mono 16 kHz
    forced_cut: bool = False
    peak: float = 1.0       # highest speech probability in it (clear speech: ~0.95+)


@dataclass
class Segmenter:
    """Turns a continuous 16 kHz stream into speech utterances."""
    start_threshold: float = 0.5
    end_threshold: float = 0.35
    min_silence_ms: int = 550      # silence that ends an utterance
    min_speech_ms: int = 250       # shorter blips are dropped
    pad_ms: int = 200              # audio kept before/after speech
    max_utterance_s: float = 15.0  # force a cut so long monologues still appear live

    _vad: StreamingSilero = field(default_factory=StreamingSilero)
    _buf: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    _buf_start: int = 0            # timeline index of _buf[0]
    _pending: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    _processed: int = 0            # timeline index of next frame to run VAD on
    _speech_start: int | None = None
    _last_speech: int = 0
    _speech_frames: int = 0
    _peak: float = 0.0

    def __post_init__(self):
        self._pad = self.pad_ms * SR // 1000
        self._min_sil = self.min_silence_ms * SR // 1000
        self._min_speech = self.min_speech_ms * SR // 1000
        self._max_len = int(self.max_utterance_s * SR)

    def feed(self, audio: np.ndarray) -> list[Utterance]:
        """Append contiguous 16 kHz float32 audio; return finished utterances."""
        self._buf = np.concatenate([self._buf, audio])
        self._pending = np.concatenate([self._pending, audio])
        n = (len(self._pending) // FRAME) * FRAME
        if n == 0:
            return []
        frames, self._pending = self._pending[:n], self._pending[n:]
        probs = self._vad(frames)
        out: list[Utterance] = []
        for p in probs:
            idx = self._processed
            self._processed += FRAME
            if self._speech_start is None:
                if p >= self.start_threshold:
                    self._speech_start = idx
                    self._last_speech = idx + FRAME
                    self._speech_frames = 1
                    self._peak = float(p)
            else:
                if p >= self.end_threshold:
                    self._last_speech = idx + FRAME
                    self._speech_frames += 1
                    self._peak = max(self._peak, float(p))
                if self._processed - self._last_speech >= self._min_sil:
                    u = self._emit(self._speech_start, self._last_speech)
                    if u:
                        out.append(u)
                    self._speech_start = None
                elif self._processed - self._speech_start >= self._max_len:
                    u = self._emit(self._speech_start, self._processed, forced=True)
                    if u:
                        out.append(u)
                    # continue the same speech run without the leading pad
                    self._speech_start = self._processed
                    self._last_speech = self._processed
                    self._speech_frames = 0
                    self._peak = 0.0
        self._trim()
        return out

    def flush(self) -> list[Utterance]:
        if self._speech_start is None:
            return []
        u = self._emit(self._speech_start, self._last_speech)
        self._speech_start = None
        return [u] if u else []

    def _emit(self, start: int, end: int, forced: bool = False) -> Utterance | None:
        if self._speech_frames * FRAME < self._min_speech and not forced:
            return None
        s = max(start - (0 if forced else self._pad), self._buf_start)
        e = min(end + (0 if forced else self._pad), self._buf_start + len(self._buf))
        audio = self._buf[s - self._buf_start: e - self._buf_start].copy()
        return Utterance(s, audio, forced, self._peak)

    def _trim(self) -> None:
        """Drop buffered audio that can no longer be part of an utterance."""
        keep_from = (self._speech_start if self._speech_start is not None else self._processed) - self._pad
        drop = keep_from - self._buf_start
        if drop > SR:  # trim in >=1 s steps
            self._buf = self._buf[drop:]
            self._buf_start += drop
