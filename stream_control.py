"""Host-side ovládání pro WebRTC DataChannel: myš, klávesnice, schránka, soubory.

Klient posílá JSON zprávy; host je aplikuje na lokální systém.
Schránku v produkci řeší RustDesk — Vibe sync je vypnutý (VIBE_CLIPBOARD_ENABLED).
"""

from __future__ import annotations

import base64
import hashlib
import io
import sys
import threading
import time
from pathlib import Path
from typing import Any

import stream_log

DROP_DIR_NAME = "MonitorDrops"
CLIP_MAX_CHARS = 40_000
CLIP_IMG_MAX_BYTES = 12 * 1024 * 1024
FILE_PROGRESS_EVERY = 256_000
# Schránka = RustDesk. Vibe WebRTC clipboard sync nechat vypnutý.
VIBE_CLIPBOARD_ENABLED = False

_FILE_LOCK = threading.Lock()
_OPEN_FILES: dict[str, dict[str, Any]] = {}
_OPEN_IMAGES: dict[str, dict[str, Any]] = {}
_OPTIONS: dict[str, bool] = {
    "show_cursor": True,
    "input_fx": True,
}
_LAST_INPUT: dict[Any, float] = {}
_AX_WARNED = False
_SUPPRESS_MM_UNTIL = 0.0
_MM_SUPPRESS_SEC = 0.35
_CLIP_SUPPRESS_UNTIL = 0.0
_CLIP_SUPPRESS_SEC = 1.2
_CLIP_LOCK = threading.Lock()
_LAST_APPLIED_FP = ""
_CLIP_FILE_BATCH: list[str] = []
_CLIP_FILE_BATCH_DEADLINE = 0.0
_CLIP_FILE_BATCH_TIMER: threading.Timer | None = None

MAC_AX_HINT = (
    "Na Macu chybí Zpřístupnění pro ovládání z Windows.\n"
    "Nastavení → Soukromí a zabezpečení → Zpřístupnění → zapni přepínač u:\n"
    "  • Terminal (když spouštíš ./spustit.command), nebo\n"
    "  • python / Python (cesta níž).\n"
    "Pak Vibe úplně ukonči a spusť znovu."
)


def mac_accessibility_trusted(*, prompt: bool = False) -> bool:
    """True = proces smí posílat CGEvent (klik/klávesy) do jiných app."""
    if sys.platform != "darwin":
        return True
    try:
        import ctypes
        import ctypes.util

        # HIServices žije pod ApplicationServices.
        candidates = [
            "/System/Library/Frameworks/ApplicationServices.framework/Frameworks/"
            "HIServices.framework/HIServices",
            ctypes.util.find_library("ApplicationServices"),
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices",
        ]
        lib = None
        for path in candidates:
            if not path:
                continue
            try:
                lib = ctypes.CDLL(path)
                if hasattr(lib, "AXIsProcessTrusted"):
                    break
            except OSError:
                lib = None
        if lib is None:
            return False
        if prompt and hasattr(lib, "AXIsProcessTrustedWithOptions"):
            cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
            cf.CFStringCreateWithCString.restype = ctypes.c_void_p
            cf.CFStringCreateWithCString.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_uint32,
            ]
            cf.CFDictionaryCreate.restype = ctypes.c_void_p
            cf.CFBooleanGetTypeID  # keep ref
            # kAXTrustedCheckOptionPrompt ≈ "AXTrustedCheckOptionPrompt"
            key = cf.CFStringCreateWithCString(
                None, b"AXTrustedCheckOptionPrompt", 0x08000100
            )
            # kCFBooleanTrue
            kCFBooleanTrue = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
            keys = (ctypes.c_void_p * 1)(key)
            vals = (ctypes.c_void_p * 1)(ctypes.cast(kCFBooleanTrue, ctypes.c_void_p))
            cf.CFDictionaryCreate.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            opts = cf.CFDictionaryCreate(None, keys, vals, 1, None, None)
            lib.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
            lib.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
            return bool(lib.AXIsProcessTrustedWithOptions(opts))
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception as error:
        print(f"AX check: {error}")
        return False


def ensure_mac_accessibility() -> bool:
    """Vyžádej dialog Zpřístupnění + vypiš přesnou cestu k pythonu."""
    if sys.platform != "darwin":
        return True
    trusted = mac_accessibility_trusted(prompt=True)
    exe = sys.executable
    print(f"Mac Zpřístupnění: {'OK' if trusted else 'CHYBÍ'} · {exe}")
    if not trusted:
        print(MAC_AX_HINT)
        try:
            import subprocess

            subprocess.run(
                [
                    "open",
                    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
                ],
                check=False,
            )
        except Exception:
            pass
    return trusted


def _warn_mac_ax_once() -> None:
    global _AX_WARNED
    if _AX_WARNED or sys.platform != "darwin":
        return
    if mac_accessibility_trusted(prompt=False):
        return
    _AX_WARNED = True
    print(MAC_AX_HINT)
    print(f"Python: {sys.executable}")


