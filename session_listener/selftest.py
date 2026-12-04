"""Checks that a built (installed) app has everything it needs:  SessionListener.exe --selftest

Writes a report to selftest.txt in the data folder (the windowed exe has no console) and
exits 0 when everything works. Used by the release build before an installer is made.
Set SESSION_LISTENER_HOME to a temporary folder so no real settings or sessions are touched.
"""
from __future__ import annotations

import sys
import traceback


def run(load_model: bool = True) -> int:
    from .paths import DATA
    lines: list[str] = []
    ok = True

    def step(name, fn):
        nonlocal ok
        try:
            detail = fn()
            lines.append(f"PASS {name}" + (f"  ({detail})" if detail else ""))
        except Exception:  # noqa: BLE001
            ok = False
            lines.append(f"FAIL {name}\n{traceback.format_exc()}")

    def config():
        from .config import EXAMPLE_PATH, load_config
        cfg = load_config()
        assert EXAMPLE_PATH.exists(), EXAMPLE_PATH
        return f"model={cfg['transcription']['model']}"

    def helper():
        from .loopback import HELPER_CANDIDATES
        found = [p for p in HELPER_CANDIDATES if p.exists()]
        assert found, HELPER_CANDIDATES
        return str(found[0])

    def wordfreq():
        from wordfreq import zipf_frequency
        z = zipf_frequency("the", "en")
        assert z > 6, z
        return f"zipf(the)={z}"

    def audio():
        import sounddevice as sd
        return f"{len(sd.query_hostapis())} host APIs"

    def qt():
        from PySide6.QtNetwork import QLocalServer  # noqa: F401  (single instance)
        from PySide6.QtWidgets import QApplication  # noqa: F401
        return ""

    def whisper():
        import numpy as np
        from faster_whisper import WhisperModel
        from .gpu import add_cuda_dll_dirs
        add_cuda_dll_dirs()
        m = WhisperModel("tiny", device="cpu", compute_type="int8")
        segs, _info = m.transcribe(np.zeros(16000, dtype=np.float32), vad_filter=True)
        list(segs)
        return "tiny model + VAD ran on CPU"

    def gpu():
        import ctranslate2
        from .gpu import add_cuda_dll_dirs
        add_cuda_dll_dirs()
        return f"{ctranslate2.get_cuda_device_count()} CUDA device(s)"

    def gpu_model():
        import numpy as np
        import ctranslate2
        from faster_whisper import WhisperModel
        from .gpu import add_cuda_dll_dirs
        add_cuda_dll_dirs()
        if ctranslate2.get_cuda_device_count() == 0:
            return "no NVIDIA GPU here: skipped"
        m = WhisperModel("tiny", device="cuda", compute_type="float16")
        list(m.transcribe(np.zeros(16000, dtype=np.float32))[0])
        return "tiny model ran on the GPU"

    def gpu_bundled():
        from . import gpu_runtime
        return gpu_runtime.downloaded()          # GPU support downloaded into this data folder

    step("config", config)
    step("capture helper", helper)
    step("word frequencies", wordfreq)
    step("audio", audio)
    step("Qt", qt)
    step("CUDA libraries load", gpu)
    if load_model:
        step("speech model", whisper)
        if gpu_bundled():
            step("speech model on GPU", gpu_model)
    lines.append("OK" if ok else "FAILED")
    report = "\n".join(lines) + "\n"
    try:
        (DATA / "selftest.txt").write_text(report, "utf-8")
    except OSError:
        pass
    if sys.stdout is not None:
        try:
            sys.stdout.write(report)
        except Exception:  # noqa: BLE001
            pass
    return 0 if ok else 1
