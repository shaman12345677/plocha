import json
import os
import socket
import sys
from pathlib import Path

from pynput import mouse

def _target_ip() -> str:
    override = os.environ.get("MONITOR_TARGET_IP", "").strip()
    if override:
        return override
    path = Path(__file__).resolve().parent / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        devices = data.get("devices") or []
        index = 0 if sys.platform == "darwin" else 2
        if 0 <= index < len(devices) and isinstance(devices[index], dict):
            return str(devices[index].get("host") or "").strip()
    except (OSError, json.JSONDecodeError):
        pass
    return ""


# Mac bere první počítač ze settings.json, Windows třetí. Jinak MONITOR_TARGET_IP.
TARGET_IP = _target_ip()
TARGET_PORT = 50005

# Získání rozlišení hlavní obrazovky (příklad pro Full HD / 4K, lze upravit)
# Pro přesnou detekci okraje si definujeme šířku a výšku primárního monitoru
SCREEN_WIDTH = 3440   # Např. pro váš ultrawide AOC monitor
SCREEN_HEIGHT = 1440

def send_edge_crossing_signal(direction):
    """Odešle síťový signál o tom, že kurzor opustil obrazovku.

    S MONITOR_EDGE_SECRET posílá HMAC (EDGE_CROSS:DIR:mac16) — receiver jinak paket odmítne.
    """
    import hashlib
    import hmac as _hmac

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    secret = os.environ.get("MONITOR_EDGE_SECRET", "").strip()
    if secret:
        key = hashlib.sha256(b"monitor-edge-v1:" + secret.encode("utf-8")).digest()
        mac = _hmac.new(
            key, f"EDGE_CROSS:{direction}".encode("utf-8"), hashlib.sha256
        ).hexdigest()[:16]
        message = f"EDGE_CROSS:{direction}:{mac}".encode("utf-8")
    else:
        message = f"EDGE_CROSS:{direction}".encode("utf-8")
    try:
        if not TARGET_IP:
            print("Chybí TARGET_IP / MONITOR_TARGET_IP — signál neodeslán.")
            return
        sock.sendto(message, (TARGET_IP, TARGET_PORT))
        print(f"[{direction}] Kurzor opustil obrazovku, odeslán signál na {TARGET_IP}")
    except Exception as e:
        print(f"Chyba při odesílání síťového paketu: {e}")
    finally:
        sock.close()

def on_move(x, y):
    """Sleduje pohyb myši a detekuje náraz do okraje obrazovky"""
    # Detekce pravého okraje
    if x >= SCREEN_WIDTH - 5:
        send_edge_crossing_signal("RIGHT")
    # Detekce levého okraje
    elif x <= 5:
        send_edge_crossing_signal("LEFT")
    # Detekce horního okraje
    elif y <= 5:
        send_edge_crossing_signal("TOP")
    # Detekce dolního okraje
    elif y >= SCREEN_HEIGHT - 5:
        send_edge_crossing_signal("BOTTOM")

def start_mouse_listener():
    print("Spouštím sledování myši (Virtual KVM Bridge)...")
    print("Pohybujte myší k okrajům obrazovky. Ukončete pomocí Ctrl+C.")
    
    # Spuštění posluchače myši na pozadí
    with mouse.Listener(on_move=on_move) as listener:
        listener.join()

if __name__ == "__main__":
    # Před spuštěním je nutné nainstalovat knihovnu: pip install pynput
    try:
        start_mouse_listener()
    except KeyboardInterrupt:
        print("\nSledování myši ukončeno.")