def set_input_options(*, show_cursor: bool | None = None, input_fx: bool | None = None) -> None:
    if show_cursor is not None:
        _OPTIONS["show_cursor"] = bool(show_cursor)
    if input_fx is not None:
        _OPTIONS["input_fx"] = bool(input_fx)


def input_option(name: str, default: bool = True) -> bool:
    return bool(_OPTIONS.get(name, default))


def drop_directory() -> Path:
    home = Path.home()
    desktop = home / "Desktop"
    base = desktop if desktop.is_dir() else home
    path = base / DROP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def screen_size() -> tuple[int, int]:
    if sys.platform == "darwin":
        try:
            import ctypes
            import ctypes.util

            cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
            cg.CGMainDisplayID.restype = ctypes.c_uint32
            cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
            cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
            cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
            cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
            did = cg.CGMainDisplayID()
            return int(cg.CGDisplayPixelsWide(did)), int(cg.CGDisplayPixelsHigh(did))
        except Exception:
            return 1920, 1080
    if sys.platform == "win32":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        except Exception:
            return 1920, 1080
    return 1920, 1080


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _cg_point_type():
    import ctypes

    class CGPoint(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    return CGPoint


def cursor_norm() -> tuple[float, float, bool]:
    """Normovaná pozice systémového kurzoru + viditelnost."""
    width, height = screen_size()
    if width <= 1 or height <= 1:
        return 0.5, 0.5, False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        pt = POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return 0.5, 0.5, False
        return _clamp01(pt.x / (width - 1)), _clamp01(pt.y / (height - 1)), True
    if sys.platform == "darwin":
        import ctypes
        import ctypes.util

        CGPoint = _cg_point_type()
        cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        cg.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg.CGEventGetLocation.restype = CGPoint
        ev = cg.CGEventCreate(None)
        if not ev:
            return 0.5, 0.5, False
        try:
            loc = cg.CGEventGetLocation(ev)
            return (
                _clamp01(loc.x / (width - 1)),
                _clamp01(loc.y / (height - 1)),
                True,
            )
        finally:
            cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease(ev)
    return 0.5, 0.5, False


def overlay_cursor_bgr(bgr) -> Any:
    """Nakresli jednoduchý kurzor do snímku (DXGI/CG kurzor neobsahují)."""
    if not input_option("show_cursor", True):
        return bgr
    if bgr is None or not hasattr(bgr, "shape"):
        return bgr
    h, w = bgr.shape[:2]
    nx, ny, visible = cursor_norm()
    if not visible:
        return bgr
    x = int(round(nx * (w - 1)))
    y = int(round(ny * (h - 1)))
    # Klasická šipka 11×17
    tip = [
        (0, 0),
        (0, 14),
        (3, 11),
        (6, 16),
        (8, 15),
        (5, 10),
        (10, 10),
    ]
    out = bgr
    # stín
    for ox, oy in tip:
        px, py = x + ox + 1, y + oy + 1
        if 0 <= px < w and 0 <= py < h:
            out[py, px] = (0, 0, 0)
    for ox, oy in tip:
        px, py = x + ox, y + oy
        if 0 <= px < w and 0 <= py < h:
            out[py, px] = (255, 255, 255)
    # vyplň tělo šipky
    for row in range(1, 10):
        for col in range(1, max(1, 9 - row)):
            px, py = x + col, y + row
            if 0 <= px < w and 0 <= py < h:
                out[py, px] = (240, 240, 240)
    return out


def move_pointer(nx: float, ny: float) -> None:
    nx, ny = _clamp01(nx), _clamp01(ny)
    width, height = screen_size()
    x = float(nx * (width - 1))
    y = float(ny * (height - 1))
    if sys.platform == "win32":
        import ctypes

        user32 = ctypes.windll.user32
        abs_x = int(round(nx * 65535))
        abs_y = int(round(ny * 65535))
        user32.mouse_event(0x0001 | 0x8000, abs_x, abs_y, 0, 0)
        return
    if sys.platform == "darwin":
        import ctypes
        import ctypes.util

        CGPoint = _cg_point_type()
        cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        # Warp + HID move event (klik jinak často „nesežere“ pozici).
        cg.CGWarpMouseCursorPosition.argtypes = [CGPoint]
        cg.CGWarpMouseCursorPosition(CGPoint(x, y))
        cg.CGAssociateMouseAndMouseCursorPosition.argtypes = [ctypes.c_bool]
        cg.CGAssociateMouseAndMouseCursorPosition(True)
        cg.CGEventSourceCreate.argtypes = [ctypes.c_uint32]
        cg.CGEventSourceCreate.restype = ctypes.c_void_p
        cg.CGEventCreateMouseEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            CGPoint,
            ctypes.c_uint32,
        ]
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        src = cg.CGEventSourceCreate(1)  # combined session
        ev = cg.CGEventCreateMouseEvent(src, 5, CGPoint(x, y), 0)  # mouse moved
        if ev:
            cg.CGEventPost(0, ev)  # HID tap
            cf.CFRelease(ev)
        if src:
            cf.CFRelease(src)


