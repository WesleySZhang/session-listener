# PyInstaller spec for Session Listener (one folder, windowed).
#
#   python -m PyInstaller packaging/session_listener.spec --noconfirm
#
# Environment:
# One app for every PC: NVIDIA's CUDA libraries aren't bundled; the app downloads them when
# you ask for GPU support in Settings (gpu_runtime).
#   SL_HELPER    folder with the self-contained DiscordAudioCapture.exe (default packaging/build/helper)
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH).parent
HELPER = Path(os.environ.get("SL_HELPER", ROOT / "packaging" / "build" / "helper"))

datas = [
    (str(ROOT / "config.example.toml"), "."),
    (str(ROOT / "vocabulary.example.toml"), "."),
]
datas += collect_data_files("faster_whisper")          # Silero VAD model
datas += collect_data_files("wordfreq")                # word frequency lists
datas += collect_data_files("_sounddevice_data")       # PortAudio DLL
binaries = [(str(HELPER / "DiscordAudioCapture.exe"), "bin")]
binaries += collect_dynamic_libs("ctranslate2")
binaries += collect_dynamic_libs("onnxruntime")

# Qt parts the app doesn't use (keeps the download smaller)
excludes = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.QtQuick3D", "PySide6.Qt3DCore", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs", "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets", "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtDesigner", "PySide6.QtBluetooth", "PySide6.QtPositioning",
    "PySide6.QtLocation", "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtRemoteObjects",
    "PySide6.QtScxml", "PySide6.QtSpatialAudio", "PySide6.QtTextToSpeech", "PySide6.QtHelp",
    "tkinter", "matplotlib", "IPython", "pytest",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=["PySide6.QtNetwork", "session_listener.selftest"],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SessionListener",
    icon=str(ROOT / "packaging" / "build" / "app.ico"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SessionListener", upx=False)
