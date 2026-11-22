"""Diagnostické logování streamu/vstupu — souhrny každou sekundu, důležité eventy hned.

V konzoli / terminálu hledej:
  [vibe] …        okamžité události (kanál, klik, chyba, buf, pc/ice)
  [vibe/stats] …  počty za poslední ~1 s (tx_mm, rx_mm, cap_frame, bitrate_t, …)

Když se stream „sekne“, podívej se na poslední řádky:
  - zmizí cap_frame / vid_frame → capture nebo encode loop
  - roste buf_hi / buf=…B → DataChannel fronta
  - channel=close / pc=failed → WebRTC spadl
  - tx_mm běží, rx_mm ne → host nepřijímá / neaplikuje vstup
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any

_LOCK = threading.Lock()
_COUNTS: Counter[str] = Counter()
_LAST_FLUSH = time.monotonic()
_LAST_EVENT = 0.0
_LAST_ACTIVITY = 0.0
_ENABLED = True
_INTERVAL = 1.0
_HEARTBEAT_STARTED = False


def set_enabled(on: bool) -> None:
    global _ENABLED
    _ENABLED = bool(on)


def _ensure_heartbeat() -> None:
    global _HEARTBEAT_STARTED
    with _LOCK:
        if _HEARTBEAT_STARTED:
            return
        _HEARTBEAT_STARTED = True
    thread = threading.Thread(target=_heartbeat_loop, name="vibe-log", daemon=True)
    thread.start()


def _heartbeat_loop() -> None:
    """Když přestanou tickat stats, pořád vypiš alive — poznáš totální freeze procesu."""
    while True:
        time.sleep(_INTERVAL)
        if not _ENABLED:
            continue
        global _LAST_FLUSH
        with _LOCK:
            now = time.monotonic()
            if now - _LAST_FLUSH < _INTERVAL:
                continue
            snapshot = dict(_COUNTS)
            _COUNTS.clear()
            _LAST_FLUSH = now
            idle = now - _LAST_ACTIVITY
        if snapshot:
            parts = [f"{k}={v}" for k, v in sorted(snapshot.items())]
            print(f"[vibe/stats] {' '.join(parts)}", flush=True)
        elif idle < 30:
            print("[vibe/stats] alive", flush=True)


def event(tag: str, detail: str = "") -> None:
    """Okamžitý řádek (kliky, chyby, stav kanálu) — max ~8/s."""
    if not _ENABLED:
        return
    _ensure_heartbeat()
    global _LAST_EVENT, _LAST_ACTIVITY
    now = time.monotonic()
    with _LOCK:
        if now - _LAST_EVENT < 0.12 and tag.startswith("mm"):
            return
        _LAST_EVENT = now
        _LAST_ACTIVITY = now
    text = f"[vibe] {tag}"
    if detail:
        text = f"{text} · {detail}"
    print(text, flush=True)


def tick(key: str, n: int = 1) -> None:
    """Počítej událost; každou ~1 s vypiš souhrn."""
    if not _ENABLED:
        return
    _ensure_heartbeat()
    global _LAST_FLUSH, _LAST_ACTIVITY
    with _LOCK:
        _COUNTS[key] += n
        _LAST_ACTIVITY = time.monotonic()
        now = time.monotonic()
        if now - _LAST_FLUSH < _INTERVAL:
            return
        _LAST_FLUSH = now
        snapshot = dict(_COUNTS)
        _COUNTS.clear()
    if not snapshot:
        return
    parts = [f"{k}={v}" for k, v in sorted(snapshot.items())]
    print(f"[vibe/stats] {' '.join(parts)}", flush=True)


def channel_state(label: str, state: Any) -> None:
    event("channel", f"{label}={state}")
