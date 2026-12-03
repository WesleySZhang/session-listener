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

_DLL_DIRS_ADDED = False


def add_cuda_dll_dirs() -> None:
    """Make the pip-installed CUDA/cuDNN DLLs (nvidia-* wheels) visible to CTranslate2."""
    global _DLL_DIRS_ADDED
    if _DLL_DIRS_ADDED or sys.platform != "win32":
        return
    _DLL_DIRS_ADDED = True
    bases = [Path(p) / "nvidia" for p in sys.path if p and (Path(p) / "nvidia").is_dir()]
    if hasattr(sys, "_MEIPASS"):
        bases.append(Path(sys._MEIPASS) / "nvidia")
    for base in bases:
        for bin_dir in base.glob("*/bin"):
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


def choose_whisper(model_setting: str = "auto") -> WhisperChoice:
    add_cuda_dll_dirs()
    n = _cuda_device_count()
    cuda_err = _cuda_smoke_test() if n > 0 else "no CUDA device found"
    if cuda_err is None:
        model = GPU_MODEL if model_setting in ("", "auto") else model_setting
        return WhisperChoice(model, "cuda", "float16", f"CUDA OK ({n} device(s))")
    model = CPU_MODEL if model_setting in ("", "auto") else model_setting
    return WhisperChoice(model, "cpu", "int8", f"CPU fallback ({cuda_err})")
