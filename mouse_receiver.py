"""Jednoduchý KVM edge receiver — jen pro vývoj/test.

Vyžaduje sdílené tajemství v env MONITOR_EDGE_SECRET (stejné na odesílateli).
Bez tajemství odmítne pakety. Bind defaultně na 127.0.0.1; MONITOR_EDGE_BIND=0.0.0.0
pro LAN (nedoporučeno).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import socket

from pynput.controller import Controller

mouse = Controller()

LISTEN_IP = os.environ.get("MONITOR_EDGE_BIND", "127.0.0.1").strip() or "127.0.0.1"
LISTEN_PORT = 50005
TARGET_SCREEN_WIDTH = 3440
TARGET_SCREEN_HEIGHT = 1440


def _expected_mac(direction: str, secret: str) -> str:
    msg = f"EDGE_CROSS:{direction}".encode("utf-8")
    key = hashlib.sha256(b"monitor-edge-v1:" + secret.encode("utf-8")).digest()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()[:16]


def start_receiver():
    secret = os.environ.get("MONITOR_EDGE_SECRET", "").strip()
    if not secret:
        raise SystemExit(
            "Chybí MONITOR_EDGE_SECRET — bez tajemství receiver nespouštím."
        )

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((LISTEN_IP, LISTEN_PORT))

    print(f"Spuštěn KVM přijímač na {LISTEN_IP}:{LISTEN_PORT}…")
    print("Čekám na podepsaný signál o přejetí okraje…")

    while True:
        data, addr = sock.recvfrom(1024)
        try:
            message = data.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        print(f"Přijat paket od {addr}: {message}")

        # Formát: EDGE_CROSS:<DIR>:<mac16>
        if not message.startswith("EDGE_CROSS:"):
            continue
        parts = message.split(":")
        if len(parts) != 3:
            print("Odmítnuto: chybí HMAC.")
            continue
        _prefix, direction, mac = parts
        if direction not in ("LEFT", "RIGHT", "TOP", "BOTTOM"):
            continue
        expect = _expected_mac(direction, secret)
        if not hmac.compare_digest(mac.lower(), expect.lower()):
            print("Odmítnuto: neplatný HMAC.")
            continue
        handle_edge_crossing(direction)


def handle_edge_crossing(direction):
    """Převezme kurzor a teleportuje ho na opačnou stranu obrazovky."""
    current_pos = mouse.position
    print(f"Kurzor přechází z {direction}. Aktuální pozice: {current_pos}")

    if direction == "RIGHT":
        mouse.position = (10, current_pos[1])
    elif direction == "LEFT":
        mouse.position = (TARGET_SCREEN_WIDTH - 10, current_pos[1])
    elif direction == "TOP":
        mouse.position = (current_pos[0], TARGET_SCREEN_HEIGHT - 10)
    elif direction == "BOTTOM":
        mouse.position = (current_pos[0], 10)

    print(f"Kurzor teleportován na novou pozici: {mouse.position}")


if __name__ == "__main__":
    try:
        start_receiver()
    except KeyboardInterrupt:
        print("\nPřijímač ukončen.")
