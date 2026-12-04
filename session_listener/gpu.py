"""Hardware detection and Whisper model selection.

Picks CUDA only if a model can actually load AND run on the GPU (e.g. new GPU
generations can be detected but still fail at kernel launch). Otherwise falls
back to CPU with a smaller model.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

_DLL_DIRS_ADDED: set[str] = set()


def add_cuda_dll_dirs() -> None:
    """Make the CUDA/cuDNN DLLs visible to CTranslate2: downloaded GPU support (gpu_runtime), or
    the nvidia-* wheels of this Python environment. Safe to call again (after a download)."""
    if sys.platform != "win32":
        return
    from . import gpu_runtime
    bases = [Path(p) / "nvidia" for p in sys.path if p and (Path(p) / "nvidia").is_dir()]
    if hasattr(sys, "_MEIPASS"):
        bases.append(Path(sys._MEIPASS) / "nvidia")
    if gpu_runtime.dll_base():
        bases.append(gpu_runtime.dll_base())
    for base in bases:
        for bin_dir in base.glob("*/bin"):
            if str(bin_dir) in _DLL_DIRS_ADDED:
                continue
            _DLL_DIRS_ADDED.add(str(bin_dir))
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


@dataclass
class WhisperChoice:
    model: str
    device: str        # "cuda" | "cpu"
    compute_type: str  # "float16" | "int8_float16" | "int8"
    reason: str


GPU_MODEL = "large-v3"
CPU_MODEL = "small"


DEVICES = ("auto", "gpu", "cpu")


def nvidia_gpus() -> int:
    """NVIDIA graphics cards the speech engine can see (works before GPU support is downloaded).
    AMD and Intel cards aren't usable by it: 0."""
    return _cuda_device_count()


def _cuda_device_count() -> int:
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count()
    except Exception:
        return 0


def _cuda_smoke_test() -> str | None:
    """Return None if a tiny model runs on CUDA, else an error string."""
    try:
        import numpy as np
        from faster_whisper import WhisperModel
        m = WhisperModel("tiny", device="cuda", compute_type="float16")
        segs, _ = m.transcribe(np.zeros(16000, dtype=np.float32), language="en")
        list(segs)
        del m
        return None
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def choose_whisper(model_setting: str = "auto", device_setting: str = "auto") -> WhisperChoice:
    """device_setting: "auto" (the NVIDIA GPU when it can be used, else the CPU), "gpu" or "cpu".
    It never fails: without a usable GPU it runs on the CPU and says why."""
    from . import gpu_runtime

    def cpu(reason):
        model = CPU_MODEL if model_setting in ("", "auto") else model_setting
        return WhisperChoice(model, "cpu", "int8", reason)

    if device_setting == "cpu":
        return cpu("CPU chosen in Settings")
    n = _cuda_device_count()
    if n == 0:
        return cpu("no NVIDIA graphics card found")
    if not gpu_runtime.available():
        return cpu("GPU support isn't downloaded (Settings, Transcription)")
    add_cuda_dll_dirs()
    cuda_err = _cuda_smoke_test()
    if cuda_err is None:
        model = GPU_MODEL if model_setting in ("", "auto") else model_setting
        return WhisperChoice(model, "cuda", "float16", f"CUDA OK ({n} device(s))")
    return cpu(f"the GPU didn't work: {cuda_err}")
