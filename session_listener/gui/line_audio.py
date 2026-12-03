"""Play one transcript line's audio and light its speaker icon while it plays."""
from __future__ import annotations

import html

from PySide6.QtCore import QTimer

_timer: QTimer | None = None   # ends the "playing" look of the icon


def play_clip(clip, view, n: int, notice=None) -> None:
    global _timer
    data, sr = clip
    try:
        import sounddevice as sd
        sd.stop()
        sd.play(data, sr)
    except Exception as e:  # noqa: BLE001
        if notice is not None:
            notice.show_message(f"Could not play audio: {html.escape(str(e))}", "error")
        return
    view.set_playing(n)
    if _timer is not None:
        _timer.stop()
        _timer.deleteLater()
    _timer = QTimer(singleShot=True)
    _timer.timeout.connect(lambda v=view, k=n: v.set_playing(None) if v.playing_line == k else None)
    _timer.start(int(len(data) / sr * 1000) + 100)
