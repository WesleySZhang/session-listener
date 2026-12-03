"""Discord local RPC client (IPC named pipe) for speaking events.

Flow: handshake -> AUTHORIZE (rpc, rpc.voice.read; Discord shows a popup once)
-> exchange code for token (stored in token.json, refreshed automatically)
-> AUTHENTICATE -> GET_SELECTED_VOICE_CHANNEL -> SUBSCRIBE SPEAKING_START/STOP
(+ VOICE_STATE_* for names) on that channel, and VOICE_CHANNEL_SELECT to follow
you between channels.

All pipe I/O happens on one thread. A synchronous pipe handle blocks writes
while a read is pending, so we poll with PeekNamedPipe instead of blocking.
"""
from __future__ import annotations

import ctypes
import json
import msvcrt
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .clock import now

from .paths import DATA

ROOT = DATA
TOKEN_PATH = DATA / "token.json"
TOKEN_URL = "https://discord.com/api/v10/oauth2/token"
SCOPES = ["rpc", "rpc.voice.read"]

OP_HANDSHAKE, OP_FRAME, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 3, 4

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
_kernel32.PeekNamedPipe.restype = wintypes.BOOL


class RPCError(Exception):
    def __init__(self, msg: str, code: int | None = None):
        super().__init__(msg)
        self.code = code


@dataclass
class SpeakingEvent:
    kind: str        # "start" | "stop"
    user_id: str
    name: str
    t: float         # shared-clock seconds when the event was received
    is_self: bool


