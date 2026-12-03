"""Session Listener launcher (no console):  .venv\Scripts\pythonw.exe SessionListener.pyw [--minimized]"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from session_listener.gui.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
