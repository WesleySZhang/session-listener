"""WAV writer that keeps a stream aligned to a session start time.

Process loopback may deliver no packets while Discord is quiet. If we simply
concatenated packets, the timeline would shrink and later speaker attribution
would drift. Instead every chunk is placed at its timestamp and gaps are filled
with silence, so sample N in every file == session_start + N / rate.
"""
from __future__ import annotations

import queue
import threading
import wave
from pathlib import Path

import numpy as np


class AlignedWavWriter:
    def __init__(self, path: Path, sample_rate: int, channels: int, t0: float, gap_tolerance_s: float = 0.03):
        self.path = Path(path)
        self.sample_rate = sample_rate
        self.channels = channels
        self.t0 = t0
        self.tol = int(gap_tolerance_s * sample_rate)
        self.written = 0
        self.gap_frames = 0
        self.dropped_frames = 0
        self._q: queue.Queue = queue.Queue()
        self._wav = wave.open(str(self.path), "wb")
        self._wav.setnchannels(channels)
        self._wav.setsampwidth(2)
        self._wav.setframerate(sample_rate)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def push(self, samples: np.ndarray, t_start: float, flags: int = 0) -> None:
        """Thread-safe; called from capture callbacks."""
        self._q.put((samples, t_start))

    def close(self) -> None:
        self._q.put(None)
        self._thread.join()
        self._wav.close()

    @property
    def duration(self) -> float:
        return self.written / self.sample_rate

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            samples, t_start = item
            expected = round((t_start - self.t0) * self.sample_rate)
            if expected < 0:  # chunk started before the session: trim its head
                samples = samples[-expected:]
                expected = 0
            gap = expected - self.written
            if gap > self.tol:  # chunk is late: fill the hole with silence
                self._wav.writeframes(np.zeros((gap, self.channels), dtype=np.int16).tobytes())
                self.written += gap
                self.gap_frames += gap
            elif -gap > self.tol:  # chunk overlaps what we already wrote: drop its head
                self.dropped_frames += min(-gap, len(samples))
                samples = samples[-gap:]
            if len(samples):
                self._wav.writeframes(np.ascontiguousarray(samples, dtype=np.int16).tobytes())
                self.written += len(samples)

    def pad_to(self, t_end: float) -> None:
        """Pad with silence up to t_end so all files of a session end together."""
        self._q.put((np.zeros((0, self.channels), dtype=np.int16), t_end))


def rms_dbfs(samples: np.ndarray) -> float:
    if samples.size == 0:
        return float("-inf")
    x = samples.astype(np.float64) / 32768.0
    r = float(np.sqrt(np.mean(x * x)))
    return 20 * np.log10(r) if r > 0 else float("-inf")
