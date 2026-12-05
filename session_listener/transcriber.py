"""Live transcription: per-stream timeline + VAD, one shared faster-whisper worker."""
from __future__ import annotations

import os
import queue
import re
import threading
from dataclasses import dataclass, field
from typing import Callable

import av
import numpy as np

from .gpu import WhisperChoice, add_cuda_dll_dirs
from .vad import SR, Segmenter
from .vocabulary import Vocabulary

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


@dataclass
class Word:
    start: float  # shared-clock seconds
    end: float
    text: str
    prob: float


@dataclass
class Segment:
    stream: str          # "mic" | "discord"
    speaker: str         # label (Phase 2: "Me" / "Discord")
    start: float         # shared-clock seconds
    end: float
    text: str
    confidence: float    # exp(avg_logprob), 0..1
    no_speech_prob: float
    words: list[Word] = field(default_factory=list)
    faint: bool = False  # a faint sound the transcriber wasn't sure of: maybe not speech at all


class Resampler16k:
    """Stateful int16 (any rate, any channels) -> float32 mono 16 kHz."""

    def __init__(self, rate: int, channels: int):
        self.rate = rate
        self.layout = "mono" if channels == 1 else "stereo"
        self.channels = channels
        self._r = av.AudioResampler(format="flt", layout="mono", rate=SR)

    def __call__(self, samples: np.ndarray) -> np.ndarray:
        if len(samples) == 0:
            return np.zeros(0, dtype=np.float32)
        arr = np.ascontiguousarray(samples, dtype=np.int16).reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(arr, format="s16", layout=self.layout)
        frame.sample_rate = self.rate
        out = [f.to_ndarray().reshape(-1) for f in self._r.resample(frame)]
        return np.concatenate(out).astype(np.float32) if out else np.zeros(0, dtype=np.float32)


# "Faint": the voice detector never got above FAINT_PEAK and the sound is FAINT_DB quieter than the
# stream's clear speech (utterances reaching CLEAR_SPEECH), and Whisper's words average below
# FAINT_PROB. Such a line may be a click or a breath that Whisper turned into words ("Go ahead,
# <name>."), or a quietly spoken real word ("Please.") - the audio can't tell them apart, so these
# lines are kept and marked (shown dimmed with a Remove link), never dropped.
FAINT_PEAK = 0.85
FAINT_DB = 10.0
CLEAR_SPEECH = 0.95
FAINT_PROB = 0.5


def rms_db(audio: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(np.square(audio))) + 1e-9)) if len(audio) else -120.0


class StreamTranscriber:
    """Receives timestamped chunks of one stream, keeps a gap-free 16 kHz timeline,
    cuts utterances with VAD and submits them to the shared WhisperWorker."""

    def __init__(self, name: str, speaker: str, rate: int, channels: int, t0: float,
                 worker: "WhisperWorker", gap_tolerance_s: float = 0.03, wav_path=None,
                 min_level_db: float | None = None, log=None):
        self.name = name
        self.speaker = speaker
        self.t0 = t0
        self.worker = worker
        # Optional 16 kHz mono recording of exactly what was transcribed (for review playback).
        self._wav = None
        if wav_path:
            import wave
            self._wav = wave.open(str(wav_path), "wb")
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(SR)
        self._resample = Resampler16k(rate, channels)
        self._levels: list[float] = []      # loudness of this stream's clear speech (recent)
        self.min_level_db = min_level_db    # quieter sounds are ignored (None = off)
        self.ignored = 0
        self._log = log
        self._seg = Segmenter()
        self._written = 0
        self._tol = int(gap_tolerance_s * SR)
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name=f"vad-{name}", daemon=True)
        self._thread.start()

    def push(self, samples: np.ndarray, t_start: float, flags: int = 0) -> None:
        self._q.put((samples, t_start))

    def close(self) -> None:
        self._q.put(None)
        self._thread.join()

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                for u in self._seg.flush():
                    self._submit(u)
                if self._wav:
                    self._wav.close()
                return
            samples, t_start = item
            audio = self._resample(samples)
            expected = round((t_start - self.t0) * SR)
            gap = expected - self._written
            if gap > self._tol:
                audio = np.concatenate([np.zeros(gap, dtype=np.float32), audio])
            elif -gap > self._tol:
                audio = audio[-gap:]
            self._written += len(audio)
            if self._wav and len(audio):
                self._wav.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
            for u in self._seg.feed(audio):
                self._submit(u)

    @property
    def normal_level(self) -> float | None:
        """This stream's usual speech loudness in dBFS (None until it has heard some)."""
        return float(np.median(self._levels)) if len(self._levels) >= 5 else None

    def _submit(self, u) -> None:
        level = rms_db(u.audio)
        peak = getattr(u, "peak", 1.0)
        if peak >= CLEAR_SPEECH:
            self._levels = (self._levels + [level])[-50:]
        if self.min_level_db is not None and level < self.min_level_db:
            self.ignored += 1                # quieter than the level set in Settings
            if self._log and self.ignored == 1:
                self._log(f"Ignoring {self.name} sounds quieter than {self.min_level_db:.0f} dB (Settings, Audio).")
            return
        normal = self.normal_level
        faint = normal is not None and peak < FAINT_PEAK and level < normal - FAINT_DB
        self.worker.submit(self, self.t0 + u.start_idx / SR, u.audio, faint=faint)