class _Pipe:
    def __init__(self):
        self.f = None
        for i in range(10):
            try:
                self.f = open(rf"\\.\pipe\discord-ipc-{i}", "r+b", buffering=0)
                self.index = i
                break
            except OSError:
                continue
        if self.f is None:
            raise RPCError("Discord IPC pipe not found - is the Discord desktop app running?")
        self.handle = msvcrt.get_osfhandle(self.f.fileno())

    def available(self) -> int:
        avail = wintypes.DWORD(0)
        if not _kernel32.PeekNamedPipe(self.handle, None, 0, None, ctypes.byref(avail), None):
            raise RPCError(f"pipe closed (winerror {ctypes.get_last_error()})")
        return avail.value

    def send(self, op: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.f.write(struct.pack("<II", op, len(data)) + data)

    def _read_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.f.read(n - len(buf))
            if not chunk:
                raise RPCError("pipe closed")
            buf += chunk
        return buf

    def recv(self, timeout: float | None = None) -> tuple[int, dict] | None:
        """Return (op, payload), or None if nothing arrived within timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.available() < 8:
            if deadline is not None and time.monotonic() >= deadline:
                return None
            time.sleep(0.005)
        op, length = struct.unpack("<II", self._read_exact(8))
        return op, json.loads(self._read_exact(length)) if length else {}

    def close(self) -> None:
        try:
            self.f.close()
        except OSError:
            pass


# ------------------------------------------------------------------ OAuth tokens

def _post_token(form: dict) -> dict:
    req = urllib.request.Request(
        TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "session-listener/0.1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            tok = json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise RPCError(f"token request failed: HTTP {e.code} {body}") from None
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 0))
    return tok


def load_token() -> dict | None:
    try:
        return json.loads(TOKEN_PATH.read_text())
    except (OSError, ValueError):
        return None


def save_token(tok: dict) -> None:
    TOKEN_PATH.write_text(json.dumps(tok, indent=2))


# ------------------------------------------------------------------ client

class DiscordRPC:
    """Runs on its own thread; reconnects if Discord restarts.

    Callbacks (called from the RPC thread):
      on_speaking(SpeakingEvent)
      on_channel(channel_dict | None)      # joined / left / switched voice channel
      on_status(str)                       # human-readable status line
    """

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str,
                 on_speaking: Callable[[SpeakingEvent], None] = lambda e: None,
                 on_channel: Callable[[dict | None], None] = lambda c: None,
                 on_status: Callable[[str], None] = print,
                 name_source: str = "display_name"):
        if not client_id or not client_secret:
            raise RPCError("Set [discord] client_id and client_secret in config.toml")
        if name_source not in ("display_name", "nickname", "username"):
            raise RPCError(f"[discord] name_source must be display_name, nickname or username, not {name_source!r}")
        self.name_source = name_source
        self.client_id = str(client_id)
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.on_speaking = on_speaking
        self.on_channel = on_channel
        self.on_status = on_status
        self.user: dict | None = None
        self.channel: dict | None = None
        self.names: dict[str, str] = {}       # user_id -> display name in current channel
        self.usernames: dict[str, str] = {}   # user_id -> unique @username
        self.speaking: set[str] = set()
        self.connected = threading.Event()
        self.fatal_error: str | None = None
        self._pipe: _Pipe | None = None
        self._pending_events: list[dict] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="discord-rpc", daemon=True)

    # ------------------------------------------------ public
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def name_for(self, user_id: str) -> str:
        name = self.names.get(user_id)
        if not name:
            return f"user-{user_id[-4:]}"
        # Two people with the same display name: disambiguate with the ID's last 4 digits.
        if sum(1 for n in list(self.names.values()) if n == name) > 1:   # copy: RPC thread may add
            return f"{name}#{user_id[-4:]}"
        return name

    def describe(self, user_id: str) -> str:
        """'Name (@username, id ..1234)' - for status lines."""
        me = ", you" if user_id == self.self_id else ""
        return f"{self.name_for(user_id)} (@{self.usernames.get(user_id, '?')}, id ..{user_id[-4:]}{me})"

    @property
    def self_id(self) -> str | None:
        return self.user["id"] if self.user else None

    # ------------------------------------------------ thread
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except RPCError as e:
                self.connected.clear()
                # 4000/4007 invalid client id, 4006 permissions, 5000 OAuth2 error/denied
                if e.code in (4000, 4006, 4007, 5000) or "token request failed" in str(e) \
                        or "invalid_scope" in str(e) or "OAuth2" in str(e):
                    self.fatal_error = str(e)
                    self.on_status(f"Discord RPC error: {e}")
                    return
                self.on_status(f"Discord RPC disconnected: {e}. Retrying in 5 s ...")
            except Exception as e:  # noqa: BLE001
                self.connected.clear()
                self.on_status(f"Discord RPC error: {type(e).__name__}: {e}. Retrying in 5 s ...")
            finally:
                if self._pipe:
                    self._pipe.close()
                    self._pipe = None
                self._end_all_speaking()
            self._stop.wait(5)

    def _session(self) -> None:
        self._pipe = _Pipe()
        self._pipe.send(OP_HANDSHAKE, {"v": 1, "client_id": self.client_id})
        op, ready = self._expect_frame(timeout=10)
        if op == OP_CLOSE:
            raise RPCError(f"handshake rejected: {ready.get('message')}", ready.get("code"))
        self.on_status(f"Connected to Discord IPC pipe {self._pipe.index}")

        self._authenticate()
        self.connected.set()
        self._command("SUBSCRIBE", evt="VOICE_CHANNEL_SELECT")
        self._switch_channel(self._command("GET_SELECTED_VOICE_CHANNEL"))

        while not self._stop.is_set():
            while self._pending_events:
                self._handle_event(self._pending_events.pop(0))
            msg = self._pipe.recv(timeout=0.2)
            if msg:
                self._handle_frame(*msg)

    def _authenticate(self) -> None:
        tok = load_token()
        if tok and tok.get("expires_at", 0) - time.time() < 24 * 3600 and tok.get("refresh_token"):
            try:
                tok = _post_token({"client_id": self.client_id, "client_secret": self.client_secret,
                                   "grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
                save_token(tok)
                self.on_status("Refreshed Discord token")
            except RPCError as e:
                self.on_status(f"Token refresh failed ({e}); re-authorizing")
                tok = None
        if tok:
            try:
                data = self._command("AUTHENTICATE", {"access_token": tok["access_token"]})
                self.user = data["user"]
                self.on_status(f"Authenticated as {self.user.get('global_name') or self.user['username']}")
                return
            except RPCError as e:
                self.on_status(f"Stored token rejected ({e}); re-authorizing")

        self.on_status("Requesting authorization - click 'Authorize' in the Discord window ...")
        # No redirect_uri here: the RPC flow rejects it. Discord uses the app's single
        # registered Redirect instead, so the Portal must have exactly ONE redirect saved.
        data = self._command("AUTHORIZE", {"client_id": self.client_id, "scopes": SCOPES}, timeout=300)
        tok = _post_token({"client_id": self.client_id, "client_secret": self.client_secret,
                           "grant_type": "authorization_code", "code": data["code"],
                           "redirect_uri": self.redirect_uri})
        save_token(tok)
        data = self._command("AUTHENTICATE", {"access_token": tok["access_token"]})
        self.user = data["user"]
        self.on_status(f"Authorized and authenticated as {self.user.get('global_name') or self.user['username']}")

    # ------------------------------------------------ commands
    def _expect_frame(self, timeout: float) -> tuple[int, dict]:
        msg = self._pipe.recv(timeout=timeout)
        if msg is None:
            raise RPCError("timed out waiting for Discord")
        return msg

    def _command(self, cmd: str, args: dict | None = None, evt: str | None = None, timeout: float = 15) -> dict:
        nonce = str(uuid.uuid4())
        payload = {"cmd": cmd, "args": args or {}, "nonce": nonce}
        if evt:
            payload["evt"] = evt
        self._pipe.send(OP_FRAME, payload)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RPCError(f"{cmd} timed out")
            msg = self._pipe.recv(timeout=remaining)
            if msg is None:
                continue
            op, body = msg
            if op == OP_CLOSE:
                raise RPCError(f"Discord closed connection: {body.get('message')}", body.get("code"))
            if op == OP_PING:
                self._pipe.send(OP_PONG, body)
                continue
            if body.get("nonce") == nonce:
                if body.get("evt") == "ERROR":
                    d = body.get("data", {})
                    raise RPCError(f"{cmd}: {d.get('message')}", d.get("code"))
                return body.get("data") or {}
            if body.get("cmd") == "DISPATCH":
                body["_t"] = now()  # keep the real arrival time
                self._pending_events.append(body)

    def _subscribe_channel(self, channel_id: str, subscribe: bool) -> None:
        cmd = "SUBSCRIBE" if subscribe else "UNSUBSCRIBE"
        for evt in ("SPEAKING_START", "SPEAKING_STOP", "VOICE_STATE_CREATE",
                    "VOICE_STATE_UPDATE", "VOICE_STATE_DELETE"):
            try:
                self._command(cmd, {"channel_id": channel_id}, evt=evt)
            except RPCError as e:
                if subscribe:
                    raise
                self.on_status(f"{cmd} {evt} failed: {e}")

    def _switch_channel(self, channel: dict | None) -> None:
        if self.channel and channel and self.channel.get("id") == channel.get("id"):
            return
        self._end_all_speaking()
        if self.channel:
            self._subscribe_channel(self.channel["id"], False)
        self.channel = channel or None
        self.names = {}
        if self.channel:
            for vs in self.channel.get("voice_states", []):
                self._remember(vs)
            self._subscribe_channel(self.channel["id"], True)
            self.on_status(f"In voice channel '{self.channel.get('name') or 'call'}' with "
                           f"{', '.join(self.describe(u) for u in self.names) or 'nobody'}")
            self.channel["_listed"] = True
        else:
            self.on_status("Not in a voice channel")
        self.on_channel(self.channel)

    def _remember(self, vs: dict) -> None:
        u = vs.get("user") or {}
        uid = u.get("id")
        if uid:
            new = uid not in self.names
            display = u.get("global_name") or u.get("username")
            if self.name_source == "nickname":
                name = vs.get("nick") or display
            elif self.name_source == "username":
                name = u.get("username")
            else:  # "display_name": the user's Discord-wide profile name
                name = display or vs.get("nick")
            self.names[uid] = name or uid
            self.usernames[uid] = u.get("username") or ""
            if new and self.channel and self.channel.get("_listed"):
                self.on_status(f"{self.describe(uid)} joined")

    # ------------------------------------------------ events
    def _handle_frame(self, op: int, body: dict) -> None:
        if op == OP_PING:
            self._pipe.send(OP_PONG, body)
        elif op == OP_CLOSE:
            raise RPCError(f"Discord closed connection: {body.get('message')}", body.get("code"))
        elif body.get("cmd") == "DISPATCH":
            body["_t"] = now()
            self._handle_event(body)

    def _handle_event(self, body: dict) -> None:
        evt, data, t = body.get("evt"), body.get("data") or {}, body.get("_t", now())
        if evt in ("SPEAKING_START", "SPEAKING_STOP"):
            uid = str(data.get("user_id"))
            kind = "start" if evt == "SPEAKING_START" else "stop"
            if kind == "start":
                self.speaking.add(uid)
            else:
                self.speaking.discard(uid)
            self.on_speaking(SpeakingEvent(kind, uid, self.name_for(uid), t, uid == self.self_id))
        elif evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE"):
            self._remember(data)
        elif evt == "VOICE_STATE_DELETE":
            uid = (data.get("user") or {}).get("id")
            if uid in self.speaking:
                self.speaking.discard(uid)
                self.on_speaking(SpeakingEvent("stop", uid, self.name_for(uid), t, uid == self.self_id))
        elif evt == "VOICE_CHANNEL_SELECT":
            if data.get("channel_id"):
                self._switch_channel(self._command("GET_SELECTED_VOICE_CHANNEL"))
            else:
                self._switch_channel(None)

    def _end_all_speaking(self) -> None:
        t = now()
        for uid in list(self.speaking):
            self.on_speaking(SpeakingEvent("stop", uid, self.name_for(uid), t, uid == self.self_id))
        self.speaking.clear()
