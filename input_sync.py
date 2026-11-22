"""Sdílení aktivního vstupu monitoru po LAN.

DDC přes neaktivní kabel často hlásí špatný „current“ — proto po přepnutí
pošleme stav UDP broadcastem, ať všechny Vibe instance ukazují totéž.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable

SYNC_PORT = 50008

ActiveCallback = Callable[[str, int], None]


class InputSync:
    def __init__(self, on_active: ActiveCallback | None = None):
        self._on_active = on_active
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last: dict[str, tuple[int, float]] = {}

    def start(self):
        if self._thread is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        sock.bind(("0.0.0.0", SYNC_PORT))
        sock.settimeout(0.5)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="input-sync", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def publish(self, monitor_token: str, code: int):
        token = str(monitor_token or "").strip().lower()
        if not token:
            return
        code = int(code)
        self._last[token] = (code, time.monotonic())
        payload = json.dumps(
            {"type": "input_active", "monitor": token, "code": code, "ts": time.time()}
        ).encode("utf-8")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for host in ("255.255.255.255", "127.0.0.1"):
                try:
                    sock.sendto(payload, (host, SYNC_PORT))
                except OSError:
                    pass
        finally:
            sock.close()

    def remembered(self, monitor_token: str) -> int | None:
        token = str(monitor_token or "").strip().lower()
        item = self._last.get(token)
        if not item:
            return None
        code, stamp = item
        if time.monotonic() - stamp > 120:
            return None
        return int(code)

    def _loop(self):
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                data, _addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                continue
            try:
                message = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if message.get("type") != "input_active":
                continue
            token = str(message.get("monitor") or "").strip().lower()
            try:
                code = int(message.get("code"))
            except (TypeError, ValueError):
                continue
            if not token:
                continue
            self._last[token] = (code, time.monotonic())
            if self._on_active is not None:
                try:
                    self._on_active(token, code)
                except Exception:
                    pass
