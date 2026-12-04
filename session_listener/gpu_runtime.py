"""GPU support, downloaded on request: NVIDIA's CUDA libraries (cuBLAS, cuDNN, NVRTC) for the
speech engine, so one app runs everywhere and only NVIDIA PCs fetch the ~1.3 GB they need.

The libraries come from NVIDIA's official wheels on PyPI (pinned versions, each checked against
its SHA-256), and only their DLLs are kept, in <data>\\gpu\\nvidia\\<package>\\bin (the layout
gpu.add_cuda_dll_dirs looks for). Run from source, the .venv's nvidia packages are used instead.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .paths import DATA

GPU_DIR = DATA / "gpu"


@dataclass(frozen=True)
class Wheel:
    name: str
    version: str
    url: str
    size: int
    sha256: str


# Versions the speech engine (CTranslate2 4.x) is built and tested with.
WHEELS = (
    Wheel("nvidia-cublas-cu12", "12.9.2.10",
          "https://files.pythonhosted.org/packages/20/e2/fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
          "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl",
          553162896, "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661"),
    Wheel("nvidia-cuda-nvrtc-cu12", "12.9.86",
          "https://files.pythonhosted.org/packages/52/de/823919be3b9d0ccbf1f784035423c5f18f4267fb0123558d58b813c6ec86/"
          "nvidia_cuda_nvrtc_cu12-12.9.86-py3-none-win_amd64.whl",
          76408187, "72972ebdcf504d69462d3bcd67e7b81edd25d0fb85a2c46d3ea3517666636349"),
    Wheel("nvidia-cudnn-cu12", "9.29.0.40",
          "https://files.pythonhosted.org/packages/3e/fe/ed733d2337cdde5af83f6520778c90d5fe6bd5e5cbca16e368e8392ae5f8/"
          "nvidia_cudnn_cu12-9.29.0.40-py3-none-win_amd64.whl",
          698319054, "69e3b98a4307d9981cdb9503e252a9c7d1d760ded838b5728db98b714ba97088"),
)
DOWNLOAD_BYTES = sum(w.size for w in WHEELS)
MARKER = "installed.json"


class Cancelled(Exception):
    pass


def _expected() -> dict:
    return {w.name: w.version for w in WHEELS}


def downloaded() -> bool:
    """GPU support has been downloaded (and is complete, for these versions)."""
    try:
        return json.loads((GPU_DIR / MARKER).read_text("utf-8")) == _expected()
    except (OSError, ValueError):
        return False


def env_libraries() -> bool:
    """The CUDA libraries come with this Python environment (run from source with requirements.txt)."""
    return any((Path(p) / "nvidia").is_dir() for p in sys.path if p and not getattr(sys, "frozen", False))


def available() -> bool:
    return downloaded() or env_libraries()


def dll_base() -> Path | None:
    return GPU_DIR / "nvidia" if downloaded() else None


def size_text(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def download(progress: Callable[[int, int], None] = lambda done, total: None,
             cancel: threading.Event | None = None) -> None:
    """Download, verify and unpack GPU support. progress(bytes done, total); raises Cancelled if
    `cancel` is set. Nothing is left half-installed: it's only marked done at the very end."""
    GPU_DIR.mkdir(parents=True, exist_ok=True)
    tmp = GPU_DIR / "download"
    staging = GPU_DIR / "staging"
    shutil.rmtree(staging, ignore_errors=True)
    tmp.mkdir(exist_ok=True)
    done = 0
    try:
        for w in WHEELS:
            path = tmp / Path(w.url).name
            if path.exists() and path.stat().st_size == w.size and _sha256(path) == w.sha256:
                done += w.size                  # left from an earlier, interrupted download
                progress(done, DOWNLOAD_BYTES)
                continue
            h = hashlib.sha256()
            req = urllib.request.Request(w.url, headers={"User-Agent": "SessionListener"})
            with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as f:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    progress(done, DOWNLOAD_BYTES)
            if h.hexdigest() != w.sha256:
                path.unlink(missing_ok=True)
                raise RuntimeError(f"{w.name} didn't download correctly (checksum mismatch). Try again.")
        for w in WHEELS:                        # only the DLLs: nvidia/<package>/bin/*.dll
            with zipfile.ZipFile(tmp / Path(w.url).name) as z:
                for m in z.namelist():
                    parts = m.split("/")
                    if len(parts) == 4 and parts[0] == "nvidia" and parts[2] == "bin" and m.lower().endswith(".dll"):
                        out = staging.joinpath(*parts[1:])      # <package>/bin/x.dll
                        out.parent.mkdir(parents=True, exist_ok=True)
                        with z.open(m) as src, open(out, "wb") as dst:
                            shutil.copyfileobj(src, dst, 1 << 20)
        (GPU_DIR / MARKER).unlink(missing_ok=True)
        shutil.rmtree(GPU_DIR / "nvidia", ignore_errors=True)
        staging.rename(GPU_DIR / "nvidia")
        (GPU_DIR / MARKER).write_text(json.dumps(_expected()), "utf-8")
        shutil.rmtree(tmp, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def remove() -> None:
    """Delete downloaded GPU support (takes effect fully after the app restarts: DLLs in use stay)."""
    (GPU_DIR / MARKER).unlink(missing_ok=True)
    shutil.rmtree(GPU_DIR, ignore_errors=True)


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
