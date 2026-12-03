"""Write the app icon (the same one the window uses) as packaging/build/app.ico."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

app = QGuiApplication([])
from session_listener.gui.icons import app_icon  # noqa: E402

out = ROOT / "packaging" / "build" / "app.ico"
out.parent.mkdir(parents=True, exist_ok=True)
pm = app_icon().pixmap(QSize(256, 256))
if not pm.save(str(out), "ICO"):
    raise SystemExit(f"Could not write {out}")
print(out)