# Phrases Whisper tends to invent on silence/noise.
_HALLUCINATIONS = {
    "thank you.", "thanks for watching!", "thanks for watching.", "thank you for watching.",
    "you", "bye.", "subtitles by the amara.org community", ".", "",
}


# Whisper's classic YouTube-outro hallucinations on noise. Dropped only when the WHOLE
# segment is such a phrase (someone quoting it mid-sentence is kept).
_OUTRO = re.compile(
    r"(thank you|thanks)( so much| very much)?( (all|guys|everyone))? for watching"
    r"([,.!]* *(and )?(i'll|we'll|i will|we will)? ?see you( all| guys)?( in the next (video|one)| next time)?)?"
    r"|(please )?(like and )?subscribe( to (my|the|our) channel)?"
    r"|subtitles by the amara\.org community",
    re.IGNORECASE)


class WhisperWorker:
    """Single model shared by all streams; transcribes utterances in arrival order."""

    def __init__(self, choice: WhisperChoice, on_segment: Callable[[Segment], None],
                 language: str | None = "en", log: Callable[[str], None] = print,
                 vocabulary: Vocabulary | None = None):
        add_cuda_dll_dirs()
        from faster_whisper import WhisperModel
        self.choice = choice
        # Replaceable at runtime (e.g. Phase 4 adds channel members' names).
        self.vocabulary = vocabulary or Vocabulary()
        self.language = language or None
        self.on_segment = on_segment
        self.log = log
        log(f"Loading Whisper '{choice.model}' on {choice.device} ({choice.compute_type}) ...")
        self.model = WhisperModel(choice.model, device=choice.device, compute_type=choice.compute_type)
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="whisper", daemon=True)
        self._thread.start()

    @property
    def backlog(self) -> int:
        return self._q.qsize()

    def submit(self, stream: StreamTranscriber, t_start: float, audio: np.ndarray, faint: bool = False) -> None:
        self._q.put((stream, t_start, audio, faint))
        if self._q.qsize() > 5:
            self.log(f"warning: transcription backlog {self._q.qsize()} utterances (model too slow?)")

    def drain(self) -> None:
        """Block until every submitted utterance has been transcribed (worker keeps running)."""
        self._q.join()

    def close(self) -> None:
        self._q.put(None)
        self._thread.join()

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                stream, t_start, audio, *rest = item
                try:
                    for seg in self._transcribe(stream, t_start, audio, faint=bool(rest and rest[0])):
                        self.on_segment(seg)
                except Exception as e:  # noqa: BLE001
                    self.log(f"transcription error: {type(e).__name__}: {e}")
            finally:
                self._q.task_done()   # every get() is matched, so drain() can never hang

    def _transcribe(self, stream: StreamTranscriber, t_start: float, audio: np.ndarray,
                    faint: bool = False) -> list[Segment]:
        vocab = self.vocabulary
        segments, _info = self.model.transcribe(
            audio, language=self.language, beam_size=5, word_timestamps=True,
            vad_filter=False, condition_on_previous_text=False, hotwords=vocab.hotwords,
        )
        out = []
        for s in segments:
            # Raw text is stored; vocabulary replacements are applied once, at display/finalize
            # time (applying them here AND at finalize would double them: "sam" -> "Sam Lee Lee").
            raw_text = s.text.strip()
            if s.no_speech_prob > 0.6 and s.avg_logprob < -0.8:
                continue
            if s.compression_ratio > 2.4:
                continue
            if _OUTRO.fullmatch(raw_text.strip(" .!?,")):
                continue
            if raw_text.lower() in _HALLUCINATIONS and (s.end - s.start) < 2.0 and s.avg_logprob < -0.5:
                continue
            words = [Word(t_start + w.start, t_start + w.end, w.word, w.probability)
                     for w in (s.words or [])]
            sure = sum(w.prob for w in words) / len(words) if words else float(np.exp(s.avg_logprob))
            out.append(Segment(
                stream=stream.name, speaker=stream.speaker,
                start=t_start + s.start, end=t_start + s.end, text=raw_text,
                confidence=float(np.exp(s.avg_logprob)), no_speech_prob=float(s.no_speech_prob), words=words,
                faint=bool(faint and sure < FAINT_PROB),
            ))
        return out
