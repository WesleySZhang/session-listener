"""Discord-only audio via the C# process-loopback helper (bin/DiscordAudioCapture.exe)."""
from __future__ import annotations

import collections
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

import numpy as np

from .clock import now, qpc100ns_to_seconds

from .paths import RESOURCES, SOURCE_ROOT

ROOT = SOURCE_ROOT
HELPER_CANDIDATES = [
    RESOURCES / "bin" / "DiscordAudioCapture.exe",       # from source: bin/; installed: in the app
    SOURCE_ROOT / "bin" / "DiscordAudioCapture.exe",
]

STREAM_HEADER = struct.Struct("<4sIHHqI")  # 24 bytes
PACKET_HEADER = struct.Struct("<4sIIIqq")  # 32 bytes

FLAG_SILENT = 1
FLAG_DISCONTINUITY = 2
FLAG_TIMESTAMP_ERROR = 4

# on_chunk(samples[int16, (frames, channels)], start_time_seconds, flags)
ChunkCallback = Callable[[np.ndarray, float, int], None]


def find_helper() -> Path:
    for p in HELPER_CANDIDATES:
        if p.exists():
            return p
    raise FileNotFoundError(
        "DiscordAudioCapture.exe not found. Build it with:  powershell -File scripts\\build_helper.ps1"
    )


class ProcessLoopbackCapture:
    """Runs the helper for one PID and delivers timestamped PCM chunks."""

    def __init__(self, pid: int, on_chunk: ChunkCallback, *, exclude: bool = False,
                 sample_rate: int = 48000, channels: int = 2, log: Callable[[str], None] = print):
        self.pid = pid
        self.on_chunk = on_chunk
        self.exclude = exclude
        self.requested_rate = sample_rate
        self.requested_channels = channels
        self.log = log
        self.sample_rate = sample_rate
        self.channels = channels
        self.proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._stderr: threading.Thread | None = None
        self.packets = 0
        self.frames = 0
        self.silent_packets = 0
        self.max_clock_skew = 0.0  # max |qpcNow - qpcPosition| seen (helper read delay)
        self.pipe_latencies: collections.deque[float] = collections.deque(maxlen=2000)
        self.error: str | None = None
        self.started = threading.Event()

    def start(self) -> None:
        exe = find_helper()
        args = [str(exe), "--pid", str(self.pid), "--rate", str(self.requested_rate),
                "--channels", str(self.requested_channels)]
        if self.exclude:
            args.append("--exclude")
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._stderr = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr.start()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def stop(self, timeout: float = 3.0) -> None:
        if not self.proc:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.write(b"q")
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        if self._reader:
            self._reader.join(timeout=timeout)

    # ------------------------------------------------------------------ internals

    def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode(errors="replace").rstrip()
            if "ERROR" in line:
                self.error = line
            self.log(line)

    def _read_exact(self, n: int) -> bytes | None:
        assert self.proc and self.proc.stdout
        buf = bytearray()
        while len(buf) < n:
            chunk = self.proc.stdout.read(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return bytes(buf)

    def _read_loop(self) -> None:
        hdr = self._read_exact(STREAM_HEADER.size)
        if hdr is None:
            self.started.set()
            return
        magic, rate, channels, bits, _qpc_freq, _ = STREAM_HEADER.unpack(hdr)
        if magic != b"SLH1" or bits != 16:
            self.error = f"bad stream header {magic!r} bits={bits}"
            self.started.set()
            return
        self.sample_rate, self.channels = rate, channels
        self.started.set()
        bytes_per_frame = channels * 2

        while True:
            ph = self._read_exact(PACKET_HEADER.size)
            if ph is None:
                break
            magic, frames, flags, _, qpc_pos, qpc_now = PACKET_HEADER.unpack(ph)
            if magic != b"SPKT":
                self.error = "lost sync with helper stream"
                break
            payload = self._read_exact(frames * bytes_per_frame) if frames else b""
            if payload is None:
                break
            duration = frames / rate
            if qpc_pos and not (flags & FLAG_TIMESTAMP_ERROR):
                t_start = qpc100ns_to_seconds(qpc_pos)
                skew = qpc100ns_to_seconds(qpc_now) - t_start
                self.max_clock_skew = max(self.max_clock_skew, abs(skew))
            else:
                t_start = qpc100ns_to_seconds(qpc_now) - duration
            # Python clock minus helper's read time: pipe latency, should be small and positive.
            # Large or negative values would mean the clocks differ.
            self.pipe_latencies.append(now() - qpc100ns_to_seconds(qpc_now))
            samples = np.frombuffer(payload, dtype=np.int16).reshape(-1, channels)
            self.packets += 1
            self.frames += frames
            if flags & FLAG_SILENT:
                self.silent_packets += 1
            self.on_chunk(samples, t_start, flags)
