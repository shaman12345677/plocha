"""Sdílení aktivního vstupu monitoru + RustDesk server údajů po LAN.

DDC přes neaktivní kabel často hlásí špatný „current“ — proto po přepnutí
pošleme stav UDP broadcastem, ať všechny Monitor instance ukazují totéž.

Citlivé údaje (heslo) se po síti neposílají. Zprávy se podepisují HMAC-SHA256
sdíleným tajemstvím (typicky společné RD heslo). Bez tajemství se roster/RD
ignorují; input_active funguje jen lokálně důvěryhodně se signature, pokud
je tajemství nastavené.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import socket
import threading
import time
from typing import Callable

SYNC_PORT = 50008
_SYNC_SALT = b"monitor-lan-sync-v1"

ActiveCallback = Callable[[str, int], None]
RdCallback = Callable[[dict], None]


def _signing_key(secret: str) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256",
        str(secret or "").encode("utf-8"),
        _SYNC_SALT,
        80_000,
        dklen=32,
    )


def sign_payload(payload: dict, secret: str) -> str:
    """HMAC nad kanonickým JSON bez pole sig."""
    body = {k: v for k, v in payload.items() if k != "sig"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(_signing_key(secret), raw.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_payload(payload: dict, secret: str) -> bool:
    secret = str(secret or "").strip()
    if not secret:
        return False
    got = str(payload.get("sig") or "").strip().lower()
    if len(got) != 64:
        return False
    expect = sign_payload(payload, secret)
    return hmac.compare_digest(got, expect)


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
        self._secret = ""

    def set_secret(self, secret: str) -> None:
        """Sdílené tajemství pro HMAC (obvykle rustdesk_host_password)."""
        self._secret = str(secret or "").strip()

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
        body = dict(payload)
        if self._secret:
            body["sig"] = sign_payload(body, self._secret)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if len(data) > 4000:
            return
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
        # Bez tajemství neposílej — jinak by kdokoli na LAN mohl podvrhnout DDC stav.
        if not self._secret:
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
        """Oznámení RD ID po LAN — heslo se záměrně neposílá."""
        del rustdesk_password  # API kompatibilita; nikdy na drát
        rd_id = str(rustdesk_id or "").strip()
        if not rd_id or not self._secret:
            return
        payload = {
            "type": "vibe_rd",
            "name": str(name or "").strip()[:40],
            "host": str(host or "").strip()[:80],
            "rustdesk_id": rd_id[:64],
            "ts": time.time(),
        }
        if this_pc is not None:
            payload["this_pc"] = int(this_pc)
        key = rd_id
        self._last_rd[key] = payload
        self._broadcast(payload)

    def publish_roster(self, payload: dict) -> None:
        """Pošli Synology server údaje (bez hesla). Vyžaduje nastavené tajemství."""
        if not isinstance(payload, dict) or not self._secret:
            return
        body = dict(payload)
        body.pop("rustdesk_host_password", None)
        body.pop("rustdesk_password", None)
        # Klíč je citlivý — neposílat v plaintextu; každý PC ho má z přípravy.
        body.pop("rustdesk_key", None)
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
            if not verify_payload(message, self._secret):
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
                # Heslo z drátu nikdy neber.
                message = dict(message)
                message.pop("rustdesk_password", None)
                fingerprint = (
                    rd_id,
                    str(message.get("host") or "").strip(),
                    str(message.get("name") or "").strip(),
                    message.get("this_pc"),
                )
                prev = self._last_rd.get(rd_id)
                prev_fp = None
                if isinstance(prev, dict):
                    prev_fp = (
                        rd_id,
                        str(prev.get("host") or "").strip(),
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
                message = dict(message)
                message.pop("rustdesk_host_password", None)
                message.pop("rustdesk_password", None)
                message.pop("rustdesk_key", None)
                fingerprint = json.dumps(
                    {k: v for k, v in message.items() if k not in ("ts", "sig")},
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
