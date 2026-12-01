"""Sdílení aktivního vstupu monitoru + RustDesk credentials po LAN.

DDC přes neaktivní kabel často hlásí špatný „current“ — proto po přepnutí
pošleme stav UDP broadcastem, ať všechny Vibe instance ukazují totéž.

Stejným kanálem se šíří vibe_rd (RD ID + heslo) pro automatické PIP.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable

SYNC_PORT = 50008

ActiveCallback = Callable[[str, int], None]
RdCallback = Callable[[dict], None]


class InputSync:
    def __init__(
        self,
        on_active: ActiveCallback | None = None,
        on_rd: RdCallback | None = None,
    ):
        self._on_active = on_active
        self._on_rd = on_rd
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last: dict[str, tuple[int, float]] = {}
        self._last_rd: dict[str, dict] = {}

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

    def _broadcast(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for host in ("255.255.255.255", "127.0.0.1"):
                try:
                    sock.sendto(data, (host, SYNC_PORT))
                except OSError:
                    pass
        finally:
            sock.close()

    def publish(self, monitor_token: str, code: int):
        token = str(monitor_token or "").strip().lower()
        if not token:
            return
        code = int(code)
        self._last[token] = (code, time.monotonic())
        self._broadcast(
            {"type": "input_active", "monitor": token, "code": code, "ts": time.time()}
        )

    def publish_rd(
        self,
        *,
        name: str,
        host: str,
        rustdesk_id: str,
        rustdesk_password: str = "",
        this_pc: int | None = None,
    ) -> None:
        """Pošli lokální RD credentials ostatním Vibe na LAN."""
        rd_id = str(rustdesk_id or "").strip()
        if not rd_id:
            return
        payload = {
            "type": "vibe_rd",
            "name": str(name or "").strip()[:40],
            "host": str(host or "").strip()[:80],
            "rustdesk_id": rd_id[:64],
            "rustdesk_password": str(rustdesk_password or "")[:128],
            "ts": time.time(),
        }
        if this_pc is not None:
            payload["this_pc"] = int(this_pc)
        key = rd_id
        self._last_rd[key] = payload
        self._broadcast(payload)

    def publish_roster(self, payload: dict) -> None:
        """Pošli celý seznam PC (+ Synology server) — ostatní přepíšou své sloty.

        Broadcast vždy (později startující peer); dedup je na straně příjemce.
        """
        if not isinstance(payload, dict):
            return
        body = dict(payload)
        body["type"] = "vibe_roster"
        body["ts"] = time.time()
        self._broadcast(body)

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
                data, _addr = self._sock.recvfrom(4096)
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
            if not isinstance(message, dict):
                continue
            kind = str(message.get("type") or "")
            if kind == "input_active":
                token = str(message.get("monitor") or "").strip().lower()
                try:
                    code = int(message.get("code"))
                except (TypeError, ValueError):
                    continue
                if not token:
                    continue
                prev = self._last.get(token)
                self._last[token] = (code, time.monotonic())
                # Stejný stav znovu (vč. echo vlastního broadcastu) → žádný UI rebuild.
                if prev is not None and int(prev[0]) == code:
                    continue
                if self._on_active is not None:
                    try:
                        self._on_active(token, code)
                    except Exception:
                        pass
            elif kind == "vibe_rd":
                rd_id = str(message.get("rustdesk_id") or "").strip()
                if not rd_id:
                    continue
                fingerprint = (
                    rd_id,
                    str(message.get("host") or "").strip(),
                    str(message.get("rustdesk_password") or "").strip(),
                    str(message.get("name") or "").strip(),
                    message.get("this_pc"),
                )
                prev = self._last_rd.get(rd_id)
                prev_fp = None
                if isinstance(prev, dict):
                    prev_fp = (
                        rd_id,
                        str(prev.get("host") or "").strip(),
                        str(prev.get("rustdesk_password") or "").strip(),
                        str(prev.get("name") or "").strip(),
                        prev.get("this_pc"),
                    )
                self._last_rd[rd_id] = message
                if prev_fp == fingerprint:
                    continue
                if self._on_rd is not None:
                    try:
                        self._on_rd(message)
                    except Exception:
                        pass
            elif kind == "vibe_roster":
                fingerprint = json.dumps(
                    {k: v for k, v in message.items() if k != "ts"},
                    ensure_ascii=False,
                    sort_keys=True,
                )
                if self._last_rd.get("__roster__") == fingerprint:
                    continue
                self._last_rd["__roster__"] = fingerprint
                if self._on_rd is not None:
                    try:
                        self._on_rd(message)
                    except Exception:
                        pass
