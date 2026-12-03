"""One monotonic clock for everything.

On Windows, time.perf_counter() is QueryPerformanceCounter / frequency, i.e. the same
clock WASAPI uses for qpcPosition (reported in 100 ns units). So helper timestamps
can be compared directly with perf_counter() taken in Python.
"""
import time


def now() -> float:
    """Seconds on the shared monotonic clock."""
    return time.perf_counter()


def qpc100ns_to_seconds(v: int) -> float:
    return v / 1e7
