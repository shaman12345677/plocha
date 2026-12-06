import json
import os
import socket
import sys
from pathlib import Path

from pynput import mouse, keyboard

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

SCREEN_WIDTH = 3440
SCREEN_HEIGHT = 1440

# Příznak, zda je myš aktuálně "přepnutá" na druhý počítač
# (pro zjednodušení posíláme klávesy vždy, nebo lze ohraničit stavem)
remote_active = False

def send_packet(data_str):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(data_str.encode('utf-8'), (TARGET_IP, TARGET_PORT))
    except Exception as e:
        print(f"Chyba sítě: {e}")
    finally:
        sock.close()

def on_move(x, y):
    global remote_active
    if x >= SCREEN_WIDTH - 5:
        remote_active = True
        send_packet("EDGE_CROSS:RIGHT")
    elif x <= 5:
        remote_active = False
        send_packet("EDGE_CROSS:LEFT")

# Sledování klávesnice
def on_press(key):
    try:
        # Získání znaku nebo názvu speciální klávesy
        k = key.char if hasattr(key, 'char') and key.char else str(key)
        send_packet(f"KEY_DOWN:{k}")
    except Exception as e:
        pass

def on_release(key):
    try:
        k = key.char if hasattr(key, 'char') and key.char else str(key)
        send_packet(f"KEY_UP:{k}")
    except Exception as e:
        pass

if __name__ == "__main__":
    print("Spouštím odesílač myši a klávesnice...")
    
    # Spustíme posluchače v pozadí
    mouse_listener = mouse.Listener(on_move=on_move)
    keyboard_listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    
    mouse_listener.start()
    keyboard_listener.start()
    
    try:
        mouse_listener.join()
        keyboard_listener.join()
    except KeyboardInterrupt:
        print("Ukončeno.")