def _win_mouse_button(button: int, down: bool) -> None:
    import ctypes

    flags = {
        0: (0x0002, 0x0004),  # left
        1: (0x0020, 0x0040),  # middle
        2: (0x0008, 0x0010),  # right
    }.get(int(button), (0x0002, 0x0004))
    ctypes.windll.user32.mouse_event(flags[0] if down else flags[1], 0, 0, 0, 0)


def _mac_post_mouse(event_type: int, btn: int, x: float, y: float) -> bool:
    import ctypes
    import ctypes.util

    CGPoint = _cg_point_type()
    cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CGEventSourceCreate.argtypes = [ctypes.c_uint32]
    cg.CGEventSourceCreate.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        CGPoint,
        ctypes.c_uint32,
    ]
    cg.CGEventSetIntegerValueField.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int64,
    ]
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGWarpMouseCursorPosition.argtypes = [CGPoint]

    point = CGPoint(x, y)
    cg.CGWarpMouseCursorPosition(point)
    # Private state + combined session — některý z nich projde přes SIP/AX.
    posted = False
    for src_state in (1, 0):  # combinedSession, hidSystem
        src = cg.CGEventSourceCreate(src_state)
        ev = cg.CGEventCreateMouseEvent(src, event_type, point, btn)
        if ev:
            cg.CGEventSetIntegerValueField(ev, 1, 1)  # clickState
            for tap in (0, 1):  # HID, session
                cg.CGEventPost(tap, ev)
                posted = True
            cf.CFRelease(ev)
        if src:
            cf.CFRelease(src)
        if posted:
            break
    return posted


def _mac_mouse_button(button: int, down: bool, nx: float, ny: float) -> None:
    width, height = screen_size()
    x = float(nx * (width - 1))
    y = float(ny * (height - 1))
    # CGMouseButton: 0 left, 1 right, 2 center
    # Types: LDown=1 LUp=2 RDown=3 RUp=4 OtherDown=25 OtherUp=26
    btn = {0: 0, 2: 1, 1: 2}.get(int(button), 0)
    if int(button) == 0:
        event_type = 1 if down else 2
    elif int(button) == 2:
        event_type = 3 if down else 4
    else:
        event_type = 25 if down else 26
    if not _mac_post_mouse(event_type, btn, x, y):
        print("Mac mouse event se nepodařilo odeslat (Zpřístupnění?)")


def mouse_button(button: int, down: bool, nx: float = 0.5, ny: float = 0.5) -> None:
    nx, ny = _clamp01(nx), _clamp01(ny)
    if sys.platform == "win32":
        move_pointer(nx, ny)
        _win_mouse_button(button, down)
    elif sys.platform == "darwin":
        # Nevolej zvlášť move_pointer — dvojí warp kazí click gesture.
        _mac_mouse_button(button, down, nx, ny)


def mouse_wheel(delta: int) -> None:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.mouse_event(0x0800, 0, 0, int(delta), 0)
    elif sys.platform == "darwin":
        import ctypes
        import ctypes.util

        cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
        cg.CGEventCreateScrollWheelEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_int32,
        ]
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        # line unit=1, wheelCount=1
        ev = cg.CGEventCreateScrollWheelEvent(None, 1, 1, int(delta))
        if ev:
            cg.CGEventPost(0, ev)
            cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease(ev)


def _win_key(vk: int, down: bool) -> None:
    import ctypes

    flags = 0 if down else 0x0002
    ctypes.windll.user32.keybd_event(vk & 0xFF, 0, flags, 0)


_WIN_VK = {
    "Backspace": 0x08,
    "Tab": 0x09,
    "Enter": 0x0D,
    "Return": 0x0D,
    "Escape": 0x1B,
    "Esc": 0x1B,
    "Space": 0x20,
    " ": 0x20,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "End": 0x23,
    "Home": 0x24,
    "ArrowLeft": 0x25,
    "Left": 0x25,
    "ArrowUp": 0x26,
    "Up": 0x26,
    "ArrowRight": 0x27,
    "Right": 0x27,
    "ArrowDown": 0x28,
    "Down": 0x28,
    "Delete": 0x2E,
    "Meta": 0x5B,
    "MetaLeft": 0x5B,
    "MetaRight": 0x5C,
    "Control": 0x11,
    "ControlLeft": 0xA2,
    "ControlRight": 0xA3,
    "Alt": 0x12,
    "AltLeft": 0xA4,
    "AltRight": 0xA5,
    "Shift": 0x10,
    "ShiftLeft": 0xA0,
    "ShiftRight": 0xA1,
}


def _mac_key(key_code: int, down: bool) -> None:
    import ctypes
    import ctypes.util

    cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CGEventSourceCreate.argtypes = [ctypes.c_uint32]
    cg.CGEventSourceCreate.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint16,
        ctypes.c_bool,
    ]
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    src = cg.CGEventSourceCreate(1)
    ev = cg.CGEventCreateKeyboardEvent(src, key_code, down)
    if ev:
        cg.CGEventPost(0, ev)
        cg.CGEventPost(1, ev)
        cf.CFRelease(ev)
    if src:
        cf.CFRelease(src)


