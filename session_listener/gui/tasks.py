"""Run slow work off the GUI thread and get the result back on it.

    run_task(self, lambda: slow(), on_done=lambda result: ..., on_error=lambda msg: ...)
"""
from __future__ import annotations

import threading
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

_alive: set["_Task"] = set()


class _Task(QObject):
    done = Signal(object)
    failed = Signal(str)


def run_task(parent: QObject, fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
             on_error: Callable[[str], None] | None = None, name: str = "task") -> None:
    t = _Task(parent)
    _alive.add(t)
    if on_done:
        t.done.connect(on_done)
    if on_error:
        t.failed.connect(on_error)
    t.done.connect(lambda _r: _alive.discard(t))
    t.failed.connect(lambda _m: _alive.discard(t))

    def work():
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            t.failed.emit(str(e) or type(e).__name__)
            return
        t.done.emit(r)
    threading.Thread(target=work, name=name, daemon=True).start()
