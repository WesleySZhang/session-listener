"""Entry point of the tray app:  pythonw SessionListener.pyw [--minimized]

* pythonw has no console: sys.stdout/stderr are None and anything that prints
  (huggingface, tqdm) would crash -> redirect both to logs/app.log.
* Uncaught exceptions (main and worker threads) are logged to logs/app.log.
* Single instance per Windows user: a second launch asks the first to show its window.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

from ..paths import DATA, FROZEN  # noqa: E402

ROOT = DATA
APP_LOG = DATA / "logs" / "app.log"
APP_ID = "SessionListener"

_log_lock = threading.Lock()
_console = None     # the real stderr when there is one (python.exe), else None


# ---------------------------------------------------------------------- logging
def applog(msg: str) -> None:
    """Append a timestamped message to logs/app.log (any thread). Never raises."""
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg.rstrip()}\n"
    with _log_lock:
        try:
            APP_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(APP_LOG, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass
        if _console is not None:
            try:
                _console.write(line)
                _console.flush()
            except Exception:  # noqa: BLE001
                pass


def setup_logging() -> None:
    global _console
    if sys.stdout is None or sys.stderr is None:
        APP_LOG.parent.mkdir(parents=True, exist_ok=True)
        f = open(APP_LOG, "a", encoding="utf-8", buffering=1, errors="replace")  # noqa: SIM115
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
        _console = None
    else:
        _console = sys.stderr

    def excepthook(tp, val, tb):
        applog("Uncaught exception:\n" + "".join(traceback.format_exception(tp, val, tb)))

    def thread_excepthook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "?"
        applog(f"Uncaught exception in thread {name}:\n"
               + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook


def set_app_user_model_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------- single instance
def instance_name() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = os.environ.get("USERNAME", "user")
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in user)
    if os.environ.get("SESSION_LISTENER_HOME"):       # a separate data folder is a separate app
        import hashlib
        safe += "-" + hashlib.sha1(str(DATA).encode()).hexdigest()[:8]
    return f"SessionListener-{safe}"


_mutex = None


def hold_install_mutex() -> None:
    """Installed app: a named mutex the installer checks, so an update asks you to quit the app
    first instead of closing it (it may be recording)."""
    global _mutex
    if not FROZEN or sys.platform != "win32":
        return
    try:
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "SessionListenerMutex")
    except Exception:  # noqa: BLE001
        pass


def notify_existing_instance(name: str, timeout_ms: int = 500) -> bool:
    """True if another instance is listening (it was told to show its window)."""
    from PySide6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(b"show\n")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


def start_instance_server(name: str, on_show, parent=None):
    """Listen for later launches; calls on_show() (GUI thread) when one connects."""
    from PySide6.QtNetwork import QLocalServer
    server = QLocalServer(parent)
    if not server.listen(name):
        QLocalServer.removeServer(name)    # stale socket from a crash
        if not server.listen(name):
            applog(f"Single-instance server could not listen: {server.errorString()}")
            return server

    def on_conn():
        # Any connection to this per-user name is a second launch: show the window.
        # (Don't depend on the payload - the client may disconnect before it is read.)
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            sock.disconnected.connect(sock.deleteLater)
            sock.disconnectFromServer()
        on_show()
    server.newConnection.connect(on_conn)
    return server


# ---------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    setup_logging()
    argv = list(sys.argv if argv is None else argv)
    ap = argparse.ArgumentParser(prog="SessionListener", add_help=False)
    ap.add_argument("--minimized", action="store_true", help="start hidden in the tray")
    ap.add_argument("--selftest", action="store_true", help="check the build and exit")
    ap.add_argument("--no-model", action="store_true", help="--selftest without loading a speech model")
    args, _ = ap.parse_known_args(argv[1:])
    if args.selftest:
        from ..selftest import run
        return run(load_model=not args.no_model)
    hold_install_mutex()

    set_app_user_model_id()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("SessionListener")
    app.setOrganizationName("SessionListener")
    app.setApplicationDisplayName("Session Listener")
    app.setQuitOnLastWindowClosed(False)

    from .icons import app_icon
    app.setWindowIcon(app_icon())
    from .theme import apply_theme
    apply_theme(app)

    name = instance_name()
    if notify_existing_instance(name):
        applog("Already running - asked the running instance to show its window.")
        return 0

    applog("Starting Session Listener" + (" (minimized)" if args.minimized else ""))
    if not QSystemTrayIcon.isSystemTrayAvailable():
        applog("No system tray available - the window stays visible.")
        args.minimized = False

    from ..config import CONFIG_PATH
    first_run = not CONFIG_PATH.exists()

    from .controller import Controller
    from .main_window import MainWindow
    try:
        controller = Controller()
    except Exception as e:  # noqa: BLE001
        applog("Could not start:\n" + traceback.format_exc())
        QMessageBox.critical(None, "Session Listener", f"Could not start:\n{e}\n\nSee {APP_LOG}")
        return 1
    controller.log.connect(applog)
    controller.error.connect(lambda m: applog(f"ERROR: {m}"))
    controller.state_changed.connect(lambda s: applog(f"State: {s}"))

    win = MainWindow(controller)
    server = start_instance_server(name, win.show_window, parent=win)
    app.aboutToQuit.connect(server.close)
    app.aboutToQuit.connect(lambda: applog("Quit."))

    if not args.minimized:
        win.show()
    win.startup()
    if first_run:
        QTimer.singleShot(300, win.first_run_prompt)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