def _mac_unicode_key(char: str, down: bool) -> None:
    """Tisknutelný znak přes Unicode keyboard event (funguje i pro české znaky)."""
    if not char:
        return
    import ctypes
    import ctypes.util

    cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CGEventSourceCreate.argtypes = [ctypes.c_uint32]
    cg.CGEventSourceCreate.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint16,
        ctypes.c_bool,
    ]
    cg.CGEventKeyboardSetUnicodeString.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    src = cg.CGEventSourceCreate(1)
    ev = cg.CGEventCreateKeyboardEvent(src, 0, down)
    if ev:
        buf = ctypes.create_unicode_buffer(char)
        cg.CGEventKeyboardSetUnicodeString(ev, len(char), ctypes.cast(buf, ctypes.c_void_p))
        cg.CGEventPost(0, ev)
        cg.CGEventPost(1, ev)
        cf.CFRelease(ev)
    if src:
        cf.CFRelease(src)


# Qt key → Mac virtual key (subset)
_MAC_KEY = {
    "a": 0,
    "s": 1,
    "d": 2,
    "f": 3,
    "h": 4,
    "g": 5,
    "z": 6,
    "x": 7,
    "c": 8,
    "v": 9,
    "b": 11,
    "q": 12,
    "w": 13,
    "e": 14,
    "r": 15,
    "y": 16,
    "t": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "=": 24,
    "9": 25,
    "7": 26,
    "-": 27,
    "8": 28,
    "0": 29,
    "]": 30,
    "o": 31,
    "u": 32,
    "[": 33,
    "i": 34,
    "p": 35,
    "Enter": 36,
    "Return": 36,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "Tab": 48,
    " ": 49,
    "Space": 49,
    "`": 50,
    "Backspace": 51,
    "Escape": 53,
    "Esc": 53,
    "Meta": 55,
    "Shift": 56,
    "CapsLock": 57,
    "Alt": 58,
    "Control": 59,
    "ArrowLeft": 123,
    "ArrowRight": 124,
    "ArrowDown": 125,
    "ArrowUp": 126,
    "Delete": 117,
    "Home": 115,
    "End": 119,
    "PageUp": 116,
    "PageDown": 121,
}


def key_event(key: str, down: bool, code: str | None = None) -> None:
    text = str(key or "")
    name = str(code or text)
    if sys.platform == "win32":
        vk = _WIN_VK.get(name) or _WIN_VK.get(text)
        if vk is None and len(text) == 1:
            vk = ctypes_windll_vk(text)
        if vk is not None:
            _win_key(int(vk), down)
        return
    if sys.platform == "darwin":
        special = _MAC_KEY.get(name) or _MAC_KEY.get(text)
        if special is None and len(text) == 1 and text.lower() in _MAC_KEY and text.isalpha():
            # Velká písmena: shift+keycode je křehké → unicode
            _mac_unicode_key(text, down)
            return
        if special is not None and not (len(text) == 1 and text.isalpha() and text.isupper()):
            _mac_key(int(special), down)
            return
        if len(text) == 1:
            _mac_unicode_key(text, down)
            return
        lower = _MAC_KEY.get(text.lower()) if text else None
        if lower is not None:
            _mac_key(int(lower), down)


def ctypes_windll_vk(char: str) -> int | None:
    import ctypes

    if len(char) != 1:
        return None
    vk = ctypes.windll.user32.VkKeyScanW(ord(char))
    if vk == -1:
        return None
    return vk & 0xFF


def suppress_clipboard_echo(seconds: float | None = None) -> None:
    global _CLIP_SUPPRESS_UNTIL
    _CLIP_SUPPRESS_UNTIL = time.monotonic() + (
        _CLIP_SUPPRESS_SEC if seconds is None else float(seconds)
    )


def clipboard_echo_suppressed() -> bool:
    return time.monotonic() < _CLIP_SUPPRESS_UNTIL


def note_applied_clipboard_fp(fp: str) -> None:
    global _LAST_APPLIED_FP
    if fp:
        _LAST_APPLIED_FP = fp


def take_applied_clipboard_fp() -> str:
    """Vrať a vymaž fingerprint naposledy aplikované vzdálené schránky."""
    global _LAST_APPLIED_FP
    fp = _LAST_APPLIED_FP
    _LAST_APPLIED_FP = ""
    return fp


def get_clipboard_text() -> str:
    if sys.platform == "win32":
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        CF_UNICODETEXT = 13
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    if sys.platform == "darwin":
        try:
            import subprocess

            return subprocess.check_output(
                ["pbpaste"], text=True, stderr=subprocess.DEVNULL
            )
        except Exception:
            return ""
    return ""


