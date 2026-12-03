"""Microphone capture (sounddevice / PortAudio) with timestamps on the shared clock."""
from __future__ import annotations

from typing import Callable

import numpy as np
import sounddevice as sd

from .clock import now

ChunkCallback = Callable[[np.ndarray, float, int], None]


def list_input_devices() -> list[tuple[int, str, str, int]]:
    """(index, name, host API, default samplerate) for every input device."""
    hostapis = sd.query_hostapis()
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            out.append((i, d["name"], hostapis[d["hostapi"]]["name"], int(d["default_samplerate"])))
    return out


def resolve_device(spec: str | int | None) -> int | None:
    """'' / None -> system default; int -> index; str -> first input device whose name contains it.

    Prefers the WASAPI variant of a device when several host APIs expose it.
    """
    if spec in (None, "", "default"):
        return None
    if isinstance(spec, int) or (isinstance(spec, str) and spec.isdigit()):
        return int(spec)
    matches = [d for d in list_input_devices() if spec.lower() in d[1].lower()]
    if not matches:
        raise ValueError(f"No input device matching {spec!r}. Pick one in Settings → Audio.")
    matches.sort(key=lambda d: 0 if "WASAPI" in d[2] else 1)
    return matches[0][0]


class MicCapture:
    """Mono int16 mic capture. on_chunk(samples[int16,(frames,1)], start_time, flags=0)."""

    def __init__(self, on_chunk: ChunkCallback, device: str | int | None = None, blocksize_ms: int = 20):
        self.on_chunk = on_chunk
        self.device = resolve_device(device)
        info = sd.query_devices(self.device, kind="input")
        self.device_name = info["name"]
        self.sample_rate = int(info["default_samplerate"])
        self.channels = 1
        self.blocksize = int(self.sample_rate * blocksize_ms / 1000)
        self.stream: sd.InputStream | None = None
        self.overflows = 0
        self.reanchors = 0
        self._anchor: float | None = None
        self._frames = 0

    def _callback(self, indata, frames, time_info, status):
        # Wall-clock estimate of this block's first sample.
        latency = (self.stream.latency if self.stream else 0.0) or 0.0
        measured = now() - frames / self.sample_rate - latency
        # Timestamps follow the sample count from one anchor, so callback jitter doesn't
        # move them. Re-anchor only after an overflow or real drift (> 150 ms).
        if self._anchor is None or status.input_overflow or \
                abs(measured - (self._anchor + self._frames / self.sample_rate)) > 0.15:
            self._anchor = measured - self._frames / self.sample_rate
            self.reanchors += 1
        if status.input_overflow:
            self.overflows += 1
        t_start = self._anchor + self._frames / self.sample_rate
        self._frames += frames
        self.on_chunk(indata.copy(), t_start, 0)

    def start(self) -> None:
        self.stream = sd.InputStream(
            device=self.device, channels=1, samplerate=self.sample_rate, dtype="int16",
            blocksize=self.blocksize, callback=self._callback,
        )
        self.stream.start()

    def stop(self) -> None:
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None