def set_clipboard_text(text: str) -> None:
    data = str(text or "")
    if sys.platform == "win32":
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        if not user32.OpenClipboard(None):
            return
        try:
            user32.EmptyClipboard()
            encoded = data.encode("utf-16-le") + b"\x00\x00"
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not handle:
                return
            ptr = kernel32.GlobalLock(handle)
            ctypes.memmove(ptr, encoded, len(encoded))
            kernel32.GlobalUnlock(handle)
            user32.SetClipboardData(CF_UNICODETEXT, handle)
        finally:
            user32.CloseClipboard()
        return
    if sys.platform == "darwin":
        try:
            import subprocess

            subprocess.run(
                ["pbcopy"],
                input=data,
                text=True,
                check=False,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def _png_soft_limit(png: bytes) -> bytes:
    """Zmenši / zkomprimuj PNG nad soft limitem; jinak vrať beze změny."""
    if len(png) <= CLIP_IMG_MAX_BYTES:
        return png
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(png))
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA")
        quality_steps = [(0.85, 85), (0.7, 75), (0.5, 65), (0.35, 55)]
        for scale, _q in quality_steps:
            w = max(1, int(img.width * scale))
            h = max(1, int(img.height * scale))
            resized = img.resize((w, h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            # JPEG často menší; pro schránku ale držíme PNG kvůli alphě.
            resized.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
            if len(data) <= CLIP_IMG_MAX_BYTES:
                return data
        buf = io.BytesIO()
        img.resize((max(1, img.width // 4), max(1, img.height // 4))).save(
            buf, format="PNG", optimize=True
        )
        return buf.getvalue()
    except Exception:
        return png[:CLIP_IMG_MAX_BYTES]


def _read_clipboard_via_pil() -> dict[str, Any] | None:
    try:
        from PIL import ImageGrab
    except Exception:
        return None
    try:
        grabbed = ImageGrab.grabclipboard()
    except Exception:
        return None
    if grabbed is None:
        return None
    if isinstance(grabbed, list):
        paths = [str(Path(p).resolve()) for p in grabbed if p and Path(p).exists()]
        if paths:
            return {"kind": "files", "paths": paths}
        return None
    try:
        buf = io.BytesIO()
        img = grabbed
        if getattr(img, "mode", "") not in ("RGB", "RGBA"):
            img = img.convert("RGBA")
        img.save(buf, format="PNG")
        png = _png_soft_limit(buf.getvalue())
        if png:
            return {"kind": "image", "png": png}
    except Exception:
        return None
    return None


def _win_clipboard_files() -> list[str]:
    import ctypes

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    CF_HDROP = 15
    if not user32.OpenClipboard(None):
        return []
    try:
        handle = user32.GetClipboardData(CF_HDROP)
        if not handle:
            return []
        count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
        paths: list[str] = []
        buf = ctypes.create_unicode_buffer(1024)
        for index in range(int(count)):
            needed = shell32.DragQueryFileW(handle, index, None, 0)
            if needed <= 0:
                continue
            if needed + 1 > len(buf):
                buf = ctypes.create_unicode_buffer(needed + 1)
            shell32.DragQueryFileW(handle, index, buf, needed + 1)
            path = buf.value
            if path and Path(path).exists():
                paths.append(str(Path(path).resolve()))
        return paths
    finally:
        user32.CloseClipboard()


def _win_set_clipboard_files(paths: list[str]) -> bool:
    import ctypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_HDROP = 15
    GMEM_MOVEABLE = 0x0002
    drop_files = [str(Path(p).resolve()) for p in paths if p and Path(p).exists()]
    if not drop_files:
        return False
    # DROPFILES + double-null-terminated list of UTF-16 paths.
    offset = 20  # sizeof(DROPFILES) with fWide=1
    payload = ("\0".join(drop_files) + "\0\0").encode("utf-16-le")
    total = offset + len(payload)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, total)
    if not handle:
        return False
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        return False
    try:
        ctypes.memset(ptr, 0, total)
        # pFiles, pt.x, pt.y, fNC, fWide
        ctypes.c_uint32.from_address(ptr).value = offset
        ctypes.c_int32.from_address(ptr + 16).value = 1  # fWide
        ctypes.memmove(ptr + offset, payload, len(payload))
    finally:
        kernel32.GlobalUnlock(handle)
    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(handle)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_HDROP, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _win_set_clipboard_png(png: bytes) -> bool:
    import ctypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    GMEM_MOVEABLE = 0x0002
    fmt = user32.RegisterClipboardFormatW("PNG")
    if not fmt or not png:
        return False
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(png))
    if not handle:
        return False
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        return False
    try:
        ctypes.memmove(ptr, png, len(png))
    finally:
        kernel32.GlobalUnlock(handle)
    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(handle)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(fmt, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _mac_set_clipboard_png(png: bytes) -> bool:
    try:
        import AppKit
        from Foundation import NSData

        data = NSData.dataWithBytes_length_(png, len(png))
        image = AppKit.NSImage.alloc().initWithData_(data)
        if image is None:
            raise RuntimeError("NSImage")
        pb = AppKit.NSPasteboard.generalPasteboard()
        pb.clearContents()
        return bool(pb.writeObjects_([image]))
    except Exception:
        pass
    import subprocess
    import tempfile

    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(png)
            tmp_path = tmp.name
        script = (
            f'set the clipboard to (read (POSIX file "{tmp_path}") as «class PNGf»)'
        )
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        Path(tmp_path).unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _mac_set_clipboard_files(paths: list[str]) -> bool:
    existing = [str(Path(p).resolve()) for p in paths if p and Path(p).exists()]
    if not existing:
        return False
    try:
        import AppKit
        from Foundation import NSURL

        urls = [NSURL.fileURLWithPath_(p) for p in existing]
        pb = AppKit.NSPasteboard.generalPasteboard()
        pb.clearContents()
        return bool(pb.writeObjects_(urls))
    except Exception:
        pass
    import subprocess

    try:
        # osascript zvládne spolehlivě spíš 1 soubor
        script = f'set the clipboard to (POSIX file "{existing[0]}")'
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def _mac_clipboard_files() -> list[str]:
    try:
        import AppKit
        from Foundation import NSURL

        pb = AppKit.NSPasteboard.generalPasteboard()
        items = pb.readObjectsForClasses_options_([NSURL], None)
        paths: list[str] = []
        if items:
            for url in items:
                try:
                    path = str(url.path())
                except Exception:
                    continue
                if path and Path(path).exists():
                    paths.append(str(Path(path).resolve()))
        if paths:
            return paths
    except Exception:
        pass
    import subprocess

    script = (
        "try\n"
        "  set out to \"\"\n"
        "  set theItems to the clipboard\n"
        "  if class of theItems is list then\n"
        "    repeat with anItem in theItems\n"
        "      try\n"
        "        set out to out & (POSIX path of (anItem as alias)) & linefeed\n"
        "      end try\n"
        "    end repeat\n"
        "  else\n"
        "    try\n"
        "      set out to POSIX path of (theItems as alias)\n"
        "    end try\n"
        "  end if\n"
        "  return out\n"
        "end try\n"
        "return \"\""
    )
    try:
        raw = subprocess.check_output(
            ["osascript", "-e", script],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return []
    paths = []
    for line in (raw or "").splitlines():
        path = line.strip()
        if path and Path(path).exists():
            paths.append(str(Path(path).resolve()))
    return paths


def clipboard_fingerprint(snap: dict[str, Any] | None) -> str:
    if not snap:
        return ""
    kind = str(snap.get("kind") or "")
    if kind == "text":
        text = str(snap.get("text") or "")
        return "t:" + hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:20]
    if kind == "image":
        png = snap.get("png") or b""
        if isinstance(png, str):
            png = png.encode("latin1", errors="ignore")
        return "i:" + hashlib.sha256(png).hexdigest()[:20]
    if kind == "files":
        parts: list[str] = []
        for path in snap.get("paths") or []:
            p = Path(str(path))
            try:
                st = p.stat()
                parts.append(f"{p.resolve()}:{st.st_size}:{int(st.st_mtime)}")
            except Exception:
                parts.append(str(path))
        blob = "|".join(parts)
        return "f:" + hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()[:20]
    return ""


def read_clipboard_snapshot() -> dict[str, Any] | None:
    """Aktuální obsah schránky: files > image > text."""
    with _CLIP_LOCK:
        if sys.platform == "win32":
            try:
                files = _win_clipboard_files()
                if files:
                    return {"kind": "files", "paths": files}
            except Exception:
                pass
        elif sys.platform == "darwin":
            try:
                files = _mac_clipboard_files()
                if files:
                    return {"kind": "files", "paths": files}
            except Exception:
                pass

        pil_snap = _read_clipboard_via_pil()
        if pil_snap is not None:
            if pil_snap.get("kind") == "files":
                return pil_snap
            if pil_snap.get("kind") == "image":
                return pil_snap

        text = get_clipboard_text()
        if text:
            if len(text) > CLIP_MAX_CHARS:
                text = text[:CLIP_MAX_CHARS]
            return {"kind": "text", "text": text}
        return None


def apply_clipboard_snapshot(snap: dict[str, Any] | None) -> bool:
    """Nastav lokální schránku. Potlačí echo sync na chvíli."""
    if not snap:
        return False
    kind = str(snap.get("kind") or "")
    suppress_clipboard_echo()
    applied: dict[str, Any] | None = None
    with _CLIP_LOCK:
        if kind == "text":
            text = str(snap.get("text") or "")
            set_clipboard_text(text)
            applied = {"kind": "text", "text": text}
            stream_log.event("clip_apply", f"text len={len(text)}")
            stream_log.tick("rx_clip")
        elif kind == "image":
            png = snap.get("png") or b""
            if isinstance(png, str):
                try:
                    png = base64.b64decode(png, validate=False)
                except Exception:
                    png = b""
            if not png:
                return False
            png = _png_soft_limit(bytes(png))
            ok = False
            if sys.platform == "win32":
                ok = _win_set_clipboard_png(png)
            elif sys.platform == "darwin":
                ok = _mac_set_clipboard_png(png)
            stream_log.event("clip_apply", f"image bytes={len(png)} ok={ok}")
            stream_log.tick("rx_clip")
            if not ok:
                return False
            applied = {"kind": "image", "png": png}
        elif kind == "files":
            paths = [str(p) for p in (snap.get("paths") or []) if p]
            existing = [p for p in paths if Path(p).exists()]
            if not existing:
                return False
            ok = False
            if sys.platform == "win32":
                ok = _win_set_clipboard_files(existing)
            elif sys.platform == "darwin":
                ok = _mac_set_clipboard_files(existing)
            stream_log.event("clip_apply", f"files n={len(existing)} ok={ok}")
            stream_log.tick("rx_clip")
            if not ok:
                return False
            applied = {"kind": "files", "paths": existing}
        else:
            return False
    if applied is not None:
        note_applied_clipboard_fp(clipboard_fingerprint(applied))
        return True
    return False


def _flush_clipboard_file_batch() -> None:
    global _CLIP_FILE_BATCH, _CLIP_FILE_BATCH_TIMER
    with _FILE_LOCK:
        paths = [p for p in _CLIP_FILE_BATCH if Path(p).exists()]
        _CLIP_FILE_BATCH = []
        _CLIP_FILE_BATCH_TIMER = None
    if paths:
        apply_clipboard_snapshot({"kind": "files", "paths": paths})


def _queue_clipboard_file(path: str) -> None:
    """Víc souborů ze schránky přijde postupně — spoj do jedné aplikace."""
    global _CLIP_FILE_BATCH, _CLIP_FILE_BATCH_DEADLINE, _CLIP_FILE_BATCH_TIMER
    with _FILE_LOCK:
        _CLIP_FILE_BATCH.append(str(path))
        _CLIP_FILE_BATCH_DEADLINE = time.monotonic() + 0.8
        if _CLIP_FILE_BATCH_TIMER is not None:
            try:
                _CLIP_FILE_BATCH_TIMER.cancel()
            except Exception:
                pass
        timer = threading.Timer(0.85, _flush_clipboard_file_batch)
        timer.daemon = True
        _CLIP_FILE_BATCH_TIMER = timer
        timer.start()


def handle_clip_image_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Sestav PNG ze clip_img_* a aplikuj do schránky."""
    kind = str(msg.get("t") or "")
    img_id = str(msg.get("id") or "")
    if not img_id:
        return None
    with _FILE_LOCK:
        if kind == "clip_img_meta":
            size = int(msg.get("size") or 0)
            _OPEN_IMAGES[img_id] = {
                "size": size,
                "received": 0,
                "buf": bytearray(),
                "seq": msg.get("seq"),
            }
            return {"t": "clip_img_ack", "id": img_id, "ok": True}
        entry = _OPEN_IMAGES.get(img_id)
        if entry is None:
            return {"t": "clip_img_ack", "id": img_id, "ok": False, "error": "unknown id"}
        if kind == "clip_img_chunk":
            raw = base64.b64decode(str(msg.get("data") or ""), validate=False)
            entry["buf"].extend(raw)
            entry["received"] += len(raw)
            return None
        if kind == "clip_img_done":
            png = bytes(entry["buf"])
            _OPEN_IMAGES.pop(img_id, None)
            ok = apply_clipboard_snapshot({"kind": "image", "png": png})
            return {
                "t": "clip_img_ack",
                "id": img_id,
                "ok": ok,
                "done": True,
                "bytes": len(png),
            }
    return None


def handle_file_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Zpracuj file_meta / file_chunk / file_done. Vrátí volitelnou odpověď."""
    kind = str(msg.get("t") or "")
    file_id = str(msg.get("id") or "")
    if not file_id:
        return None
    queue_clip_path: str | None = None
    reply: dict[str, Any] | None = None
    with _FILE_LOCK:
        if kind == "file_meta":
            name = Path(str(msg.get("name") or "soubor")).name
            size = int(msg.get("size") or 0)
            purpose = str(msg.get("purpose") or "drop")
            dest = drop_directory() / name
            if dest.exists():
                stem, suffix = dest.stem, dest.suffix
                dest = drop_directory() / f"{stem}-{int(time.time())}{suffix}"
            _OPEN_FILES[file_id] = {
                "path": dest,
                "size": size,
                "received": 0,
                "acked": 0,
                "purpose": purpose,
                "fh": open(dest, "wb"),
            }
            stream_log.event("file_meta", f"{name} size={size} purpose={purpose}")
            return {
                "t": "file_ack",
                "id": file_id,
                "ok": True,
                "path": str(dest),
                "received": 0,
                "size": size,
            }
        entry = _OPEN_FILES.get(file_id)
        if entry is None:
            return {"t": "file_ack", "id": file_id, "ok": False, "error": "unknown id"}
        if kind == "file_chunk":
            raw = base64.b64decode(str(msg.get("data") or ""), validate=False)
            entry["fh"].write(raw)
            entry["received"] += len(raw)
            stream_log.tick("file_bytes")
            if entry["received"] - int(entry.get("acked") or 0) >= FILE_PROGRESS_EVERY:
                entry["acked"] = entry["received"]
                return {
                    "t": "file_ack",
                    "id": file_id,
                    "ok": True,
                    "received": entry["received"],
                    "size": entry["size"],
                    "path": str(entry["path"]),
                }
            return None
        if kind == "file_done":
            try:
                entry["fh"].close()
            except Exception:
                pass
            path = entry["path"]
            purpose = str(entry.get("purpose") or "drop")
            received = int(entry.get("received") or 0)
            size = entry.get("size") or received
            _OPEN_FILES.pop(file_id, None)
            stream_log.event("file_done", f"{Path(path).name} bytes={received}")
            reply = {
                "t": "file_ack",
                "id": file_id,
                "ok": True,
                "done": True,
                "path": str(path),
                "bytes": received,
                "received": received,
                "size": size,
                "purpose": purpose,
            }
            if (
                VIBE_CLIPBOARD_ENABLED
                and purpose == "clipboard"
                and Path(path).exists()
            ):
                queue_clip_path = str(path)
    if queue_clip_path:
        _queue_clipboard_file(queue_clip_path)
    return reply


def _dedupe_input(kind: str, msg: dict[str, Any]) -> bool:
    """True = přeskoč (duplicitní paket z obou DataChannelů)."""
    token = (
        kind,
        msg.get("b"),
        round(float(msg.get("x", 0) or 0), 3),
        round(float(msg.get("y", 0) or 0), 3),
        msg.get("k"),
        msg.get("code"),
    )
    now = time.monotonic()
    prev = _LAST_INPUT.get(token)
    _LAST_INPUT[token] = now
    return prev is not None and (now - prev) < 0.08


def handle_control_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Aplikuj vstupní / schránkovou / souborovou zprávu. Vrátí odpověď nebo None."""
    global _SUPPRESS_MM_UNTIL
    kind = str(msg.get("t") or "")
    if kind == "mm":
        # Po pravém kliku krátce ignoruj pohyb — jinak Windows hned zavře menu.
        if time.monotonic() < _SUPPRESS_MM_UNTIL:
            stream_log.tick("rx_mm_suppress")
            return None
        stream_log.tick("rx_mm")
        t0 = time.perf_counter()
        move_pointer(float(msg.get("x", 0.5)), float(msg.get("y", 0.5)))
        dt_ms = (time.perf_counter() - t0) * 1000
        if dt_ms > 20:
            stream_log.tick("rx_mm_slow")
            stream_log.event("mm_slow", f"{dt_ms:.1f}ms")
        return None
    if kind in ("md", "mu", "kd", "ku", "mw"):
        if sys.platform == "darwin" and not mac_accessibility_trusted(prompt=False):
            _warn_mac_ax_once()
            stream_log.event("ax_missing", kind)
    if kind == "md":
        if _dedupe_input(kind, msg):
            stream_log.tick("rx_md_dedupe")
            return None
        stream_log.event("md", f"b={msg.get('b')} x={msg.get('x')} y={msg.get('y')}")
        stream_log.tick("rx_md")
        if int(msg.get("b", 0)) == 2:
            _SUPPRESS_MM_UNTIL = time.monotonic() + _MM_SUPPRESS_SEC
        t0 = time.perf_counter()
        mouse_button(
            int(msg.get("b", 0)),
            True,
            float(msg.get("x", 0.5)),
            float(msg.get("y", 0.5)),
        )
        dt_ms = (time.perf_counter() - t0) * 1000
        if dt_ms > 15:
            stream_log.event("md_slow", f"{dt_ms:.1f}ms")
        return None
    if kind == "mu":
        if _dedupe_input(kind, msg):
            stream_log.tick("rx_mu_dedupe")
            return None
        stream_log.tick("rx_mu")
        if int(msg.get("b", 0)) == 2:
            _SUPPRESS_MM_UNTIL = time.monotonic() + _MM_SUPPRESS_SEC
        mouse_button(
            int(msg.get("b", 0)),
            False,
            float(msg.get("x", 0.5)),
            float(msg.get("y", 0.5)),
        )
        return None
    if kind == "mw":
        stream_log.tick("rx_mw")
        mouse_wheel(int(msg.get("d", 0)))
        return None
    if kind in ("kd", "ku"):
        if _dedupe_input(kind, msg):
            stream_log.tick(f"rx_{kind}_dedupe")
            return None
        stream_log.event(kind, f"k={msg.get('k')!r} code={msg.get('code')!r}")
        stream_log.tick(f"rx_{kind}")
        key_event(str(msg.get("k") or ""), kind == "kd", str(msg.get("code") or "") or None)
        return None
    if kind in ("clip", "clip_get", "clip_img_meta", "clip_img_chunk", "clip_img_done"):
        if not VIBE_CLIPBOARD_ENABLED:
            return None
        if kind == "clip":
            text = str(msg.get("text") or "")
            if len(text) > CLIP_MAX_CHARS:
                text = text[:CLIP_MAX_CHARS]
            stream_log.event("clip", f"len={len(text)}")
            stream_log.tick("rx_clip")
            apply_clipboard_snapshot({"kind": "text", "text": text})
            return None
        if kind == "clip_get":
            snap = read_clipboard_snapshot()
            if snap and snap.get("kind") == "text":
                return {
                    "t": "clip",
                    "text": str(snap.get("text") or ""),
                    "seq": msg.get("seq"),
                }
            return {"t": "clip", "text": get_clipboard_text(), "seq": msg.get("seq")}
        return handle_clip_image_message(msg)
    if kind in ("file_meta", "file_chunk", "file_done"):
        return handle_file_message(msg)
    return None
