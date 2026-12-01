"""Plovoucí seznam zařízení a přepínání vstupu monitoru. Klik na jméno otevře náhled.

Spuštění: python3 main.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path


def _link_or_copy(source: Path, target: Path):
    import os

    if target.exists() and target.stat().st_size == source.stat().st_size:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    try:
        os.link(source, target)
    except OSError:
        import shutil

        shutil.copy2(source, target)


def _stage_qt_dlls(root: Path, dest: Path) -> Path:
    """qwindows.dll načte své knihovny jen ze své složky, PATH nestačí."""
    platforms = dest / "platforms"
    platforms.mkdir(parents=True, exist_ok=True)
    bin_dir = root / "bin"
    if bin_dir.is_dir():
        for dll in bin_dir.glob("*.dll"):
            _link_or_copy(dll, dest / dll.name)
            _link_or_copy(dll, platforms / dll.name)
    for dll in (root / "plugins" / "platforms").glob("*.dll"):
        _link_or_copy(dll, platforms / dll.name)
    return platforms


def _unblock_windows_dlls(folder: Path):
    """Soubory z iCloudu mívají zámek, kvůli kterému Windows knihovnu nenačte."""
    import subprocess

    command = (
        "Get-ChildItem -LiteralPath "
        + "'" + str(folder).replace("'", "''") + "'"
        + " -Recurse -Include *.dll,*.pyd -ErrorAction SilentlyContinue | Unblock-File"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _try_load_qwindows(platforms: Path):
    import ctypes
    import os

    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(platforms))
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(platforms)
    os.environ["PATH"] = str(platforms) + os.pathsep + os.environ.get("PATH", "")
    ctypes.WinDLL(str(platforms / "qwindows.dll"))


def _bootstrap_windows_qt():
    """Qt na Windows nenačte qwindows.dll, dokud knihovny neleží na místním disku."""
    if sys.platform != "win32":
        return
    import os

    # PyInstaller portable: Qt je uvnitř _internal, ne ve venv Layout.
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        candidates = [
            base / "PyQt6" / "Qt6",
            Path(sys.executable).resolve().parent / "_internal" / "PyQt6" / "Qt6",
            Path(sys.executable).resolve().parent / "PyQt6" / "Qt6",
        ]
        root = next(
            (
                cand
                for cand in candidates
                if (cand / "plugins" / "platforms" / "qwindows.dll").is_file()
            ),
            None,
        )
        if root is None:
            os.environ.setdefault(
                "QT_PLUGIN_PATH",
                str(base / "PyQt6" / "Qt6" / "plugins"),
            )
            return
        os.environ["QT_PLUGIN_PATH"] = str(root / "plugins")
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(root / "plugins" / "platforms")
        os.environ["PATH"] = str(root / "bin") + os.pathsep + os.environ.get("PATH", "")
        try:
            _try_load_qwindows(root / "plugins" / "platforms")
        except OSError as error:
            print(f"Qt (portable): {error}")
            print(f"Hledáno: {root}")
            raise SystemExit(1) from error
        return

    candidates = [
        Path(sys.prefix) / "Lib" / "site-packages" / "PyQt6" / "Qt6",
        Path(sys.prefix) / "lib" / "site-packages" / "PyQt6" / "Qt6",
    ]
    root = next((path for path in candidates if path.is_dir()), None)
    if root is None:
        print("PyQt6 na Windows není nainstalované. Spusť znovu spustit.bat.")
        raise SystemExit(1)

    plugin = root / "plugins" / "platforms" / "qwindows.dll"
    if not plugin.is_file():
        names = ", ".join(os.listdir(plugin.parent)) if plugin.parent.is_dir() else "složka neexistuje"
        print(f"Chybí {plugin}")
        print(f"Ve složce platforms je: {names}")
        raise SystemExit(1)

    scripts = Path(sys.prefix) / "Scripts"
    (scripts / "qt.conf").write_text(
        "[Paths]\n"
        "Prefix = ../Lib/site-packages/PyQt6/Qt6\n"
        "Plugins = plugins\n"
        "Binaries = bin\n"
        "LibraryExecutables = bin\n",
        encoding="ascii",
    )
    os.environ["QT_PLUGIN_PATH"] = str(root / "plugins")
    staged = _stage_qt_dlls(root, scripts)
    try:
        _try_load_qwindows(staged)
        return
    except OSError as first_error:
        print("Qt ve složce projektu nejde načíst, zkouším místní disk...")
        print(first_error)

    _unblock_windows_dlls(root)
    _unblock_windows_dlls(scripts)
    try:
        _try_load_qwindows(staged)
        return
    except OSError as second_error:
        print(second_error)

    local = os.environ.get("LOCALAPPDATA")
    if not local:
        print("Qt plugin qwindows.dll se nepodařilo načíst.")
        raise SystemExit(1)
    cache = Path(local) / "vibe-plocha" / "qt"
    cached = _stage_qt_dlls(root, cache)
    _unblock_windows_dlls(cache)
    os.environ["QT_PLUGIN_PATH"] = str(cache)
    try:
        _try_load_qwindows(cached)
    except OSError as error:
        print("Qt plugin qwindows.dll se nepodařilo načíst.")
        print(error)
        print("Spusť znovu spustit.bat. Prostředí se vytvoří na místním disku.")
        raise SystemExit(1)


_bootstrap_windows_qt()


def _app_dir() -> Path:
    """Složka s daty app (zdroj nebo PyInstaller _MEIPASS / vedle exe)."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _resource_path(*parts: str) -> Path:
    return _app_dir().joinpath(*parts)


from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
)

import input_sync
import monitors
import rustdesk_bridge
import stream_control
import stream_rtc
import update_check
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "Monitor"
APP_VERSION = "1.0.11"

STREAM_SIZE = QSize(720, 405)
STREAM_EDGE = 6
STREAM_RESOLUTIONS = (
    ("auto", "Auto (max 1920, ostrý obraz)"),
    ("1280", "Šířka 1280 px"),
    ("1920", "Šířka 1920 px"),
    ("2560", "Šířka 2560 px"),
    ("3840", "Šířka 3840 px"),
    ("native", "Nativní zdroj (pomalejší)"),
)
STREAM_FPS = (
    ("auto", "Auto (60 fps)"),
    ("60", "60 fps"),
    ("90", "90 fps"),
    ("120", "120 fps"),
)
STREAM_CODECS = (
    ("auto", "Auto (H.264 HW jako RustDesk)"),
    ("h264_hw", "H.264 HW (NVENC / VideoToolbox)"),
    ("h264", "H.264 software (libx264)"),
    ("vp8", "VP8"),
    ("vp9", "VP9"),
    ("av1", "AV1"),
)
STREAM_QUALITY = (
    ("best", "Nejlepší ostrost (výchozí)"),
    ("balanced", "Vyvážená"),
    ("speed", "Rychlost / nízká latence"),
)
STREAM_BITRATES = (
    ("auto", "Auto (podle rozlišení)"),
    ("4", "4 Mb/s"),
    ("8", "8 Mb/s"),
    ("12", "12 Mb/s"),
    ("15", "15 Mb/s"),
)
STREAM_CURSOR = (
    ("auto", "Auto"),
    ("small", "Malý"),
    ("normal", "Normální"),
    ("large", "Velký"),
)
INPUT_FX_STYLES = (
    ("flash", "Záblesk"),
    ("pulse", "Pulsující rámeček"),
    ("ripple", "Vlnění ze středu"),
    ("dim", "Ztmavení okraje"),
    ("beacon", "Maják v rohu"),
    ("none", "Žádný"),
)

SETTINGS_PATH = _resource_path("settings.json")
# U portable buildu drž settings vedle exe (zapisovatelné), ne v _internal.
if getattr(sys, "frozen", False):
    SETTINGS_PATH = Path(sys.executable).resolve().parent / "settings.json"

ACCENTS = ("#7AA2FF", "#3DDC97", "#C084FC", "#F0A202", "#F07178")

# Pevné pořadí slotů napříč všemi PC — LAN sync mapuje podle indexu.
CANONICAL_PC_NAMES = ("Admin-Pc", "Mac-Mini", "MacBook")
# Tovární síť / RustDesk (Admin-Pc → Mac-Mini → MacBook).
DEFAULT_RD_PASSWORD = "Shaman239181"
DEFAULT_RD_KEY = "F9eOaBTeT2ClRM8Lk+kbsSHlzfVlAsUJgmwFB39gbE8="
DEFAULT_DEVICE_HOSTS = ("10.0.2.12", "10.0.2.192", "10.0.2.24")
DEFAULT_DEVICE_RD_IDS = ("522318033", "373121269", "446568046")
DEFAULT_GH_TOKEN = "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"

DEFAULT_SETTINGS = {
    "accent": ACCENTS[0],
    "transparency": 0.28,
    "devices": [
        {
            "name": CANONICAL_PC_NAMES[0],
            "host": DEFAULT_DEVICE_HOSTS[0],
            "online": True,
            "rustdesk_id": DEFAULT_DEVICE_RD_IDS[0],
            "rustdesk_password": DEFAULT_RD_PASSWORD,
            "stream": "rustdesk",
        },
        {
            "name": CANONICAL_PC_NAMES[1],
            "host": DEFAULT_DEVICE_HOSTS[1],
            "online": True,
            "rustdesk_id": DEFAULT_DEVICE_RD_IDS[1],
            "rustdesk_password": DEFAULT_RD_PASSWORD,
            "stream": "rustdesk",
        },
        {
            "name": CANONICAL_PC_NAMES[2],
            "host": DEFAULT_DEVICE_HOSTS[2],
            "online": True,
            "rustdesk_id": DEFAULT_DEVICE_RD_IDS[2],
            "rustdesk_password": DEFAULT_RD_PASSWORD,
            "stream": "rustdesk",
        },
    ],
    "rustdesk_id_server": "10.0.2.201:21116",
    "rustdesk_relay_server": "10.0.2.201:21117",
    "rustdesk_key": DEFAULT_RD_KEY,
    "rustdesk_host_password": DEFAULT_RD_PASSWORD,
    "update_github_token": DEFAULT_GH_TOKEN,
    "update_repo": "shaman12345677/plocha",
    "update_enabled": True,
}


def _canonical_pc_name(index: int, current: str = "") -> str:
    if 0 <= index < len(CANONICAL_PC_NAMES):
        return CANONICAL_PC_NAMES[index]
    text = str(current or "").strip()
    return text[:40] if text else f"PC{index + 1}"


def _normalize_device_slots(devices: list | None, pcs: list | None = None) -> tuple[list, list]:
    """Vždy 3 sloty v pořadí Admin-Pc, Mac-Mini, MacBook."""
    src_devices = list(devices) if isinstance(devices, list) else []
    src_pcs = list(pcs) if isinstance(pcs, list) else []
    out_devices: list = []
    out_pcs: list = []
    for index in range(3):
        name = _canonical_pc_name(index)
        device = (
            dict(src_devices[index])
            if index < len(src_devices) and isinstance(src_devices[index], dict)
            else {"name": name, "host": "", "online": True}
        )
        device["name"] = name
        device.setdefault("host", "")
        device.setdefault("online", True)
        out_devices.append(device)
        pc = (
            dict(src_pcs[index])
            if index < len(src_pcs) and isinstance(src_pcs[index], dict)
            else {"name": name, "input": None}
        )
        pc["name"] = name
        if "input" not in pc:
            pc["input"] = None
        out_pcs.append(pc)
    return out_devices, out_pcs


def load_settings() -> dict:
    if SETTINGS_PATH.exists():
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
    else:
        data = {}
    raw_devices = data.get("devices") or [dict(item) for item in DEFAULT_SETTINGS["devices"]]
    if not isinstance(raw_devices, list):
        raw_devices = [dict(item) for item in DEFAULT_SETTINGS["devices"]]
    try:
        this_pc = int(data.get("this_pc") or 0)
    except (TypeError, ValueError):
        this_pc = 0
    # Nejdřív načti pcs (vstupy), pak vynucené kanonické názvy/pořadí.
    loaded_pcs = _load_pcs(data.get("pcs"), raw_devices)
    devices, pcs = _normalize_device_slots(raw_devices, loaded_pcs)
    # Doplň prázdné host/ID/heslo z továrních hodnot (obrázek / LAN).
    for index, device in enumerate(devices):
        if not isinstance(device, dict):
            continue
        if not str(device.get("host") or "").strip() and index < len(DEFAULT_DEVICE_HOSTS):
            device["host"] = DEFAULT_DEVICE_HOSTS[index]
        if not str(device.get("rustdesk_id") or "").strip() and index < len(DEFAULT_DEVICE_RD_IDS):
            device["rustdesk_id"] = DEFAULT_DEVICE_RD_IDS[index]
        if not str(device.get("rustdesk_password") or "").strip():
            device["rustdesk_password"] = DEFAULT_RD_PASSWORD
        if not str(device.get("stream") or "").strip() and device.get("rustdesk_id"):
            device["stream"] = "rustdesk"
    settings = {
        "accent": data.get("accent", DEFAULT_SETTINGS["accent"]),
        "transparency": float(data.get("transparency", DEFAULT_SETTINGS["transparency"])),
        "devices": devices,
        "known_inputs": _load_known_inputs(data.get("known_inputs")),
        "input_names": _load_input_names(data.get("input_names")),
        "pcs": pcs,
        "this_pc": min(2, max(0, this_pc)),
        "third_pc": True,
        "colors": _load_colors(data.get("colors")),
        "input_fx": bool(data["input_fx"]) if "input_fx" in data else True,
        "show_cursor": bool(data["show_cursor"]) if "show_cursor" in data else True,
        "input_fx_style": str(data.get("input_fx_style") or "flash"),
        "rustdesk_host_password": str(
            data.get("rustdesk_host_password") or DEFAULT_RD_PASSWORD
        ),
        "rustdesk_local_id": str(data.get("rustdesk_local_id") or ""),
        "rustdesk_id_server": str(
            data.get("rustdesk_id_server")
            or DEFAULT_SETTINGS["rustdesk_id_server"]
            or rustdesk_bridge.DEFAULT_ID_SERVER
        )[:120],
        "rustdesk_relay_server": str(
            data.get("rustdesk_relay_server")
            or DEFAULT_SETTINGS["rustdesk_relay_server"]
            or rustdesk_bridge.DEFAULT_RELAY_SERVER
        )[:120],
        "rustdesk_key": str(data.get("rustdesk_key") or DEFAULT_RD_KEY)[:200],
        "always_on_top": bool(data["always_on_top"]) if "always_on_top" in data else True,
        "update_enabled": bool(data["update_enabled"]) if "update_enabled" in data else True,
        "update_repo": str(data.get("update_repo") or DEFAULT_SETTINGS["update_repo"]),
        "update_github_token": str(
            data.get("update_github_token") or DEFAULT_GH_TOKEN
        ),
    }
    if settings["accent"] not in ACCENTS:
        settings["accent"] = ACCENTS[0]
    settings["transparency"] = min(1.0, max(0.0, settings["transparency"]))
    allowed_fx = {key for key, _label in INPUT_FX_STYLES}
    if settings["input_fx_style"] not in allowed_fx:
        settings["input_fx_style"] = "flash"
    if not settings["input_fx"]:
        settings["input_fx_style"] = "none"
    stream_control.set_input_options(
        show_cursor=settings["show_cursor"],
        input_fx=settings["input_fx"],
    )
    return settings


def _load_colors(raw) -> dict:
    defaults = {"active": "#E23B3B", "pip": "#3B6FD8", "pip_input": "#E2B43A"}
    cleaned = dict(defaults)
    cleaned["alpha"] = 0.6
    if not isinstance(raw, dict):
        return cleaned
    for key, fallback in defaults.items():
        color = QColor(str(raw.get(key) or ""))
        cleaned[key] = color.name() if color.isValid() else fallback
    alpha_source = raw.get("alpha")
    if alpha_source is None:
        for old in ("active_alpha", "pip_alpha", "pip_input_alpha"):
            if old in raw:
                alpha_source = raw[old]
                break
    try:
        alpha = float(0.6 if alpha_source is None else alpha_source)
    except (TypeError, ValueError):
        alpha = 0.6
    cleaned["alpha"] = min(1.0, max(0.0, alpha))
    return cleaned


def _role_alpha(colors: dict, key: str = "") -> float:
    try:
        value = float((colors or {}).get("alpha", 0.6))
    except (TypeError, ValueError):
        value = 0.6
    return min(1.0, max(0.0, value))


def _rgba(color: QColor, alpha: float) -> str:
    percent = int(round(min(1.0, max(0.0, alpha)) * 100))
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {percent}%)"


def _ink_on_glass(color: QColor, alpha: float) -> str:
    mix = min(1.0, max(0.0, alpha))
    red = color.red() * mix + 24 * (1 - mix)
    green = color.green() * mix + 22 * (1 - mix)
    blue = color.blue() * mix + 40 * (1 - mix)
    bright = 0.299 * red + 0.587 * green + 0.114 * blue
    return "#1c1830" if bright > 160 else "white"


def _load_pcs(raw, devices: list) -> list:
    names = []
    for index in range(3):
        if index < len(devices) and isinstance(devices[index], dict) and devices[index].get("name"):
            names.append(str(devices[index]["name"])[:40])
        else:
            names.append(f"PC{index + 1}")
    pcs = [{"name": name, "input": None} for name in names]
    if not isinstance(raw, list):
        return pcs
    for index, item in enumerate(raw[:3]):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            pcs[index]["name"] = name[:40]
        try:
            code = None if item.get("input") in (None, "") else int(item.get("input"))
        except (TypeError, ValueError):
            code = None
        pcs[index]["input"] = code
    return pcs


def _load_input_names(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    cleaned = {}
    for key, value in raw.items():
        text = str(value or "").strip()
        if text and ":" in str(key):
            cleaned[str(key)] = text[:40]
    return cleaned


def _load_known_inputs(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    cleaned = {}
    for key, value in raw.items():
        if not isinstance(value, list):
            continue
        rows = []
        for item in value:
            if not isinstance(item, dict):
                continue
            try:
                code = int(item.get("code"))
            except (TypeError, ValueError):
                continue
            name = monitors.input_name(code)
            if monitors.is_input_code(code) and name:
                rows.append({"code": code, "name": name})
        if rows:
            cleaned[str(key)] = rows
    return cleaned


def _monitor_token(name: str) -> str:
    tokens = [part for part in re.split(r"[^a-z0-9]+", name.lower()) if len(part) >= 4]
    with_digit = [part for part in tokens if any(char.isdigit() for char in part)]
    if with_digit:
        return max(with_digit, key=len)
    if tokens:
        return max(tokens, key=len)
    return name.lower().strip() or "monitor"


def _combo_arrow() -> str:
    import tempfile

    path = Path(tempfile.gettempdir()) / "vibe-combo-arrow.png"
    if path.exists():
        return path.as_posix()
    pixmap = QPixmap(10, 6)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#5c5678"))
    arrow = QPainterPath()
    arrow.moveTo(1, 1)
    arrow.lineTo(9, 1)
    arrow.lineTo(5, 5)
    arrow.closeSubpath()
    painter.drawPath(arrow)
    painter.end()
    pixmap.save(str(path))
    return path.as_posix()


def _gear_pixmap() -> QPixmap:
    logical = 18
    ratio = 4
    side = logical * ratio
    pixmap = QPixmap(side, side)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("white"))
    root = 4.6 * ratio
    tooth_w = 3.5 * ratio
    tooth_h = 4.7 * ratio
    painter.translate(side / 2, side / 2)
    painter.drawEllipse(int(-root), int(-root), int(root * 2), int(root * 2))
    for index in range(6):
        painter.save()
        painter.rotate(index * 60)
        painter.drawRoundedRect(
            int(-tooth_w / 2),
            int(-(root + tooth_h - 1.3 * ratio)),
            int(tooth_w),
            int(tooth_h),
            2.4,
            2.4,
        )
        painter.restore()
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    hole = 2.15 * ratio
    painter.drawEllipse(int(-hole), int(-hole), int(hole * 2), int(hole * 2))
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def _gear_icon() -> QIcon:
    return QIcon(_gear_pixmap())


def _app_icon() -> QIcon:
    """Ikona aplikace (PNG ostřejší v UI; ICO/ICNS pro exe / Dock)."""
    for name in (
        "monitor-app.png",
        "assets/monitor-app.png",
        "monitor-app.ico",
        "assets/monitor-app.ico",
        "monitor-app.icns",
        "assets/monitor-app.icns",
        "vibe.png",
        "assets/vibe.png",
        "vibe.ico",
        "assets/vibe.ico",
    ):
        path = _resource_path(name)
        if path.is_file():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    # Fallback: malý monogram z gear artu.
    return _gear_icon()


def save_settings(settings: dict):
    SETTINGS_PATH.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def paint_glass(widget: QWidget, accent: QColor, transparency: float, radius: int = 18):
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    # Rohy mimo oblouk musí být úplně průhledné, jinak na Windows zůstanou černé.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    painter.fillRect(widget.rect(), QColor(0, 0, 0, 0))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    rect = widget.rect().adjusted(1, 1, -1, -1)
    alpha = int(210 - transparency * 120)
    tint = QColor(
        min(255, 18 + int(accent.red() * 0.22)),
        min(255, 20 + int(accent.green() * 0.22)),
        min(255, 28 + int(accent.blue() * 0.25)),
        max(70, alpha),
    )
    gradient = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
    gradient.setColorAt(0.0, QColor(255, 255, 255, 46))
    gradient.setColorAt(0.16, tint)
    gradient.setColorAt(1.0, QColor(16, 18, 26, max(90, alpha)))
    painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 90), 1))
    painter.setBrush(gradient)
    painter.drawRoundedRect(rect, radius, radius)


def rgba(color: QColor, alpha: int) -> str:
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


class DeviceRow(QFrame):
    """Jedna položka menu. V hlavním okně je vidět jen jméno."""

    selected = pyqtSignal(int)

    def __init__(self, index: int, name: str, accent: str, subtitle: str = ""):
        super().__init__()
        self.index = index
        self._active = False
        self._fill = ""
        self._alpha = 1.0
        self._accent = accent
        self._full_name = name
        self._subtitle_text = subtitle
        self.setFixedHeight(46 if subtitle else 36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 3, 8, 3)
        layout.setSpacing(0)

        self._name = QLabel(name)
        self._name.setMinimumWidth(0)
        self._name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._subtitle = QLabel(subtitle)
        self._subtitle.setMinimumWidth(0)
        self._subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._subtitle.setVisible(bool(subtitle))
        layout.addWidget(self._name)
        layout.addWidget(self._subtitle)
        self.setToolTip(name)
        self._apply_style()

    def set_name(self, name: str):
        self._full_name = name
        self.setToolTip(name)
        self._elide_name()

    def set_caption(self, title: str, subtitle: str):
        self._full_name = title
        self._subtitle_text = subtitle
        self._subtitle.setVisible(bool(subtitle))
        self.setFixedHeight(46 if subtitle else 36)
        self.setToolTip(f"{title} · {subtitle}" if subtitle else title)
        self._elide_name()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide_name()

    def _elide_name(self):
        self._fit(self._name, self._full_name)
        self._fit(self._subtitle, self._subtitle_text)

    def _fit(self, label: QLabel, text: str):
        width = label.width()
        if width <= 0:
            label.setText(text)
            return
        label.setText(QFontMetrics(label.font()).elidedText(text, Qt.TextElideMode.ElideRight, width))

    def set_accent(self, accent: str):
        self._accent = accent
        self._apply_style()

    def set_fill(self, color: str | None, alpha: float = 1.0):
        self._fill = color or ""
        self._alpha = 1.0 if not self._fill else alpha
        self._apply_style()

    def set_active(self, active: bool):
        self._active = active
        self._apply_style()

    def _apply_style(self):
        color = QColor(self._fill) if self._fill else QColor()
        if color.isValid():
            ink = _ink_on_glass(color, self._alpha)
            bg = _rgba(color, self._alpha)
            border = _rgba(color, min(1.0, self._alpha + 0.12))
            hover = _rgba(color, min(1.0, self._alpha + 0.18))
        else:
            ink = "white"
            bg, border, hover = (
                "rgba(255, 255, 255, 14)",
                "rgba(255, 255, 255, 24)",
                "rgba(255, 255, 255, 30)",
            )
        self._name.setStyleSheet(
            f"color: {ink}; font-size: 13px; font-weight: 700; background: transparent;"
        )
        self._subtitle.setStyleSheet(
            f"color: {ink}; font-size: 10px; background: transparent;"
        )
        self.setStyleSheet(
            f"""
            DeviceRow {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            DeviceRow:hover {{
                background-color: {hover};
            }}
            """
        )

    def mousePressEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        try:
            inside = self.rect().contains(event.position().toPoint())
            if event.button() == Qt.MouseButton.LeftButton and inside:
                self.selected.emit(self.index)
        except Exception:
            import traceback
            traceback.print_exc()
        super().mouseReleaseEvent(event)


class InputRow(QFrame):
    """Jeden vstup monitoru. Zvýrazněný řádek je právě aktivní."""

    chosen = pyqtSignal(str, int)

    def __init__(self, key: str, code: int, name: str, active: bool, accent: str):
        super().__init__()
        self.key = key
        self.code = code
        self._active = active
        self._fill = ""
        self._alpha = 1.0
        self._accent = accent
        self._full_name = name
        self._system_full = ""
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Aktivní vstup" if active else f"Přepnout na {name}")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 3, 8, 3)
        layout.setSpacing(0)
        self._name = QLabel(name)
        self._name.setMinimumWidth(0)
        self._name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._name.setStyleSheet(
            "color: white; font-size: 13px; font-weight: 600; background: transparent;"
        )
        self._system = QLabel("")
        self._system.setMinimumWidth(0)
        self._system.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._system.setStyleSheet(
            "color: rgba(255, 255, 255, 150); font-size: 10px; background: transparent;"
        )
        self._system.hide()
        layout.addWidget(self._name)
        layout.addWidget(self._system)
        self._apply_style()

    def set_active(self, active: bool):
        self._active = active
        self._apply_style()

    def set_fill(self, color: str | None, alpha: float = 1.0):
        self._fill = color or ""
        self._alpha = 1.0 if not self._fill else alpha
        self._apply_style()

    def set_caption(self, name: str, system: str, tip: str):
        self._full_name = name
        self._system_full = system
        self._system.setVisible(bool(system))
        self.setFixedHeight(46 if system else 36)
        self.setToolTip(tip)
        self._elide()

    def set_accent(self, accent: str):
        self._accent = accent
        self._apply_style()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self._fit_label(self._name, self._full_name)
        self._fit_label(self._system, self._system_full)

    def _fit_label(self, label: QLabel, text: str):
        width = label.width()
        if width <= 0:
            label.setText(text)
            return
        label.setText(QFontMetrics(label.font()).elidedText(text, Qt.TextElideMode.ElideRight, width))

    def _apply_style(self):
        color = QColor(self._fill) if self._fill else QColor()
        if color.isValid():
            ink = _ink_on_glass(color, self._alpha)
            bg = _rgba(color, self._alpha)
            border = _rgba(color, min(1.0, self._alpha + 0.12))
            hover = _rgba(color, min(1.0, self._alpha + 0.18))
        else:
            ink = "white"
            bg, border, hover = (
                "rgba(255, 255, 255, 14)",
                "rgba(255, 255, 255, 24)",
                "rgba(255, 255, 255, 30)",
            )
        self._name.setStyleSheet(
            f"color: {ink}; font-size: 13px; font-weight: 700; background: transparent;"
        )
        self._system.setStyleSheet(
            f"color: {ink}; font-size: 10px; background: transparent;"
        )
        self.setStyleSheet(
            f"""
            InputRow {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            InputRow:hover {{
                background-color: {hover};
            }}
            """
        )

    def mousePressEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        try:
            inside = self.rect().contains(event.position().toPoint())
            if event.button() == Qt.MouseButton.LeftButton and inside:
                self.chosen.emit(self.key, self.code)
        except Exception:
            import traceback
            traceback.print_exc()
        super().mouseReleaseEvent(event)


class MonitorArt(QWidget):
    """Fotka monitoru nad jeho názvem."""

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        source = QPixmap(str(_resource_path("monitor.png")))
        if source.isNull():
            self._pixmap = QPixmap()
            self.setFixedSize(96, 36)
            return
        screen = QApplication.primaryScreen()
        ratio = max(1.0, float(screen.devicePixelRatio())) if screen is not None else 1.0
        logical_w = 96
        scaled = source.scaledToWidth(
            max(1, int(round(logical_w * ratio))),
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)
        self._pixmap = scaled
        self.setFixedSize(logical_w, max(1, int(round(scaled.height() / ratio))))

    def paintEvent(self, event):
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(0, 0, self._pixmap)


class _MonitorTask(QThread):
    done = pyqtSignal(object)

    def __init__(self, action):
        super().__init__()
        self._action = action

    def run(self):
        try:
            self.done.emit(("ok", self._action()))
        except Exception as error:
            self.done.emit(("error", str(error)))


class PreviewStage(QWidget):
    """Plocha streamu bez rámečku — WebRTC obraz celé plochy."""

    def __init__(self):
        super().__init__()
        self.setStyleSheet("background: #0a0a0c;")
        self._image: QImage | None = None
        self._buf = None
        self._scaled: QImage | None = None
        self._scaled_for = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.message = QLabel()
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.message.setStyleSheet(
            "color: rgba(255, 255, 255, 150); font-size: 13px; background: transparent;"
        )
        layout.addStretch(1)
        layout.addWidget(self.message)
        layout.addStretch(1)

    def set_frame(self, image: QImage, buf=None):
        # `buf` drží numpy buffer živý, ať nemusíme QImage.copy() (drahé @60fps).
        self._buf = buf
        self._image = image
        self._scaled = None
        self._scaled_for = None
        if self.message.isVisible():
            self.message.hide()
        self.update()

    def clear_frame(self):
        self._image = None
        self._buf = None
        self._scaled = None
        self._scaled_for = None
        self.message.show()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(10, 10, 12))
        if self._image is None or self._image.isNull():
            return
        # Škáluje až painter při kreslení — v device pixelech (Retina = plné
        # rozlišení) a s vyhlazením. Dřív QImage.scaled(Fast) na logické pixely
        # zahodilo půlku detailu a text byl zubatý.
        fitted = self._image.size().scaled(
            self.size(), Qt.AspectRatioMode.KeepAspectRatio
        )
        x = (self.width() - fitted.width()) // 2
        y = (self.height() - fitted.height()) // 2
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRect(x, y, fitted.width(), fitted.height()), self._image)


class _InputSyncBridge(QObject):
    active = pyqtSignal(str, int)
    rd = pyqtSignal(object)
    prepare_status = pyqtSignal(str)
    prepare_done = pyqtSignal(object)
    update_status = pyqtSignal(str)
    update_restart = pyqtSignal()


class _StreamBridge(QObject):
    frame = pyqtSignal(object)
    status = pyqtSignal(str)
    bitrate = pyqtSignal(float)
    control = pyqtSignal(object)


class StreamWindow(QWidget):
    """PIP okno: horní lišta jako Hellswitcher, pod ní obraz bez rámečku."""

    def __init__(self, owner: "VibeWindow", device: dict, pc_index: int):
        super().__init__()
        self._owner = owner
        self._device = device
        self._pc_index = pc_index
        self._dragging = False
        self._drag_offset = None
        self._resizing = False
        self._ignore_resize_sync = False
        self._resize_edges = 0
        self._resize_origin = None
        self._resize_geo = None
        self._zoom = 100
        self._resolution = "auto"
        self._fps = "auto"
        self._codec = "auto"
        self._quality = "best"
        self._bitrate = "auto"
        self._cursor = "auto"
        self._audio = True
        self._vsync = True
        self._native = False
        self._auto_mode = True
        self._always_on_top = True
        self._viewer_id: str | None = None
        self._rd_proc = None
        self._stream_status = "Čeká na stream"
        self._frame_size = (0, 0)
        self._frame_ticks = 0
        self._fps_shown = 0.0
        self._fps_stamp = time.monotonic()
        self._bitrate_shown = 0.0
        self._bitrate_have = False
        self._pending_frame = None
        self._frame_flush_scheduled = False
        self._input_grabbed = False
        self._last_clip_fp = ""
        self._ignore_clip = False
        self._clip_seq = 0
        self._pending_mm: tuple[float, float] | None = None
        self._suppress_mm_until = 0.0
        self._bridge = _StreamBridge()
        self._bridge.frame.connect(self._on_frame, Qt.ConnectionType.QueuedConnection)
        self._bridge.status.connect(self._on_stream_status, Qt.ConnectionType.QueuedConnection)
        self._bridge.bitrate.connect(self._on_bitrate, Qt.ConnectionType.QueuedConnection)
        self._bridge.control.connect(self._on_control, Qt.ConnectionType.QueuedConnection)
        self._clip_timer = QTimer(self)
        self._clip_timer.setInterval(600)
        self._clip_timer.timeout.connect(self._poll_clipboard)
        self._mm_timer = QTimer(self)
        self._mm_timer.setInterval(8)  # ~125 Hz max, jen poslední pozice
        self._mm_timer.timeout.connect(self._flush_pending_mm)
        # Schránku řeší RustDesk — Vibe sync jen když je explicitně zapnutý.
        if stream_control.VIBE_CLIPBOARD_ENABLED:
            clip = QGuiApplication.clipboard()
            if clip is not None:
                clip.dataChanged.connect(self._on_clipboard_changed)

        self.setWindowTitle(device.get("name") or f"PC{pc_index + 1}")
        self.setObjectName("streamWindow")
        self.setWindowFlags(_stream_window_flags(True))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setStyleSheet(
            "#streamWindow { background: #0a0a0c; color: #1c1c1e; border: 0px solid transparent; }"
        )
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.resize(STREAM_SIZE)
        self.setMinimumSize(QSize(360, 220))

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_bar())
        self._stage = PreviewStage()
        self._stage.setMouseTracking(True)
        self._stage.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._stage.setAcceptDrops(True)
        self._stage.installEventFilter(self)
        root.addWidget(self._stage, 1)
        self._grip = QSizeGrip(self)
        self._grip.setFixedSize(14, 14)
        self._grip.raise_()
        self._build_menu()
        self._refresh_placeholder()
        self._refresh_stats()

    def _build_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("streamBar")
        bar.setFixedHeight(30)
        bar.setStyleSheet(
            """
            QFrame#streamBar {
                background: #ececec;
                border: none;
                border-bottom: 1px solid #c8c8c8;
            }
            """
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 0, 6, 0)
        layout.setSpacing(4)

        self._stats = QLabel()
        self._stats.setStyleSheet(
            "color: #2a2a2c; font-size: 11px; font-weight: 600; background: transparent;"
        )
        layout.addWidget(self._stats, 0)

        layout.addStretch(1)
        for text, tip, handler, accent in (
            ("◫", "Velikost okna", self._fit_window, False),
            ("1:1", "Měřítko 1:1", self._zoom_native, True),
            ("⛶", "Celá obrazovka", self._toggle_fullscreen, False),
            ("−", "Oddálit", lambda: self._nudge_zoom(-10), False),
            ("+", "Přiblížit", lambda: self._nudge_zoom(10), False),
            ("AOT", "Vždy nahoře", self._toggle_aot, False),
            ("AUTO", "Vše na auto", self._apply_auto, True),
            ("⚙", "Nastavení přenosu", self._show_menu, False),
        ):
            button = self._bar_button(text, tip, accent)
            button.clicked.connect(handler)
            if text == "AOT":
                self._aot_button = button
            if text == "AUTO":
                self._auto_button = button
            if text == "⚙":
                self._stream_settings_button = button
            if text == "1:1":
                self._one_button = button
            layout.addWidget(button)

        layout.addStretch(1)
        self._audio_label = QLabel("STEREO PCM — — Mb/s")
        self._audio_label.setStyleSheet(
            "color: #2a2a2c; font-size: 11px; font-weight: 600; background: transparent;"
        )
        layout.addWidget(self._audio_label)

        close = self._bar_button("×", "Zavřít", False)
        close.clicked.connect(self.close)
        layout.addWidget(close)
        self._bar = bar
        return bar

    def _bar_button(self, text: str, tip: str, accent: bool) -> QPushButton:
        button = QPushButton(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip(tip)
        button.setFixedHeight(22)
        width = 34 if len(text) <= 1 else max(34, 10 + len(text) * 8)
        button.setFixedWidth(width)
        if accent:
            button.setStyleSheet(
                """
                QPushButton {
                    color: white;
                    background: #d4252b;
                    border: none;
                    border-radius: 3px;
                    font-size: 11px;
                    font-weight: 700;
                }
                QPushButton:hover { background: #b81f24; }
                """
            )
        else:
            button.setStyleSheet(
                """
                QPushButton {
                    color: #2a2a2c;
                    background: #f7f7f7;
                    border: 1px solid #cfcfcf;
                    border-radius: 3px;
                    font-size: 11px;
                    font-weight: 600;
                }
                QPushButton:hover { background: white; }
                """
            )
        return button

    def _build_menu(self):
        self._menu = QMenu(self)
        self._menu.setStyleSheet(
            """
            QMenu {
                background: #f2f2f2;
                color: #1c1c1e;
                border: 1px solid #bdbdbd;
                padding: 4px;
            }
            QMenu::item { padding: 6px 28px 6px 12px; }
            QMenu::item:selected { background: #0078d4; color: white; }
            QMenu::separator { height: 1px; background: #cfcfcf; margin: 4px 6px; }
            """
        )
        self._resolution_group = self._add_choice_menu(
            "Rozlišení přenosu", STREAM_RESOLUTIONS, "resolution", self._set_resolution
        )
        self._fps_group = self._add_choice_menu(
            "Snímkování přenosu", STREAM_FPS, "fps", self._set_fps
        )
        self._codec_group = self._add_choice_menu(
            "Přenos obrazu", STREAM_CODECS, "codec", self._set_codec
        )
        self._quality_group = self._add_choice_menu(
            "Kvalita obrazu", STREAM_QUALITY, "quality", self._set_quality
        )
        self._bitrate_group = self._add_choice_menu(
            "Datový tok (strop)", STREAM_BITRATES, "bitrate", self._set_bitrate
        )
        self._cursor_group = self._add_choice_menu(
            "Velikost kurzoru v PIP", STREAM_CURSOR, "cursor", self._set_cursor
        )
        self._menu.addSeparator()
        fullscreen = self._menu.addAction("Celá obrazovka bez lišty")
        fullscreen.triggered.connect(self._fullscreen_no_bar)
        self._menu.addAction("Herní myš — vynutit relativní pohyb (jinak automaticky)")
        self._menu.addAction("Zabezpečení Windows na druhém PC")
        self._menu.addSeparator()
        self._audio_action = self._menu.addAction("Zvuk z druhého PC")
        self._audio_action.setCheckable(True)
        self._audio_action.setChecked(True)
        self._audio_action.toggled.connect(self._set_audio)
        self._vsync_action = self._menu.addAction("Synchronizovat obraz s monitorem (VSync)")
        self._vsync_action.setCheckable(True)
        self._vsync_action.setChecked(True)
        self._vsync_action.toggled.connect(self._set_vsync)

    def _add_choice_menu(self, title: str, choices: tuple, attr: str, handler):
        submenu = self._menu.addMenu(title)
        group = QActionGroup(self)
        group.setExclusive(True)
        current = getattr(self, f"_{attr}")
        for key, label in choices:
            action = submenu.addAction(label)
            action.setCheckable(True)
            action.setData(key)
            action.setChecked(key == current)
            group.addAction(action)
            action.triggered.connect(lambda _checked=False, value=key: handler(value))
        return group

    def _show_menu(self):
        anchor = getattr(self, "_stream_settings_button", None) or self._auto_button
        self._menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _sync_menu_checks(self):
        for group, attr in (
            (self._resolution_group, "resolution"),
            (self._fps_group, "fps"),
            (self._codec_group, "codec"),
            (self._quality_group, "quality"),
            (self._bitrate_group, "bitrate"),
            (self._cursor_group, "cursor"),
        ):
            current = getattr(self, f"_{attr}")
            for action in group.actions():
                action.setChecked(action.data() == current)

    def _apply_auto(self):
        self._resolution = "auto"
        self._fps = "auto"
        self._codec = "auto"
        self._quality = "best"
        self._bitrate = "auto"
        self._cursor = "auto"
        self._auto_mode = True
        self._sync_menu_checks()
        self._style_mode_buttons()
        self._refresh_stats()
        self._reconnect_stream()

    def _mark_manual(self):
        self._auto_mode = False
        self._style_mode_buttons()

    def _set_resolution(self, value: str):
        self._resolution = value
        self._mark_manual()
        self._refresh_stats()
        self._reconnect_stream()

    def _set_fps(self, value: str):
        self._fps = value
        self._mark_manual()
        self._refresh_stats()
        self._reconnect_stream()

    def _set_codec(self, value: str):
        self._codec = value
        self._mark_manual()
        self._refresh_stats()
        self._reconnect_stream()

    def _set_quality(self, value: str):
        self._quality = value
        self._mark_manual()
        self._refresh_stats()
        self._reconnect_stream()

    def _set_bitrate(self, value: str):
        self._bitrate = value
        self._mark_manual()
        self._refresh_stats()
        self._reconnect_stream()

    def _set_cursor(self, value: str):
        self._cursor = value
        self._mark_manual()

    def _set_audio(self, enabled: bool):
        self._audio = enabled
        self._refresh_stats()

    def _set_vsync(self, enabled: bool):
        self._vsync = enabled

    def _label_for(self, choices: tuple, key: str) -> str:
        for item_key, label in choices:
            if item_key == key:
                return label
        return key

    def _resolution_text(self) -> str:
        mapping = {
            "auto": "Auto 1920",
            "1280": "1280×720",
            "1920": "1920×1080",
            "2560": "2560×1440",
            "3840": "3840×2160",
            "native": "Nativní",
        }
        return mapping.get(self._resolution, self._resolution)

    def _fps_text(self) -> str:
        if self._fps in ("auto", ""):
            return "60"
        return self._fps

    def _refresh_stats(self):
        if self._frame_size[0] > 0:
            size_text = f"{self._frame_size[0]}×{self._frame_size[1]}"
        else:
            size_text = self._resolution_text()
        fps_text = f"{self._fps_shown:.0f}" if self._fps_shown > 0 else self._fps_text()
        if self._bitrate_have:
            bitrate = f"{self._bitrate_shown:.2f}"
        elif self._bitrate not in ("auto", ""):
            bitrate = self._bitrate
        else:
            bitrate = "—"
        status = self._stream_status
        self._stats.setText(
            f"{size_text}  |  {self._zoom} %  |  {fps_text} fps  |  {bitrate} Mb/s  ·  {status}"
        )
        if self._audio:
            self._audio_label.setText("STEREO PCM — — Mb/s")
        else:
            self._audio_label.setText("Zvuk vypnutý")
        self._style_mode_buttons()

    def _stream_prefs(self) -> dict:
        return {
            "resolution": self._resolution,
            "fps": self._fps,
            "codec": self._codec,
            "quality": self._quality,
            "bitrate": self._bitrate,
        }

    def _start_stream(self):
        self._stop_stream()
        # RustDesk: když je u zařízení ID, spustí se RD (kvalita jako RD).
        if rustdesk_bridge.device_uses_rustdesk(self._device):
            rd_id = str(self._device.get("rustdesk_id") or "").strip()
            rd_pw = str(self._device.get("rustdesk_password") or "").strip()
            if not rd_pw:
                rd_pw = str(
                    self._owner.settings.get("rustdesk_host_password") or ""
                ).strip()
            self._stream_status = "Spouštím RustDesk…"
            self._refresh_placeholder()
            self._refresh_stats()
            try:
                self._rd_proc = rustdesk_bridge.connect(rd_id, rd_pw)
                self._stream_status = f"RustDesk · {rd_id}"
                self._refresh_placeholder()
                self._refresh_stats()
            except Exception as error:
                self._stream_status = f"RustDesk: {error}"
                self._refresh_stats()
            return

        host = str(self._device.get("host") or "").strip()
        if not host:
            self._stream_status = "Chybí adresa nebo RustDesk ID"
            self._refresh_placeholder()
            self._refresh_stats()
            return
        self._stream_status = "Připojování…"
        self._refresh_placeholder()
        self._refresh_stats()
        try:
            runtime = stream_rtc.get_runtime()
            runtime.start()
            self._viewer_id = runtime.watch(
                host,
                self._stream_prefs(),
                lambda frame: self._bridge.frame.emit(frame),
                lambda text: self._bridge.status.emit(text),
                lambda mbps: self._bridge.bitrate.emit(float(mbps)),
                lambda msg: self._bridge.control.emit(msg),
            )
            self._last_clip_fp = ""
            if stream_control.VIBE_CLIPBOARD_ENABLED:
                self._clip_timer.start()
        except Exception as error:
            self._stream_status = f"Chyba: {error}"
            self._refresh_stats()

    def _stop_stream(self):
        self._set_input_grabbed(False)
        self._clip_timer.stop()
        viewer_id = self._viewer_id
        self._viewer_id = None
        self._last_clip_fp = ""
        if viewer_id:
            try:
                stream_rtc.get_runtime().hangup(viewer_id)
            except Exception:
                pass
        # RD okno necháme uživateli zavřít — jen uvolníme handle procesu.
        self._rd_proc = None
        self._stage.clear_frame()
        self._frame_size = (0, 0)
        self._fps_shown = 0.0
        self._bitrate_shown = 0.0
        self._bitrate_have = False

    def _send_control(self, payload: dict) -> bool:
        if not self._viewer_id:
            return False
        try:
            kind = str(payload.get("t") or "")
            # Myš neblokuje UI vlákno — jinak po chvíli „seknutí“.
            return stream_rtc.get_runtime().send_control(
                self._viewer_id,
                payload,
                wait=kind not in ("mm", "md", "mu", "mw", "kd", "ku"),
            )
        except Exception:
            return False

    def _set_input_grabbed(self, grabbed: bool):
        was = self._input_grabbed
        self._input_grabbed = bool(grabbed)
        if self._input_grabbed:
            self._stage.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            if "Vstup" not in self._stream_status:
                self._stream_status = f"{self._stream_status} · Vstup"
                self._refresh_stats()
            style = str((self._owner.settings or {}).get("input_fx_style") or "flash")
            if not was and style != "none" and stream_control.input_option("input_fx", True):
                self._play_input_fx()
            self._apply_input_chrome(True)
        else:
            self._mm_timer.stop()
            self._pending_mm = None
            self._stream_status = self._stream_status.replace(" · Vstup", "")
            self._refresh_stats()
            self._apply_input_chrome(False)

    def _input_accent(self) -> QColor:
        colors = (self._owner.settings or {}).get("colors") or {}
        color = QColor(str(colors.get("pip_input") or "#E2B43A"))
        return color if color.isValid() else QColor("#E2B43A")

    def _apply_input_chrome(self, active: bool):
        if not active:
            self.setStyleSheet(
                "#streamWindow { background: #0a0a0c; color: #1c1c1e; border: 0px solid transparent; }"
            )
            return
        accent = self._input_accent()
        self.setStyleSheet(
            f"#streamWindow {{ background: #0a0a0c; color: #1c1c1e; "
            f"border: 3px solid {accent.name()}; }}"
        )

    def _play_input_fx(self):
        """Efekt při chycení vstupu — styl z nastavení."""
        style = str((self._owner.settings or {}).get("input_fx_style") or "flash")
        if style == "none":
            return
        accent = self._input_accent()
        if style == "pulse":
            self._fx_pulse_border(accent)
            return
        if style == "ripple":
            self._fx_ripple(accent)
            return
        if style == "dim":
            self._fx_dim(accent)
            return
        if style == "beacon":
            self._fx_beacon(accent)
            return
        self._fx_flash(accent)

    def _fx_flash(self, accent: QColor):
        flash = QFrame(self._stage)
        flash.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        flash.setGeometry(self._stage.rect())
        flash.setStyleSheet(
            f"background: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 55%);"
        )
        flash.show()
        flash.raise_()

        def _fade_step(step=0, widget=flash):
            if step >= 8:
                widget.hide()
                widget.deleteLater()
                return
            alpha = max(0, 55 - step * 7)
            widget.setStyleSheet(
                f"background: rgba({accent.red()}, {accent.green()}, {accent.blue()}, {alpha}%);"
            )
            widget.setGeometry(self._stage.rect())
            QTimer.singleShot(40, lambda: _fade_step(step + 1, widget))

        QTimer.singleShot(40, lambda: _fade_step())

    def _fx_pulse_border(self, accent: QColor):
        widths = [3, 6, 3, 8, 3]

        def _step(i=0):
            if i >= len(widths):
                self._apply_input_chrome(True)
                return
            self.setStyleSheet(
                f"#streamWindow {{ background: #0a0a0c; color: #1c1c1e; "
                f"border: {widths[i]}px solid {accent.name()}; }}"
            )
            QTimer.singleShot(70, lambda: _step(i + 1))

        _step()

    def _fx_ripple(self, accent: QColor):
        ring = QFrame(self._stage)
        ring.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cx = self._stage.width() // 2
        cy = self._stage.height() // 2
        ring.setStyleSheet(
            f"border: 3px solid rgba({accent.red()}, {accent.green()}, {accent.blue()}, 80%);"
            f"border-radius: 12px; background: transparent;"
        )
        ring.show()
        ring.raise_()

        def _step(step=0, widget=ring):
            if step >= 12:
                widget.hide()
                widget.deleteLater()
                return
            size = 40 + step * 28
            widget.setGeometry(cx - size // 2, cy - size // 2, size, size)
            alpha = max(0, 80 - step * 6)
            widget.setStyleSheet(
                f"border: 3px solid rgba({accent.red()}, {accent.green()}, {accent.blue()}, {alpha}%);"
                f"border-radius: {size // 2}px; background: transparent;"
            )
            QTimer.singleShot(35, lambda: _step(step + 1, widget))

        _step()

    def _fx_dim(self, accent: QColor):
        veil = QFrame(self._stage)
        veil.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        veil.setGeometry(self._stage.rect())
        veil.setStyleSheet("background: rgba(0,0,0,45%);")
        inner = QFrame(veil)
        margin = 18
        inner.setGeometry(
            margin,
            margin,
            max(1, self._stage.width() - 2 * margin),
            max(1, self._stage.height() - 2 * margin),
        )
        inner.setStyleSheet(
            f"background: transparent; border: 2px solid {accent.name()};"
        )
        veil.show()
        veil.raise_()

        def _done(widget=veil):
            widget.hide()
            widget.deleteLater()

        QTimer.singleShot(280, _done)

    def _fx_beacon(self, accent: QColor):
        dot = QFrame(self._stage)
        dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        dot.setFixedSize(18, 18)
        dot.move(12, 12)
        dot.setStyleSheet(
            f"background: {accent.name()}; border-radius: 9px;"
        )
        dot.show()
        dot.raise_()

        def _blink(step=0, widget=dot):
            if step >= 6:
                widget.hide()
                widget.deleteLater()
                return
            widget.setVisible(step % 2 == 0)
            QTimer.singleShot(90, lambda: _blink(step + 1, widget))

        _blink()

    def _norm_from_stage(self, pos) -> tuple[float, float] | None:
        fw, fh = self._frame_size
        if fw <= 0 or fh <= 0:
            return None
        sw = max(1, self._stage.width())
        sh = max(1, self._stage.height())
        scale = min(sw / fw, sh / fh)
        dw = fw * scale
        dh = fh * scale
        ox = (sw - dw) / 2.0
        oy = (sh - dh) / 2.0
        x = float(pos.x()) - ox
        y = float(pos.y()) - oy
        if x < 0 or y < 0 or x > dw or y > dh:
            return None
        return x / max(1.0, dw), y / max(1.0, dh)

    def _qt_button_index(self, button) -> int:
        if button == Qt.MouseButton.RightButton:
            return 2
        if button == Qt.MouseButton.MiddleButton:
            return 1
        return 0

    def _flush_pending_mm(self):
        pos = self._pending_mm
        self._pending_mm = None
        self._mm_timer.stop()
        if pos is None or not self._input_grabbed:
            return
        if time.monotonic() < self._suppress_mm_until:
            return
        self._send_control({"t": "mm", "x": pos[0], "y": pos[1]})

    def _queue_mm(self, nx: float, ny: float):
        if time.monotonic() < self._suppress_mm_until:
            return
        self._pending_mm = (nx, ny)
        if not self._mm_timer.isActive():
            self._mm_timer.start()

    def _on_clipboard_changed(self):
        if not stream_control.VIBE_CLIPBOARD_ENABLED:
            return
        if self._viewer_id and self._clip_timer.isActive():
            self._poll_clipboard()

    def _poll_clipboard(self):
        if not stream_control.VIBE_CLIPBOARD_ENABLED:
            return
        if not self._viewer_id or self._ignore_clip:
            return
        if stream_control.clipboard_echo_suppressed():
            return
        try:
            snap = stream_control.read_clipboard_snapshot()
        except Exception:
            return
        fp = stream_control.clipboard_fingerprint(snap)
        if not snap or not fp or fp == self._last_clip_fp:
            return
        self._last_clip_fp = fp
        self._clip_seq += 1
        self._push_clipboard_snapshot(snap, seq=self._clip_seq)

    def _push_clipboard_snapshot(self, snap: dict, *, seq: int | None = None):
        if not stream_control.VIBE_CLIPBOARD_ENABLED:
            return
        kind = str(snap.get("kind") or "")
        if kind == "text":
            text = str(snap.get("text") or "")
            if len(text) > stream_control.CLIP_MAX_CHARS:
                text = text[: stream_control.CLIP_MAX_CHARS]
            payload = {"t": "clip", "text": text}
            if seq is not None:
                payload["seq"] = seq
            if self._send_control(payload):
                self._stream_status = "Schránka · text"
                self._refresh_stats()
            return
        if kind == "image":
            png = snap.get("png") or b""
            if not png or not self._viewer_id:
                return
            runtime = stream_rtc.get_runtime()
            viewer_id = self._viewer_id
            self._stream_status = "Schránka · odesílám obrázek…"
            self._refresh_stats()

            def _worker():
                ok = runtime.send_clip_image(viewer_id, png, seq=seq, wait=True)
                self._bridge.status.emit(
                    "Schránka · obrázek odeslán" if ok else "Schránka · obrázek selhal"
                )

            import threading

            threading.Thread(target=_worker, name="vibe-clip-img", daemon=True).start()
            return
        if kind == "files":
            paths = [str(p) for p in (snap.get("paths") or []) if p]
            if paths:
                self._send_dropped_files(paths, purpose="clipboard")

    def _on_control(self, msg):
        if not isinstance(msg, dict):
            return
        kind = str(msg.get("t") or "")
        if kind in ("clip", "clip_img_done") and not stream_control.VIBE_CLIPBOARD_ENABLED:
            return
        if kind == "clip":
            text = str(msg.get("text") or "")
            self._ignore_clip = True
            try:
                stream_control.apply_clipboard_snapshot({"kind": "text", "text": text})
                self._last_clip_fp = stream_control.clipboard_fingerprint(
                    {"kind": "text", "text": text}
                )
                self._stream_status = "Schránka · text přijat"
                self._refresh_stats()
            finally:
                QTimer.singleShot(500, lambda: setattr(self, "_ignore_clip", False))
        elif kind == "clip_img_done":
            self._ignore_clip = True
            try:
                # Aplikace už proběhla ve stream_rtc; jen sync fingerprint.
                snap = stream_control.read_clipboard_snapshot()
                self._last_clip_fp = stream_control.clipboard_fingerprint(snap)
            finally:
                QTimer.singleShot(500, lambda: setattr(self, "_ignore_clip", False))
        elif kind == "file_ack":
            recv = msg.get("received")
            total = msg.get("size")
            if msg.get("done"):
                path = str(msg.get("path") or "")
                name = path.replace("\\", "/").rstrip("/").split("/")[-1]
                purpose = str(msg.get("purpose") or "drop")
                if purpose == "clipboard":
                    if not stream_control.VIBE_CLIPBOARD_ENABLED:
                        return
                    self._ignore_clip = True
                    try:
                        snap = stream_control.read_clipboard_snapshot()
                        self._last_clip_fp = stream_control.clipboard_fingerprint(snap)
                    finally:
                        QTimer.singleShot(
                            500, lambda: setattr(self, "_ignore_clip", False)
                        )
                    self._stream_status = f"Schránka · soubor {name}"
                else:
                    self._stream_status = f"Soubor OK · {name}"
                self._refresh_stats()
            elif recv is not None and total:
                pct = min(100, int(int(recv) * 100 / max(1, int(total))))
                self._stream_status = f"Soubor… {pct} %"
                self._refresh_stats()

    def _send_dropped_files(self, paths: list[str], *, purpose: str = "drop"):
        if not self._viewer_id or not paths:
            return
        runtime = stream_rtc.get_runtime()
        viewer_id = self._viewer_id
        label = "schránky" if purpose == "clipboard" else "soubor"

        def _on_progress(name: str, sent: int, total: int):
            if total <= 0:
                return
            pct = min(100, int(sent * 100 / total))
            self._bridge.status.emit(f"Odesílám {name}… {pct} %")

        def _worker():
            ok_any = False
            for path in paths:
                try:
                    if runtime.send_file(
                        viewer_id,
                        path,
                        purpose=purpose,
                        on_progress=_on_progress,
                        wait=True,
                    ):
                        ok_any = True
                except Exception as error:
                    self._bridge.status.emit(f"Soubor selhal: {error}")
            if ok_any:
                self._bridge.status.emit(
                    f"Soubor odeslán" if purpose == "drop" else "Schránka · soubor odeslán"
                )

        import threading

        threading.Thread(target=_worker, name="vibe-file-send", daemon=True).start()
        self._stream_status = f"Odesílám {label}…"
        self._refresh_stats()

    def _reconnect_stream(self):
        if self.isVisible():
            self._start_stream()

    def _on_bitrate(self, mbps: float):
        self._bitrate_shown = max(0.0, float(mbps))
        self._bitrate_have = True
        self._refresh_stats()

    def _on_frame(self, frame):
        # Jen nejnovější snímek — fronta Qt jinak nabírá sekundy zpoždění.
        self._pending_frame = frame
        if not self._frame_flush_scheduled:
            self._frame_flush_scheduled = True
            QTimer.singleShot(0, self._flush_pending_frame)

    def _flush_pending_frame(self):
        self._frame_flush_scheduled = False
        frame = self._pending_frame
        self._pending_frame = None
        if frame is None:
            return
        try:
            import numpy as np

            arr = np.ascontiguousarray(frame)
            if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 3:
                try:
                    import stream_log

                    stream_log.event(
                        "ui_frame_bad",
                        f"shape={getattr(arr, 'shape', None)} dtype={arr.dtype}",
                    )
                except Exception:
                    pass
                return
            height, width = arr.shape[:2]
            # copy() — QImage jinak může číst už přepsaný buffer → šum.
            image = QImage(
                arr.data,
                width,
                height,
                int(arr.strides[0]),
                QImage.Format.Format_RGB888,
            ).copy()
        except Exception:
            return
        first = self._frame_size[0] <= 0
        self._frame_size = (width, height)
        self._frame_ticks += 1
        now = time.monotonic()
        if now - self._fps_stamp >= 1.0:
            self._fps_shown = self._frame_ticks / max(0.001, now - self._fps_stamp)
            self._frame_ticks = 0
            self._fps_stamp = now
            self._refresh_stats()
        self._stage.set_frame(image)
        if first and not self.isFullScreen():
            self._sync_zoom_from_size()

    def _on_stream_status(self, text: str):
        self._stream_status = text
        self._refresh_placeholder()
        self._refresh_stats()

    def _style_mode_buttons(self):
        self._one_button.setStyleSheet(
            """
            QPushButton {
                color: white;
                background: #d4252b;
                border: none;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 700;
            }
            """
            if self._zoom == 100
            else """
            QPushButton {
                color: #2a2a2c;
                background: #f7f7f7;
                border: 1px solid #cfcfcf;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 600;
            }
            """
        )
        self._auto_button.setStyleSheet(
            """
            QPushButton {
                color: white;
                background: #d4252b;
                border: none;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 700;
            }
            """
            if self._auto_mode
            else """
            QPushButton {
                color: #2a2a2c;
                background: #f7f7f7;
                border: 1px solid #cfcfcf;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 600;
            }
            """
        )
        self._aot_button.setStyleSheet(
            """
            QPushButton {
                color: white;
                background: #3a3a3c;
                border: none;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 700;
            }
            """
            if self._always_on_top
            else """
            QPushButton {
                color: #2a2a2c;
                background: #f7f7f7;
                border: 1px solid #cfcfcf;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 600;
            }
            """
        )

    def _refresh_placeholder(self):
        name = self._device.get("name") or f"PC{self._pc_index + 1}"
        host = str(self._device.get("host") or "—")
        tip = "Klik = vstup · Esc = pustit · Drop = soubor"
        self._stage.message.setText(
            f"{self._stream_status}\n{name} · {host}\n{tip}"
        )

    def _content_base(self) -> tuple[int, int]:
        if self._frame_size[0] > 0 and self._frame_size[1] > 0:
            return self._frame_size
        bar = self._bar.height() if hasattr(self, "_bar") and self._bar.isVisible() else 30
        return STREAM_SIZE.width(), max(1, STREAM_SIZE.height() - bar)

    def _apply_zoom_geometry(self):
        if self.isFullScreen():
            self._refresh_stats()
            return
        content_w, content_h = self._content_base()
        bar = self._bar.height() if self._bar.isVisible() else 0
        scale = self._zoom / 100.0
        width = max(self.minimumWidth(), int(round(content_w * scale)))
        height = max(self.minimumHeight(), int(round(content_h * scale)) + bar)
        geo = QRect(self.x(), self.y(), width, height)
        self._ignore_resize_sync = True
        try:
            self.setGeometry(self._clamp(geo))
        finally:
            self._ignore_resize_sync = False
        # Po clampu na obrazovku přepočti skutečné %
        self._sync_zoom_from_size()

    def _sync_zoom_from_size(self):
        content_w, content_h = self._content_base()
        bar = self._bar.height() if self._bar.isVisible() else 0
        shown = max(1, self.height() - bar)
        self._zoom = max(25, min(400, int(round(100 * shown / max(1, content_h)))))
        self._refresh_stats()

    def _hit_edges(self, pos) -> int:
        edges = 0
        if pos.x() <= STREAM_EDGE:
            edges |= 1
        if pos.x() >= self.width() - STREAM_EDGE:
            edges |= 2
        if pos.y() <= STREAM_EDGE:
            edges |= 4
        if pos.y() >= self.height() - STREAM_EDGE:
            edges |= 8
        return edges

    def _edge_cursor(self, edges: int):
        if edges in (1 | 4, 2 | 8):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in (2 | 4, 1 | 8):
            return Qt.CursorShape.SizeBDiagCursor
        if edges & (1 | 2):
            return Qt.CursorShape.SizeHorCursor
        if edges & (4 | 8):
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    def _nudge_zoom(self, delta: int):
        self._zoom = min(400, max(25, self._zoom + delta))
        self._apply_zoom_geometry()

    def _zoom_native(self):
        self._zoom = 100
        self._apply_zoom_geometry()

    def _fit_window(self):
        if self.isFullScreen():
            self.showNormal()
            self._bar.show()
            self._native = False
        self.setGeometry(self._clamp(QRect(self.x(), self.y(), STREAM_SIZE.width(), STREAM_SIZE.height())))
        self._sync_zoom_from_size()

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self._bar.show()
            self._native = False
        else:
            self.showFullScreen()

    def _fullscreen_no_bar(self):
        self._native = True
        self._bar.hide()
        self.showFullScreen()

    def _toggle_aot(self):
        self._always_on_top = not self._always_on_top
        self.setWindowFlags(_stream_window_flags(self._always_on_top))
        self.show()
        self._style_mode_buttons()

    def set_name(self, name: str):
        self._device["name"] = name
        self.setWindowTitle(name)
        self._refresh_placeholder()

    def apply_theme(self):
        self.update()

    def place_near(self, anchor: QRect, slot: int):
        size = STREAM_SIZE
        origin = QRect(anchor.right() + 16, anchor.top() + slot * 36, size.width(), size.height())
        self.setGeometry(self._clamp(origin))

    def _clamp(self, rect: QRect) -> QRect:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return rect
        area = screen.availableGeometry()
        fitted = QRect(rect)
        if fitted.width() > area.width():
            fitted.setWidth(area.width())
        if fitted.height() > area.height():
            fitted.setHeight(area.height())
        if fitted.left() < area.left():
            fitted.moveLeft(area.left())
        if fitted.top() < area.top():
            fitted.moveTop(area.top())
        if fitted.right() > area.right():
            fitted.moveRight(area.right())
        if fitted.bottom() > area.bottom():
            fitted.moveBottom(area.bottom())
        return fitted

    def showEvent(self, event):
        super().showEvent(event)
        self._place_grip()
        QTimer.singleShot(0, self._start_stream)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_grip()
        if not self._resizing and not self._ignore_resize_sync and not self.isFullScreen():
            self._sync_zoom_from_size()

    def _place_grip(self):
        if hasattr(self, "_grip"):
            self._grip.move(self.width() - self._grip.width(), self.height() - self._grip.height())
            self._grip.raise_()

    def eventFilter(self, obj, event):
        if obj is self._stage:
            etype = event.type()
            # Drag & drop souborů na obraz
            if etype == QEvent.Type.DragEnter:
                mime = event.mimeData()
                if mime is not None and mime.hasUrls():
                    event.acceptProposedAction()
                    return True
            if etype == QEvent.Type.Drop:
                mime = event.mimeData()
                if mime is not None and mime.hasUrls():
                    paths = []
                    for url in mime.urls():
                        local = url.toLocalFile()
                        if local:
                            paths.append(local)
                    self._send_dropped_files(paths)
                    event.acceptProposedAction()
                    return True
            if self._input_grabbed and etype in (
                QEvent.Type.KeyPress,
                QEvent.Type.KeyRelease,
            ):
                # Stage má focus — klávesy by jinak nedorazily do StreamWindow.
                if event.key() == Qt.Key.Key_Escape and etype == QEvent.Type.KeyPress:
                    self._set_input_grabbed(False)
                    return True
                if event.isAutoRepeat():
                    return True
                key = QKeySequence(event.key()).toString() or event.text()
                self._send_control(
                    {
                        "t": "kd" if etype == QEvent.Type.KeyPress else "ku",
                        "k": event.text() or key,
                        "code": key,
                    }
                )
                return True
            if self._input_grabbed and etype in (
                QEvent.Type.MouseMove,
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonRelease,
                QEvent.Type.MouseButtonDblClick,
                QEvent.Type.Wheel,
            ):
                pos = event.position().toPoint() if hasattr(event, "position") else None
                norm = self._norm_from_stage(pos) if pos is not None else None
                if etype == QEvent.Type.MouseMove and norm is not None:
                    self._queue_mm(norm[0], norm[1])
                    return True
                if etype in (
                    QEvent.Type.MouseButtonPress,
                    QEvent.Type.MouseButtonDblClick,
                ):
                    if norm is None:
                        return True
                    btn = self._qt_button_index(event.button())
                    if btn == 2:
                        # Po pravém kliku neposílej mm — zavíralo by kontextové menu.
                        self._suppress_mm_until = time.monotonic() + 0.35
                        self._pending_mm = None
                    self._send_control(
                        {
                            "t": "md",
                            "b": btn,
                            "x": norm[0],
                            "y": norm[1],
                        }
                    )
                    return True
                if etype == QEvent.Type.MouseButtonRelease:
                    if norm is None:
                        norm = (0.5, 0.5)
                    btn = self._qt_button_index(event.button())
                    if btn == 2:
                        self._suppress_mm_until = time.monotonic() + 0.35
                        self._pending_mm = None
                    self._send_control(
                        {
                            "t": "mu",
                            "b": btn,
                            "x": norm[0],
                            "y": norm[1],
                        }
                    )
                    return True
                if etype == QEvent.Type.Wheel:
                    delta = int(event.angleDelta().y())
                    if delta:
                        self._send_control({"t": "mw", "d": delta})
                    return True
            if not self.isFullScreen():
                if etype == QEvent.Type.MouseMove:
                    local = self._stage.mapTo(self, event.position().toPoint())
                    if self._resizing:
                        self._continue_resize(event.globalPosition().toPoint())
                        return True
                    if not event.buttons():
                        self.setCursor(self._edge_cursor(self._hit_edges(local)))
                elif (
                    etype == QEvent.Type.MouseButtonPress
                    and event.button() == Qt.MouseButton.LeftButton
                ):
                    local = self._stage.mapTo(self, event.position().toPoint())
                    edges = self._hit_edges(local)
                    if edges:
                        self._begin_resize(edges, event.globalPosition().toPoint())
                        return True
                    # Klik do obrazu = chytit vstup
                    if self._norm_from_stage(event.position().toPoint()) is not None:
                        self._set_input_grabbed(True)
                        norm = self._norm_from_stage(event.position().toPoint())
                        if norm is not None:
                            self._send_control(
                                {"t": "md", "b": 0, "x": norm[0], "y": norm[1]}
                            )
                        return True
                elif etype == QEvent.Type.MouseButtonRelease:
                    self._end_resize()
        return super().eventFilter(obj, event)

    def _begin_resize(self, edges: int, global_pos):
        self._resizing = True
        self._resize_edges = edges
        self._resize_origin = global_pos
        self._resize_geo = QRect(self.geometry())

    def _continue_resize(self, global_pos):
        if self._resize_origin is None or self._resize_geo is None:
            return
        delta = global_pos - self._resize_origin
        geo = QRect(self._resize_geo)
        if self._resize_edges & 1:
            geo.setLeft(geo.left() + delta.x())
        if self._resize_edges & 2:
            geo.setRight(geo.right() + delta.x())
        if self._resize_edges & 4:
            geo.setTop(geo.top() + delta.y())
        if self._resize_edges & 8:
            geo.setBottom(geo.bottom() + delta.y())
        if geo.width() < self.minimumWidth():
            if self._resize_edges & 1:
                geo.setLeft(geo.right() - self.minimumWidth() + 1)
            else:
                geo.setWidth(self.minimumWidth())
        if geo.height() < self.minimumHeight():
            if self._resize_edges & 4:
                geo.setTop(geo.bottom() - self.minimumHeight() + 1)
            else:
                geo.setHeight(self.minimumHeight())
        self.setGeometry(self._clamp(geo))
        self._sync_zoom_from_size()

    def _end_resize(self):
        self._resizing = False
        self._resize_edges = 0
        self._resize_origin = None
        self._resize_geo = None

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self._input_grabbed:
                self._set_input_grabbed(False)
                event.accept()
                return
            if self.isFullScreen():
                self.showNormal()
                self._bar.show()
                self._native = False
                return
        if self._input_grabbed and not event.isAutoRepeat():
            key = QKeySequence(event.key()).toString() or event.text()
            self._send_control(
                {
                    "t": "kd",
                    "k": event.text() or key,
                    "code": key,
                }
            )
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self._input_grabbed and not event.isAutoRepeat():
            key = QKeySequence(event.key()).toString() or event.text()
            self._send_control(
                {
                    "t": "ku",
                    "k": event.text() or key,
                    "code": key,
                }
            )
            event.accept()
            return
        super().keyReleaseEvent(event)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            paths = [u.toLocalFile() for u in mime.urls() if u.toLocalFile()]
            self._send_dropped_files(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            child = self.childAt(pos)
            if isinstance(child, (QPushButton, QSizeGrip)):
                super().mousePressEvent(event)
                return
            edges = self._hit_edges(pos)
            if edges and not self.isFullScreen():
                self._begin_resize(edges, event.globalPosition().toPoint())
                event.accept()
                return
            if self._bar.isVisible() and self._bar.geometry().contains(pos):
                self._dragging = True
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self._resizing:
            self._continue_resize(event.globalPosition().toPoint())
            return
        if (
            self._dragging
            and self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            return
        if not event.buttons() and not self.isFullScreen():
            self.setCursor(self._edge_cursor(self._hit_edges(pos)))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._dragging = False
        self._end_resize()
        super().mouseReleaseEvent(event)

    def closeEvent(self, event):
        self._stop_stream()
        self._owner._forget_stream(self._device, self._pc_index)
        super().closeEvent(event)


class SettingsWindow(QWidget):
    """Nastavení ve stejném rozložení jako přepínač monitoru: jméno počítače a jeho vstup."""

    def __init__(self, owner: "VibeWindow"):
        super().__init__()
        self._owner = owner
        self._dragging = False
        self._drag_offset = None
        self._glass_ready = False
        self._draft_accent = owner.settings["accent"]
        self._tabs: list[QPushButton] = []
        self._name_fields: list[QLineEdit] = []
        self._input_boxes: list[QComboBox] = []
        self._host_fields: list[QLineEdit] = []
        self._color_buttons: dict[str, QPushButton] = {}

        self.setWindowTitle("Nastavení")
        self.setWindowIcon(_app_icon())
        self.setWindowFlags(
            _window_flags(
                always_on_top=bool(owner.settings.get("always_on_top", True)),
                tray_tool=(sys.platform == "win32"),
            )
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setStyleSheet("QWidget { background: transparent; color: white; }")
        self.setFixedSize(660, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(10)
        root.addLayout(self._build_header())
        root.addLayout(self._build_tabs())

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")
        self._stack.addWidget(self._build_monitor_page())
        self._stack.addWidget(self._build_widget_page())
        self._stack.addWidget(self._build_pip_page())
        self._stack.addWidget(self._build_pointer_page())
        root.addWidget(self._stack, 1)
        root.addLayout(self._build_buttons())
        self._show_page(0)
        self._load_form()

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        close = QPushButton()
        close.setFixedSize(16, 16)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet("QPushButton { background: #e23d3d; border: none; border-radius: 8px; }")
        close.clicked.connect(self._close)
        header.addStretch(1)
        header.addWidget(close)
        return header

    def _build_tabs(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        for index, text in enumerate(("Monitor", "Widget", "PIP", "Myš/klávesnice")):
            button = QPushButton(text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(36)
            button.clicked.connect(lambda _checked=False, i=index: self._show_page(i))
            self._tabs.append(button)
            row.addWidget(button, 1)
        return row

    def _show_page(self, index: int):
        self._stack.setCurrentIndex(index)
        for tab_index, button in enumerate(self._tabs):
            if tab_index == index:
                button.setStyleSheet(
                    """
                    QPushButton {
                        color: white;
                        background: #d4252b;
                        border: none;
                        border-radius: 8px;
                        font-size: 14px;
                        font-weight: 700;
                    }
                    """
                )
            else:
                button.setStyleSheet(
                    """
                    QPushButton {
                        color: #3a3550;
                        background: rgba(255, 255, 255, 210);
                        border: none;
                        border-radius: 8px;
                        font-size: 14px;
                        font-weight: 600;
                    }
                    QPushButton:hover { background: white; }
                    """
                )

    def _build_monitor_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 0)
        layout.setSpacing(8)
        layout.addWidget(self._section("POČÍTAČE"))

        self._this_pc = self._combo()
        layout.addWidget(self._form_row("Tento počítač", self._this_pc))
        order_hint = QLabel("Pořadí vždy: Admin-Pc → Mac-Mini → MacBook (LAN sync podle slotu).")
        order_hint.setWordWrap(True)
        order_hint.setStyleSheet(
            "color: rgba(255,255,255,180); font-size: 11px; background: transparent;"
        )
        layout.addWidget(order_hint)
        for index in range(3):
            if index == 2:
                self._third = QCheckBox("Třetí počítač")
                self._third.setChecked(True)
                self._third.setEnabled(False)
                self._third.setStyleSheet(
                    "QCheckBox { color: rgba(255,255,255,160); background: transparent; font-size: 13px; spacing: 8px; }"
                )
                layout.addWidget(self._third)
            name = self._field()
            name.setText(_canonical_pc_name(index))
            name.setReadOnly(True)
            box = self._combo()
            box.currentIndexChanged.connect(lambda _i, slot=index: self._claim_input(slot))
            self._name_fields.append(name)
            self._input_boxes.append(box)
            layout.addWidget(self._form_row(f"Název ({_canonical_pc_name(index)})", name))
            layout.addWidget(
                self._form_row(f"{_canonical_pc_name(index)} na vstupu monitoru", box)
            )
        layout.addStretch(1)
        return page

    def _build_widget_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 0)
        layout.setSpacing(10)
        layout.addWidget(self._section("VZHLED"))
        self._always_on_top = QCheckBox("Vždy nahoře (nad ostatními okny)")
        self._always_on_top.setStyleSheet(
            "QCheckBox { color: white; background: transparent; font-size: 13px; spacing: 8px; }"
        )
        layout.addWidget(self._always_on_top)
        if sys.platform == "win32":
            tray_note = QLabel(
                f"Windows: {APP_NAME} běží v oznamovací oblasti (tray), ne na taskbaru."
            )
            tray_note.setWordWrap(True)
            tray_note.setStyleSheet(
                "color: rgba(255,255,255,170); font-size: 11px; background: transparent;"
            )
            layout.addWidget(tray_note)
        layout.addWidget(self._section("AKTUALIZACE"))
        self._update_version = QLabel(f"Verze {APP_VERSION}")
        self._update_version.setStyleSheet(
            "color: rgba(255,255,255,200); font-size: 12px; background: transparent;"
        )
        layout.addWidget(self._update_version)
        self._update_enabled = QCheckBox("Automatické aktualizace (GitHub Releases)")
        self._update_enabled.setStyleSheet(
            "QCheckBox { color: white; background: transparent; font-size: 13px; spacing: 8px; }"
        )
        layout.addWidget(self._update_enabled)
        self._update_token = self._field()
        self._update_token.setPlaceholderText("GH token (privátní repo) · classic/PAT read:packages,repo")
        self._update_token.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self._form_row("GitHub token", self._update_token))
        self._update_btn = QPushButton("Zkontrolovat teď")
        self._update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_btn.setFixedHeight(32)
        self._update_btn.setStyleSheet(
            """
            QPushButton {
                color: #3a3550;
                background: rgba(255, 255, 255, 220);
                border: none;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 600;
            }
            QPushButton:hover { background: white; }
            QPushButton:disabled { color: rgba(80,80,90,160); background: rgba(255,255,255,120); }
            """
        )
        self._update_btn.clicked.connect(self._check_update_now)
        layout.addWidget(self._update_btn)
        self._update_status = QLabel("")
        self._update_status.setWordWrap(True)
        self._update_status.setStyleSheet(
            "color: rgba(255,255,255,180); font-size: 12px; background: transparent;"
        )
        layout.addWidget(self._update_status)
        layout.addWidget(self._plain_label("Barva"))
        layout.addLayout(self._build_colors())
        layout.addWidget(self._plain_label("Průhlednost"))
        slider_row = QHBoxLayout()
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, 100)
        self._slider.valueChanged.connect(self._show_transparency)
        self._opacity_value = QLabel("0 %")
        self._opacity_value.setStyleSheet(
            "color: white; font-size: 13px; background: transparent;"
        )
        slider_row.addWidget(self._slider, 1)
        slider_row.addWidget(self._opacity_value)
        layout.addLayout(slider_row)
        self._style_slider()
        layout.addWidget(self._section("PORTY"))
        layout.addWidget(self._form_row("Aktivní vstup", self._color_choice("active")))
        layout.addWidget(self._plain_label("Průhlednost"))
        alpha_row = QHBoxLayout()
        self._color_alpha = QSlider(Qt.Orientation.Horizontal)
        self._color_alpha.setRange(0, 100)
        self._color_alpha.valueChanged.connect(self._set_color_alpha)
        self._color_alpha_value = QLabel("60 %")
        self._color_alpha_value.setStyleSheet(
            "color: white; font-size: 13px; background: transparent;"
        )
        alpha_row.addWidget(self._color_alpha, 1)
        alpha_row.addWidget(self._color_alpha_value)
        layout.addLayout(alpha_row)
        self._style_slider()
        layout.addStretch(1)
        return page

    def _scroll_page(self, content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            """
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical {
                background: transparent;
                width: 8px;
                margin: 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(255,255,255,90);
                border-radius: 4px;
                min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            """
        )
        content.setStyleSheet("background: transparent;")
        scroll.setWidget(content)
        return scroll

    def _build_pip_page(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 4, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._section("RUSTDESK HOST"))
        hint = QLabel(
            "Synology hbbs/hbbr + Key (id_ed25519.pub) → společné heslo → "
            "Připravit tento PC. ID/heslo po LAN. Win: UAC · Mac: admin."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "color: rgba(255,255,255,180); font-size: 11px; background: transparent;"
        )
        layout.addWidget(hint)
        self._rd_id_server = self._field()
        self._rd_id_server.setPlaceholderText(rustdesk_bridge.DEFAULT_ID_SERVER)
        layout.addWidget(self._form_row("ID server", self._rd_id_server))
        self._rd_relay_server = self._field()
        self._rd_relay_server.setPlaceholderText(rustdesk_bridge.DEFAULT_RELAY_SERVER)
        layout.addWidget(self._form_row("Relay server", self._rd_relay_server))
        self._rd_key = self._field()
        self._rd_key.setPlaceholderText("veřejný klíč ze Synology id_ed25519.pub")
        layout.addWidget(self._form_row("Key", self._rd_key))
        self._rd_host_password = self._field()
        self._rd_host_password.setPlaceholderText("společné RD heslo")
        self._rd_host_password.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self._form_row("Společné heslo", self._rd_host_password))
        self._rd_local_id = self._field()
        self._rd_local_id.setPlaceholderText("lokální RustDesk ID")
        self._rd_local_id.setReadOnly(True)
        layout.addWidget(self._form_row("Lokální ID", self._rd_local_id))
        self._rd_prepare_btn = QPushButton("Připravit tento PC")
        self._rd_prepare_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rd_prepare_btn.setFixedHeight(32)
        self._rd_prepare_btn.setStyleSheet(
            """
            QPushButton {
                color: #3a3550;
                background: rgba(255, 255, 255, 220);
                border: none;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 600;
            }
            QPushButton:hover { background: white; }
            QPushButton:disabled { color: rgba(80,80,90,160); background: rgba(255,255,255,120); }
            """
        )
        self._rd_prepare_btn.clicked.connect(self._prepare_rustdesk_host)
        layout.addWidget(self._rd_prepare_btn)
        self._rd_prepare_status = QLabel("")
        self._rd_prepare_status.setWordWrap(True)
        self._rd_prepare_status.setStyleSheet(
            "color: rgba(255,255,255,200); font-size: 12px; background: transparent;"
        )
        layout.addWidget(self._rd_prepare_status)

        layout.addWidget(self._section("STREAM"))
        peer_hint = QLabel("Doplní se z LAN; ruční úprava je možná.")
        peer_hint.setWordWrap(True)
        peer_hint.setStyleSheet(
            "color: rgba(255,255,255,180); font-size: 11px; background: transparent;"
        )
        layout.addWidget(peer_hint)
        self._rd_id_fields: list[QLineEdit] = []
        self._rd_pw_fields: list[QLineEdit] = []
        for index in range(3):
            field = self._field()
            field.setPlaceholderText("např. 10.0.2.12")
            self._host_fields.append(field)
            layout.addWidget(self._form_row(f"Adresa PC{index + 1}", field))
            rd_id = self._field()
            rd_id.setPlaceholderText("RustDesk ID")
            self._rd_id_fields.append(rd_id)
            layout.addWidget(self._form_row(f"RustDesk ID PC{index + 1}", rd_id))
            rd_pw = self._field()
            rd_pw.setPlaceholderText("heslo RD")
            rd_pw.setEchoMode(QLineEdit.EchoMode.Password)
            self._rd_pw_fields.append(rd_pw)
            layout.addWidget(self._form_row(f"RustDesk heslo PC{index + 1}", rd_pw))
        layout.addWidget(self._section("BARVY"))
        layout.addWidget(self._form_row("Barva PIP", self._color_choice("pip")))
        layout.addWidget(self._form_row("Vstup u PIP", self._color_choice("pip_input")))
        layout.addStretch(1)
        return self._scroll_page(content)

    def _build_pointer_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 0)
        layout.setSpacing(10)
        layout.addWidget(self._section("MYŠ / KLÁVESNICE"))
        self._input_fx = QCheckBox("Efekt při aktivaci vstupu (klik do streamu)")
        self._input_fx.setStyleSheet(
            "QCheckBox { color: white; background: transparent; font-size: 13px; spacing: 8px; }"
        )
        self._show_cursor = QCheckBox("Zobrazit kurzor ve streamovaném obraze")
        self._show_cursor.setStyleSheet(
            "QCheckBox { color: white; background: transparent; font-size: 13px; spacing: 8px; }"
        )
        self._input_fx_style = self._combo()
        for key, label in INPUT_FX_STYLES:
            self._input_fx_style.addItem(label, key)
        self._preview_fx_btn = QPushButton("Náhled efektu")
        self._preview_fx_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._preview_fx_btn.setFixedHeight(32)
        self._preview_fx_btn.setStyleSheet(
            """
            QPushButton {
                color: #3a3550;
                background: rgba(255, 255, 255, 220);
                border: none;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 600;
            }
            QPushButton:hover { background: white; }
            """
        )
        self._preview_fx_btn.clicked.connect(self._preview_input_fx)
        layout.addWidget(self._input_fx)
        layout.addWidget(self._form_row("Styl efektu", self._input_fx_style))
        layout.addWidget(self._preview_fx_btn)
        layout.addWidget(self._show_cursor)
        hint = QLabel(
            "Klik do PIP chytí vstup (Esc pustí).\n"
            "Win→Mac: na Macu musí mít Zpřístupnění proces z ./spustit.command "
            "(Terminal nebo python z .venv.nosync) — jinak jde jen pohyb, ne klik."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "color: rgba(255,255,255,170); font-size: 12px; background: transparent;"
        )
        layout.addWidget(hint)
        layout.addStretch(1)
        return page

    def _preview_input_fx(self):
        """Náhled efektu na dočasném StreamWindow-like overlay nad nastavením."""
        style = self._input_fx_style.currentData() or "flash"
        self._owner.settings["input_fx_style"] = str(style)
        self._owner.settings["input_fx"] = True
        # Najdi otevřený stream, jinak jen ulož volbu.
        for window in getattr(self._owner, "_streams", {}).values():
            if hasattr(window, "_play_input_fx"):
                window._play_input_fx()
                return
        # Žádný stream — ukaž malý náhled přímo tady
        accent = QColor(self._draft_colors.get("pip_input") or "#E2B43A")
        flash = QFrame(self)
        flash.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        flash.setGeometry(self.rect().adjusted(40, 80, -40, -80))
        flash.setStyleSheet(
            f"background: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 40%);"
            f"border: 3px solid {accent.name()}; border-radius: 12px;"
        )
        flash.show()
        flash.raise_()
        QTimer.singleShot(450, flash.deleteLater)

    def _color_choice(self, key: str) -> QPushButton:
        button = QPushButton()
        button.setFixedSize(84, 28)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False, name=key: self._pick_port_color(name))
        self._color_buttons[key] = button
        return button

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        for text, handler in (
            ("Zavřít", self._close),
            ("Použít", self._apply),
        ):
            button = QPushButton(text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedSize(148, 36)
            button.setStyleSheet(
                """
                QPushButton {
                    color: #3a3550;
                    background: rgba(255, 255, 255, 220);
                    border: none;
                    border-radius: 8px;
                    font-size: 14px;
                    font-weight: 600;
                }
                QPushButton:hover { background: white; }
                """
            )
            button.clicked.connect(handler)
            row.addWidget(button)
        row.addStretch(1)
        return row

    def _section(self, text: str) -> QWidget:
        wrap = QWidget()
        wrap.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        title = QLabel(text)
        title.setStyleSheet(
            "color: rgba(255,255,255,220); font-size: 11px; font-weight: 700; background: transparent;"
        )
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background: rgba(255,255,255,90); border: none;")
        layout.addWidget(title)
        layout.addWidget(line)
        return wrap

    def _plain_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("color: white; font-size: 13px; background: transparent;")
        return label

    def _form_row(self, text: str, widget: QWidget) -> QWidget:
        """Pevný řádek (ne jen layout) — při málo místa se nepřekrývají pole."""
        wrap = QWidget()
        wrap.setStyleSheet("background: transparent;")
        wrap.setFixedHeight(36)
        wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(12)
        label = self._plain_label(text)
        label.setFixedWidth(168)
        row.addWidget(label)
        row.addWidget(widget, 1)
        return wrap

    def _field(self) -> QLineEdit:
        field = QLineEdit()
        field.setFixedHeight(32)
        field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        field.setStyleSheet(
            """
            QLineEdit {
                color: #2c2740;
                background: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 14px;
            }
            """
        )
        return field

    def _combo(self) -> QComboBox:
        box = QComboBox()
        box.setFixedHeight(32)
        box.setStyleSheet(
            """
            QComboBox {
                color: #2c2740;
                background: white;
                border: none;
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 14px;
            }
            QComboBox::drop-down { border: none; width: 28px; }
            QComboBox::down-arrow { image: url(%s); width: 10px; height: 6px; }
            QComboBox QAbstractItemView {
                color: #2c2740;
                background: white;
                selection-background-color: #ece7f4;
            }
            """
            % _combo_arrow()
        )
        return box

    def _build_colors(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self._swatches: list[QPushButton] = []
        for hex_color in ACCENTS:
            button = QPushButton()
            button.setFixedSize(22, 22)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, color=hex_color: self._pick_color(color))
            self._swatches.append(button)
            row.addWidget(button)
        row.addStretch(1)
        self._style_swatches()
        return row

    def _style_swatches(self):
        current = self._draft_accent
        for button, hex_color in zip(self._swatches, ACCENTS):
            border = "white" if hex_color == current else "rgba(255,255,255,40)"
            width = 2 if hex_color == current else 1
            button.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {hex_color};
                    border: {width}px solid {border};
                    border-radius: 11px;
                }}
                """
            )

    def _style_slider(self):
        accent = self._draft_accent
        style = f"""
            QSlider::groove:horizontal {{
                height: 4px;
                background: rgba(255, 255, 255, 36);
                border-radius: 2px;
            }}
            QSlider::sub-page:horizontal {{
                background: {accent};
                border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                background: white;
                width: 14px;
                margin: -6px 0;
                border-radius: 7px;
            }}
            """
        self._slider.setStyleSheet(style)
        if getattr(self, "_color_alpha", None) is not None:
            self._color_alpha.setStyleSheet(style)

    def _show_transparency(self, value: int):
        self._opacity_value.setText(f"{value} %")
        self._preview_theme()

    def _pick_color(self, hex_color: str):
        self._draft_accent = hex_color
        self._preview_theme()

    def _preview_theme(self):
        self._owner.settings["accent"] = self._draft_accent
        self._owner.settings["transparency"] = self._slider.value() / 100
        self._owner.settings["colors"] = dict(self._draft_colors)
        self._style_swatches()
        self._style_slider()
        self._style_color_buttons()
        self._owner.apply_theme()
        self.update()

    def _remember_theme(self):
        self._committed_accent = self._owner.settings["accent"]
        self._committed_transparency = self._owner.settings["transparency"]
        self._committed_colors = dict(self._owner.settings["colors"])

    def _pick_port_color(self, key: str):
        chosen = QColorDialog.getColor(QColor(self._draft_colors[key]), self, "Barva")
        if not chosen.isValid():
            return
        self._draft_colors[key] = chosen.name()
        self._preview_theme()

    def _set_color_alpha(self, value: int):
        self._draft_colors["alpha"] = value / 100
        self._color_alpha_value.setText(f"{value} %")
        self._preview_theme()

    def _load_form(self):
        settings = self._owner.settings
        self._remember_theme()
        self._draft_accent = self._committed_accent
        self._draft_colors = dict(self._committed_colors)
        self._third.blockSignals(True)
        self._third.setChecked(bool(settings.get("third_pc", True)))
        self._third.blockSignals(False)
        devices = settings.get("devices") or []
        for index, pc in enumerate(settings["pcs"]):
            self._name_fields[index].setText(pc["name"])
            host = ""
            rd_id = ""
            rd_pw = ""
            if index < len(devices) and isinstance(devices[index], dict):
                host = str(devices[index].get("host") or "")
                rd_id = str(devices[index].get("rustdesk_id") or "")
                rd_pw = str(devices[index].get("rustdesk_password") or "")
            self._host_fields[index].setText(host)
            if index < len(self._rd_id_fields):
                self._rd_id_fields[index].setText(rd_id)
            if index < len(self._rd_pw_fields):
                self._rd_pw_fields[index].setText(rd_pw)
            self._set_pc_enabled(index, index < 2 or self._third.isChecked())
        if hasattr(self, "_rd_host_password"):
            self._rd_host_password.setText(str(settings.get("rustdesk_host_password") or ""))
        if hasattr(self, "_rd_local_id"):
            self._rd_local_id.setText(str(settings.get("rustdesk_local_id") or ""))
        if hasattr(self, "_rd_id_server"):
            self._rd_id_server.setText(
                str(
                    settings.get("rustdesk_id_server")
                    or rustdesk_bridge.DEFAULT_ID_SERVER
                )
            )
        if hasattr(self, "_rd_relay_server"):
            self._rd_relay_server.setText(
                str(
                    settings.get("rustdesk_relay_server")
                    or rustdesk_bridge.DEFAULT_RELAY_SERVER
                )
            )
        if hasattr(self, "_rd_key"):
            self._rd_key.setText(str(settings.get("rustdesk_key") or ""))
        if hasattr(self, "_rd_prepare_status"):
            self._rd_prepare_status.setText("")
        self._slider.blockSignals(True)
        self._slider.setValue(int(self._committed_transparency * 100))
        self._slider.blockSignals(False)
        self._opacity_value.setText(f"{self._slider.value()} %")
        percent = int(round(_role_alpha(self._draft_colors) * 100))
        self._color_alpha.blockSignals(True)
        self._color_alpha.setValue(percent)
        self._color_alpha.blockSignals(False)
        self._color_alpha_value.setText(f"{percent} %")
        self._style_swatches()
        self._style_slider()
        self._style_color_buttons()
        self._input_fx.setChecked(bool(settings.get("input_fx", True)))
        self._show_cursor.setChecked(bool(settings.get("show_cursor", True)))
        if hasattr(self, "_always_on_top"):
            self._always_on_top.setChecked(bool(settings.get("always_on_top", True)))
        if hasattr(self, "_update_enabled"):
            self._update_enabled.setChecked(bool(settings.get("update_enabled", True)))
        if hasattr(self, "_update_token"):
            self._update_token.setText(str(settings.get("update_github_token") or ""))
        if hasattr(self, "_update_version"):
            self._update_version.setText(f"Verze {APP_VERSION}")
        if hasattr(self, "_update_status"):
            self._update_status.setText("")
        style = str(settings.get("input_fx_style") or "flash")
        found = self._input_fx_style.findData(style)
        self._input_fx_style.setCurrentIndex(found if found >= 0 else 0)
        self.reload_inputs()
        self._fill_this_pc()

    def reload_inputs(self):
        choices = self._owner.input_choices()
        for index, box in enumerate(self._input_boxes):
            saved = self._owner.settings["pcs"][index].get("input")
            current = box.currentData()
            selected = current if current is not None else (-1 if saved is None else saved)
            box.blockSignals(True)
            box.clear()
            box.addItem("—", -1)
            for code, port in choices:
                box.addItem(port, int(code))
            found = box.findData(int(selected) if selected is not None else -1)
            box.setCurrentIndex(found if found >= 0 else 0)
            box.blockSignals(False)

    def _fill_this_pc(self):
        current = self._this_pc.currentData()
        if current is None:
            current = self._owner.settings.get("this_pc", 0)
        self._this_pc.blockSignals(True)
        self._this_pc.clear()
        for index in range(3):
            name = _canonical_pc_name(index)
            if index < len(self._name_fields):
                self._name_fields[index].setText(name)
            self._this_pc.addItem(f"{name} · slot {index + 1}", index)
        found = self._this_pc.findData(current)
        self._this_pc.setCurrentIndex(found if found >= 0 else 0)
        self._this_pc.blockSignals(False)

    def _third_toggled(self, checked: bool):
        self._set_pc_enabled(2, checked)
        if not checked and self._this_pc.currentData() == 2:
            self._this_pc.setCurrentIndex(0)
        self._fill_this_pc()

    def _set_pc_enabled(self, index: int, enabled: bool):
        # Názvy jsou pevné (Admin-Pc / Mac-Mini / MacBook) — vždy viditelné.
        if index < len(self._name_fields):
            self._name_fields[index].setText(_canonical_pc_name(index))
            self._name_fields[index].setEnabled(True)
        self._input_boxes[index].setEnabled(enabled)
        if index < len(self._host_fields):
            self._host_fields[index].setEnabled(enabled)
        if index < len(getattr(self, "_rd_id_fields", [])):
            self._rd_id_fields[index].setEnabled(enabled)
        if index < len(getattr(self, "_rd_pw_fields", [])):
            self._rd_pw_fields[index].setEnabled(enabled)

    def _claim_input(self, index: int):
        code = self._input_boxes[index].currentData()
        if code is None or int(code) < 0:
            return
        for other, box in enumerate(self._input_boxes):
            if other != index and box.currentData() == code:
                box.blockSignals(True)
                box.setCurrentIndex(0)
                box.blockSignals(False)

    def _prepare_rustdesk_host(self):
        password = ""
        if hasattr(self, "_rd_host_password"):
            password = self._rd_host_password.text().strip()
        if not password:
            self._rd_prepare_status.setText("Nejdřív vyplň společné RD heslo.")
            return
        id_server = (
            self._rd_id_server.text().strip()
            if hasattr(self, "_rd_id_server")
            else ""
        ) or rustdesk_bridge.DEFAULT_ID_SERVER
        relay_server = (
            self._rd_relay_server.text().strip()
            if hasattr(self, "_rd_relay_server")
            else ""
        ) or rustdesk_bridge.DEFAULT_RELAY_SERVER
        key = self._rd_key.text().strip() if hasattr(self, "_rd_key") else ""
        self._owner.settings["rustdesk_id_server"] = id_server[:120]
        self._owner.settings["rustdesk_relay_server"] = relay_server[:120]
        self._owner.settings["rustdesk_key"] = key[:200]
        self._owner.settings["rustdesk_host_password"] = password[:128]
        self._rd_prepare_btn.setEnabled(False)
        self._rd_prepare_status.setText(
            "Připravuji RustDesk…"
            if key
            else "Připravuji… (bez Key doplň id_ed25519.pub a spusť znovu)"
        )
        self._owner.start_rustdesk_prepare(
            password,
            id_server=id_server,
            relay_server=relay_server,
            key=key,
        )

    def _check_update_now(self):
        if hasattr(self, "_update_btn"):
            self._update_btn.setEnabled(False)
        if hasattr(self, "_update_status"):
            self._update_status.setText("Kontroluji…")
        # Ulož zap/vyp + token hned, ať background checker vidí stav.
        if hasattr(self, "_update_enabled"):
            self._owner.settings["update_enabled"] = self._update_enabled.isChecked()
        if hasattr(self, "_update_token"):
            self._owner.settings["update_github_token"] = (
                self._update_token.text().strip()[:200]
            )
        self._owner.start_update_check(force=True)

    def set_update_status(self, text: str):
        if hasattr(self, "_update_status"):
            self._update_status.setText(str(text or ""))
        if hasattr(self, "_update_btn"):
            self._update_btn.setEnabled(True)

    def set_prepare_status(self, text: str):
        if hasattr(self, "_rd_prepare_status"):
            self._rd_prepare_status.setText(str(text or ""))

    def set_prepare_done(self, result: dict):
        if hasattr(self, "_rd_prepare_btn"):
            self._rd_prepare_btn.setEnabled(True)
        ok = bool(result.get("ok"))
        msg = str(result.get("message") or "")
        rd_id = str(result.get("id") or "")
        if hasattr(self, "_rd_prepare_status"):
            self._rd_prepare_status.setText(msg)
        if ok and rd_id and hasattr(self, "_rd_local_id"):
            self._rd_local_id.setText(rd_id)
        # Doplň heslo do prázdných per-device polí.
        host_pw = ""
        if hasattr(self, "_rd_host_password"):
            host_pw = self._rd_host_password.text().strip()
        if host_pw:
            for field in getattr(self, "_rd_pw_fields", []):
                if not field.text().strip():
                    field.setText(host_pw)

    def refresh_device_rd_fields(self):
        """Po LAN sync obnov RD pole bez přepsání celého formuláře."""
        devices = self._owner.settings.get("devices") or []
        for index in range(min(3, len(self._rd_id_fields))):
            if index >= len(devices) or not isinstance(devices[index], dict):
                continue
            rd_id = str(devices[index].get("rustdesk_id") or "")
            rd_pw = str(devices[index].get("rustdesk_password") or "")
            host = str(devices[index].get("host") or "")
            if index < len(self._host_fields) and host:
                self._host_fields[index].setText(host)
            if rd_id:
                self._rd_id_fields[index].setText(rd_id)
            if rd_pw:
                self._rd_pw_fields[index].setText(rd_pw)
        local = str(self._owner.settings.get("rustdesk_local_id") or "")
        if local and hasattr(self, "_rd_local_id"):
            self._rd_local_id.setText(local)

    def _apply(self):
        settings = self._owner.settings
        pcs = []
        for index in range(3):
            name = _canonical_pc_name(index)
            code = self._input_boxes[index].currentData()
            pcs.append(
                {
                    "name": name,
                    "input": None if code is None or int(code) < 0 else int(code),
                }
            )
        settings["pcs"] = pcs
        settings["third_pc"] = True
        settings["this_pc"] = int(self._this_pc.currentData() or 0)
        settings["accent"] = self._draft_accent
        settings["transparency"] = self._slider.value() / 100
        settings["colors"] = dict(self._draft_colors)
        settings["input_fx"] = self._input_fx.isChecked()
        settings["show_cursor"] = self._show_cursor.isChecked()
        if hasattr(self, "_always_on_top"):
            settings["always_on_top"] = self._always_on_top.isChecked()
        if hasattr(self, "_update_enabled"):
            settings["update_enabled"] = self._update_enabled.isChecked()
        if hasattr(self, "_update_token"):
            settings["update_github_token"] = self._update_token.text().strip()[:200]
        settings["input_fx_style"] = str(
            self._input_fx_style.currentData() or "flash"
        )
        if not settings["input_fx"]:
            settings["input_fx_style"] = "none"
        host_pw = ""
        if hasattr(self, "_rd_host_password"):
            host_pw = self._rd_host_password.text().strip()[:128]
        settings["rustdesk_host_password"] = host_pw
        if hasattr(self, "_rd_local_id"):
            settings["rustdesk_local_id"] = self._rd_local_id.text().strip()[:64]
        if hasattr(self, "_rd_id_server"):
            settings["rustdesk_id_server"] = (
                self._rd_id_server.text().strip()[:120]
                or rustdesk_bridge.DEFAULT_ID_SERVER
            )
        if hasattr(self, "_rd_relay_server"):
            settings["rustdesk_relay_server"] = (
                self._rd_relay_server.text().strip()[:120]
                or rustdesk_bridge.DEFAULT_RELAY_SERVER
            )
        if hasattr(self, "_rd_key"):
            settings["rustdesk_key"] = self._rd_key.text().strip()[:200]
        stream_control.set_input_options(
            show_cursor=settings["show_cursor"],
            input_fx=settings["input_fx"],
        )
        self._remember_theme()
        devices = settings.setdefault("devices", [])
        while len(devices) < 3:
            devices.append(
                {
                    "name": _canonical_pc_name(len(devices)),
                    "host": "",
                    "online": True,
                }
            )
        for index, pc in enumerate(pcs):
            host = self._host_fields[index].text().strip()[:80]
            rd_id = ""
            rd_pw = ""
            if index < len(self._rd_id_fields):
                rd_id = self._rd_id_fields[index].text().strip()[:64]
            if index < len(self._rd_pw_fields):
                rd_pw = self._rd_pw_fields[index].text().strip()[:128]
            if not rd_pw and host_pw:
                rd_pw = host_pw
            entry = {
                "name": _canonical_pc_name(index),
                "host": host,
                "rustdesk_id": rd_id,
                "rustdesk_password": rd_pw,
                "online": True,
            }
            if rd_id:
                entry["stream"] = "rustdesk"
            elif host:
                entry["stream"] = "webrtc"
            if index < len(devices):
                devices[index].update(entry)
            else:
                devices.append(entry)
        devices, pcs_norm = _normalize_device_slots(devices, pcs)
        settings["devices"] = devices
        settings["pcs"] = pcs_norm
        save_settings(settings)
        self._owner.rebuild_devices()
        self._owner.apply_theme()
        self._owner.apply_window_behavior()
        self._owner._refresh_input_captions()
        self._owner.announce_rustdesk()

    def _close(self):
        self._owner.settings["accent"] = self._committed_accent
        self._owner.settings["transparency"] = self._committed_transparency
        self._owner.settings["colors"] = dict(self._committed_colors)
        self._draft_accent = self._committed_accent
        self._draft_colors = dict(self._committed_colors)
        self._owner.apply_theme()
        self.hide()

    def _style_color_buttons(self):
        for key, button in self._color_buttons.items():
            color = QColor(self._draft_colors.get(key) or "#888888")
            alpha = _role_alpha(self._draft_colors, key)
            button.setStyleSheet(
                f"""
                QPushButton {{
                    background: {_rgba(color, alpha)};
                    border: 2px solid rgba(255, 255, 255, 180);
                    border-radius: 6px;
                }}
                """
            )

    def refresh_theme(self):
        self._style_swatches()
        self._style_slider()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._load_form()
        if sys.platform == "win32" and not self._glass_ready:
            self._glass_ready = True
            _enable_windows_glass(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self._dragging
            and self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._dragging = False
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        paint_glass(
            self,
            QColor(self._owner.settings["accent"]),
            self._owner.settings["transparency"],
        )


class VibeWindow(QWidget):
    BASE = QSize(120, 300)
    HOVER = QSize(136, 312)

    def __init__(self):
        super().__init__()
        self.settings = load_settings()
        # GH token soubor vedle exe — auto-update privátního repa i bez UI.
        try:
            token = str(self.settings.get("update_github_token") or DEFAULT_GH_TOKEN).strip()
            token_path = Path(sys.executable).resolve().parent / "update_token.txt"
            if getattr(sys, "frozen", False) and token:
                if not token_path.is_file() or not token_path.read_text(encoding="utf-8").strip():
                    token_path.write_text(token + "\n", encoding="utf-8")
            elif token and not (Path(__file__).resolve().parent / "update_token.txt").is_file():
                (Path(__file__).resolve().parent / "update_token.txt").write_text(
                    token + "\n", encoding="utf-8"
                )
        except OSError:
            pass
        self._dragging = False
        self._drag_offset = None
        self._glass_ready = False
        self._target = QSize(self.BASE)
        self._rows: list[DeviceRow] = []
        self._input_rows: list[InputRow] = []
        self._pip_index: int | None = None
        self._streams: dict[int, StreamWindow] = {}
        self._rd_procs: dict[int, object] = {}
        self._settings_window: SettingsWindow | None = None
        self._monitor_task: _MonitorTask | None = None
        self._monitors_started = False
        self._stream_runtime_started = False
        self._last_monitors: list[monitors.MonitorInfo] = []
        self._pending_switch: tuple[str, int] | None = None
        self._input_retries = 0
        self._shared_active: dict[str, int] = {}
        self._sync_bridge = _InputSyncBridge()
        self._sync_bridge.active.connect(
            self._on_shared_active, Qt.ConnectionType.QueuedConnection
        )
        self._sync_bridge.rd.connect(
            self._on_rd_peer, Qt.ConnectionType.QueuedConnection
        )
        self._sync_bridge.prepare_status.connect(
            self._on_rd_prepare_status, Qt.ConnectionType.QueuedConnection
        )
        self._sync_bridge.prepare_done.connect(
            self._on_rd_prepare_done, Qt.ConnectionType.QueuedConnection
        )
        self._sync_bridge.update_status.connect(
            self._on_update_status, Qt.ConnectionType.QueuedConnection
        )
        self._sync_bridge.update_restart.connect(
            self._quit_for_update, Qt.ConnectionType.QueuedConnection
        )
        self._input_sync = input_sync.InputSync(
            on_active=lambda token, code: self._sync_bridge.active.emit(token, int(code)),
            on_rd=lambda payload: self._sync_bridge.rd.emit(payload),
        )
        self._rd_announce_timer = QTimer(self)
        self._rd_announce_timer.setInterval(30_000)
        self._rd_announce_timer.timeout.connect(self.announce_rustdesk)

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(_app_icon())
        self._force_quit = False
        self._tray: QSystemTrayIcon | None = None
        self.setWindowFlags(
            _window_flags(
                always_on_top=bool(self.settings.get("always_on_top", True)),
                tray_tool=(sys.platform == "win32"),
            )
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        if sys.platform == "win32":
            # Overlay nesmí při LAN sync / DWM překreslení krást fokus.
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setStyleSheet("QWidget { background-color: transparent; }")

        self._size_anim = QPropertyAnimation(self, b"geometry", self)
        self._size_anim.setDuration(280)
        self._size_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(8)
        root.addLayout(self._build_header())

        self._inputs_host = QWidget()
        self._input_layout = QVBoxLayout(self._inputs_host)
        self._input_layout.setContentsMargins(0, 0, 0, 0)
        self._input_layout.setSpacing(6)
        root.addWidget(self._inputs_host)
        self._show_input_status("Načítám…")

        self._devices_host = QWidget()
        self._device_layout = QVBoxLayout(self._devices_host)
        self._device_layout.setContentsMargins(0, 0, 0, 0)
        self._device_layout.setSpacing(6)
        root.addWidget(self._devices_host)
        self.rebuild_devices()
        self._fit_to_content(recenter=True)
        try:
            self._input_sync.start()
        except Exception as error:
            print(f"Input sync: {error}")
        self._rd_announce_timer.start()
        QTimer.singleShot(800, self.announce_rustdesk)
        # Mac/Win host: ať RD přijímá i bez ručně otevřeného okna.
        QTimer.singleShot(1200, self._ensure_rustdesk_host_online)
        if sys.platform == "win32":
            self._setup_tray()
        if sys.platform in ("win32", "darwin"):
            update_check.start_background_checker(
                APP_VERSION,
                enabled_getter=lambda: bool(self.settings.get("update_enabled", True)),
                repo_getter=lambda: str(
                    self.settings.get("update_repo") or update_check.DEFAULT_REPO
                ),
                token_getter=lambda: str(
                    self.settings.get("update_github_token") or ""
                ),
                on_status=lambda msg: self._sync_bridge.update_status.emit(str(msg)),
                on_updating=lambda: self._sync_bridge.update_restart.emit(),
            )

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        self._settings_button = QPushButton()
        self._settings_button.setFixedSize(22, 22)
        self._settings_button.setIcon(_gear_icon())
        self._settings_button.setIconSize(QSize(18, 18))
        self._settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_button.setToolTip("Nastavení")
        self._settings_button.clicked.connect(self.open_settings)
        close = QPushButton("×")
        close.setFixedSize(22, 22)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.close)
        close_style = """
            QPushButton {
                color: white;
                border: none;
                border-radius: 11px;
                background-color: rgba(255, 255, 255, 22);
                font-size: 14px;
            }
            QPushButton:hover { background-color: rgba(220, 70, 60, 230); }
        """
        self._settings_button.setStyleSheet(
            """
            QPushButton {
                border: none;
                border-radius: 11px;
                background: transparent;
            }
            QPushButton:hover { background-color: rgba(255, 255, 255, 36); }
            """
        )
        close.setStyleSheet(close_style)
        header.addStretch(1)
        header.addWidget(self._settings_button)
        header.addWidget(close)
        return header

    def rebuild_devices(self):
        # Bez updatesEnabled by clear_layout na Win vykreslil prázdný tenký pruh
        # (to problikávající „prázdné okno“ z fotky).
        self.setUpdatesEnabled(False)
        try:
            clear_layout(self._device_layout)
            self._rows.clear()

            heading = QLabel("PIP")
            heading.setStyleSheet(
                "color: rgba(255, 255, 255, 120); font-size: 10px; font-weight: 700; background: transparent;"
            )
            self._device_layout.addWidget(heading)

            third = bool(self.settings.get("third_pc", True))
            for index, pc in enumerate(self.settings.get("pcs") or []):
                if index == 2 and not third:
                    continue
                row = DeviceRow(index, f"PIP PC{index + 1}", self.settings["accent"], pc["name"])
                row.selected.connect(self._toggle_pip)
                self._rows.append(row)
                self._device_layout.addWidget(row)
            if self._pip_index is not None and all(
                row.index != self._pip_index for row in self._rows
            ):
                self._pip_index = None
            self._paint_roles()
            if self.isVisible():
                self._fit_to_content(recenter=False)
        finally:
            self.setUpdatesEnabled(True)

    def _paint_roles(self):
        colors = self.settings.get("colors") or {}
        active_color = colors.get("active") or "#E23B3B"
        pip_color = colors.get("pip") or "#3B6FD8"
        source_color = colors.get("pip_input") or "#E2B43A"
        alpha = _role_alpha(colors)
        active_alpha = pip_alpha = source_alpha = alpha
        pip_code = None
        if self._pip_index is not None:
            pcs = self.settings.get("pcs") or []
            if 0 <= self._pip_index < len(pcs):
                pip_code = pcs[self._pip_index].get("input")
        for row in self._input_rows:
            if row._active:
                row.set_fill(active_color, active_alpha)
            elif pip_code is not None and row.code == pip_code:
                row.set_fill(source_color, source_alpha)
            else:
                row.set_fill(None)
        for row in self._rows:
            row.set_fill(pip_color if row.index == self._pip_index else None, pip_alpha)

    def rename_device(self, index: int, name: str):
        for row in self._rows:
            if row.index == index:
                row.set_caption(f"PIP PC{index + 1}", name)
                break
        devices = self.settings["devices"]
        if 0 <= index < len(devices):
            window = self._streams.get(id(devices[index]))
            if window is not None:
                window.set_name(name)

    def apply_theme(self):
        for window in self._streams.values():
            window.apply_theme()
        self._paint_roles()
        self.update()
        if self._settings_window is not None:
            self._settings_window.refresh_theme()

    def apply_window_behavior(self):
        """Obnov always-on-top / tray flags po změně nastavení."""
        aot = bool(self.settings.get("always_on_top", True))
        visible = self.isVisible()
        self.setWindowFlags(
            _window_flags(always_on_top=aot, tray_tool=(sys.platform == "win32"))
        )
        if visible:
            self.show()
            if sys.platform == "win32":
                QTimer.singleShot(
                    0, lambda: _enable_windows_glass(self, no_activate=True)
                )
        if self._settings_window is not None:
            sw_visible = self._settings_window.isVisible()
            self._settings_window.setWindowFlags(
                _window_flags(always_on_top=aot, tray_tool=(sys.platform == "win32"))
            )
            if sw_visible:
                self._settings_window.show()

    def _setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(_app_icon(), self)
        tray.setToolTip(APP_NAME)
        menu = QMenu()
        act_show = QAction("Zobrazit", self)
        act_show.triggered.connect(self.show_from_tray)
        act_hide = QAction("Skrýt", self)
        act_hide.triggered.connect(self.hide)
        act_settings = QAction("Nastavení", self)
        act_settings.triggered.connect(self.open_settings)
        act_quit = QAction("Ukončit", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_show)
        menu.addAction(act_hide)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.show()
        self._tray = tray

    def _tray_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.isVisible():
                self.hide()
            else:
                self.show_from_tray()

    def show_from_tray(self):
        self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            QTimer.singleShot(
                0, lambda: _enable_windows_glass(self, no_activate=True)
            )

    def quit_app(self):
        """Skutečný exit — ne jen hide do tray (QuitOnLastWindowClosed=False)."""
        self._force_quit = True
        try:
            if self._tray is not None:
                self._tray.hide()
        except Exception:
            pass
        try:
            self.close()
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def open_settings(self):
        if self._settings_window is None:
            self._settings_window = SettingsWindow(self)
        self._settings_window.adjustSize()
        geo = self.frameGeometry()
        screen = self.screen().availableGeometry() if self.screen() else QApplication.primaryScreen().availableGeometry()
        x = geo.right() + 12
        if x + self._settings_window.width() > screen.right():
            x = max(screen.left(), geo.left() - self._settings_window.width() - 12)
        y = min(geo.top(), screen.bottom() - self._settings_window.height())
        self._settings_window.move(max(screen.left(), x), max(screen.top(), y))
        self._settings_window.show()
        self._settings_window.raise_()
        self._settings_window.activateWindow()

    def _toggle_pip(self, index: int):
        if self._pip_index == index:
            self._pip_index = None
            self._close_stream(index)
        else:
            previous = self._pip_index
            self._pip_index = index
            if previous is not None:
                self._close_stream(previous)
            self._open_stream(index)
        self._paint_roles()

    def _stream_device(self, index: int) -> dict | None:
        devices = self.settings.get("devices") or []
        pcs = self.settings.get("pcs") or []
        if 0 <= index < len(devices):
            device = devices[index]
        elif 0 <= index < len(pcs):
            device = {"name": pcs[index].get("name") or f"PC{index + 1}", "host": "—", "online": True}
        else:
            return None
        if 0 <= index < len(pcs) and pcs[index].get("name"):
            device["name"] = pcs[index]["name"]
        return device

    def _open_stream(self, index: int):
        device = self._stream_device(index)
        if device is None:
            return
        # RustDesk režim: jen RD okno, žádný Vibe PIP / WebRTC stream.
        if rustdesk_bridge.device_uses_rustdesk(device):
            rd_id = str(device.get("rustdesk_id") or "").strip()
            rd_pw = str(device.get("rustdesk_password") or "").strip()
            if not rd_pw:
                rd_pw = str(self.settings.get("rustdesk_host_password") or "").strip()
            try:
                # Předchozí session na stejném slotu zavři.
                old = self._rd_procs.pop(index, None)
                if old is not None:
                    rustdesk_bridge.disconnect(old, rd_id)
                proc = rustdesk_bridge.connect(rd_id, rd_pw)
                self._rd_procs[index] = proc
            except Exception as error:
                from PyQt6.QtWidgets import QMessageBox

                QMessageBox.warning(
                    self,
                    "RustDesk",
                    str(error),
                )
                self._pip_index = None
                self._paint_roles()
            return
        # WebRTC viewer potřebuje lokální runtime (když remote není RD).
        if not self._stream_runtime_started or not stream_rtc.get_runtime().running:
            self._stream_runtime_started = True
            try:
                stream_rtc.get_runtime().start()
            except Exception as error:
                print(f"Stream server: {error}")
        existing = self._streams.get(id(device))
        if existing is not None:
            existing.raise_()
            existing.activateWindow()
            return
        window = StreamWindow(self, device, index)
        self._streams[id(device)] = window
        window.place_near(self.frameGeometry(), max(0, len(self._streams) - 1))
        window.show()
        window.raise_()
        window.activateWindow()

    def _close_stream(self, index: int):
        device = self._stream_device(index)
        if device is None:
            return
        # RustDesk: druhé kliknutí zavře RD session okno.
        if rustdesk_bridge.device_uses_rustdesk(device) or index in self._rd_procs:
            rd_id = str((device or {}).get("rustdesk_id") or "").strip()
            proc = self._rd_procs.pop(index, None)
            rustdesk_bridge.disconnect(proc, rd_id)
            return
        window = self._streams.get(id(device))
        if window is not None:
            window.close()

    def _forget_stream(self, device: dict, pc_index: int):
        self._streams.pop(id(device), None)
        if self._pip_index == pc_index:
            self._pip_index = None
            self._paint_roles()

    def _item_height(self, item) -> int:
        widget = item.widget()
        if widget is not None:
            if widget is self._devices_host:
                return self._layout_height(self._device_layout)
            if widget is self._inputs_host:
                return self._layout_height(self._input_layout)
            if widget.maximumHeight() == widget.minimumHeight() and widget.minimumHeight() > 0:
                return widget.minimumHeight()
            hint = widget.sizeHint().height()
            return hint if hint > 0 else widget.minimumHeight()
        layout = item.layout()
        if layout is None:
            return item.sizeHint().height()
        return self._layout_height(layout)

    def _layout_height(self, layout) -> int:
        margins = layout.contentsMargins()
        heights = [self._item_height(layout.itemAt(i)) for i in range(layout.count())]
        heights = [height for height in heights if height > 0]
        if not heights:
            return margins.top() + margins.bottom()
        if isinstance(layout, QHBoxLayout):
            body = max(heights)
        else:
            extra = layout.spacing() * (len(heights) - 1)
            body = sum(heights) + extra
        return margins.top() + margins.bottom() + body

    def _fit_to_content(self, recenter: bool):
        width = 120
        height = self._layout_height(self.layout())
        self.BASE = QSize(width, height)
        self.HOVER = QSize(width + 16, height + 12)
        self._target = QSize(self.BASE)
        if self.minimumSize() != self.BASE or self.maximumSize() != self.HOVER:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setMinimumSize(self.BASE)
            self.setMaximumSize(self.HOVER)
        if recenter or not self.isVisible():
            screen = QApplication.primaryScreen()
            area = screen.availableGeometry() if screen is not None else None
            if area is None:
                x, y = 80, 80
            else:
                x = area.x() + (area.width() - width) // 2
                y = area.y() + (area.height() - height) // 2
        else:
            x, y = self.x(), self.y()
        # Na Win setGeometry při stejné velikosti zbytečně bliká (DWM).
        geo = self.geometry()
        if geo.x() == x and geo.y() == y and geo.width() == width and geo.height() == height:
            return
        self.setGeometry(x, y, width, height)

    def _animate_to(self, size: QSize):
        if self._target == size and self._size_anim.state() == QPropertyAnimation.State.Running:
            return
        self._target = QSize(size)
        end = QRect(self.geometry())
        center = self.geometry().center()
        end.setSize(size)
        end.moveCenter(center)
        self._size_anim.stop()
        self._size_anim.setStartValue(self.geometry())
        self._size_anim.setEndValue(end)
        self._size_anim.start()

    def _refit_later(self):
        if self.isVisible():
            self._fit_to_content(recenter=False)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._refit_later)
        if not self._monitors_started:
            self._monitors_started = True
            QTimer.singleShot(0, self._load_monitors)
        if not self._stream_runtime_started:
            self._stream_runtime_started = True
            QTimer.singleShot(0, self._start_stream_runtime)
        if sys.platform == "win32" and not self._glass_ready:
            self._glass_ready = True
            _enable_windows_glass(self, no_activate=True)

    def _needs_webrtc_host(self) -> bool:
        """WebRTC host jen když nějaké cizí zařízení nejede přes RustDesk."""
        this_pc = int(self.settings.get("this_pc") or 0)
        for index, device in enumerate(self.settings.get("devices") or []):
            if index == this_pc or not isinstance(device, dict):
                continue
            if not rustdesk_bridge.device_uses_rustdesk(device):
                return True
        return False

    def _start_stream_runtime(self):
        if not self._needs_webrtc_host():
            return
        try:
            if sys.platform == "darwin":
                if not stream_rtc.mac_screen_access():
                    print(stream_rtc.MAC_SCREEN_HINT)
                    stream_rtc.ensure_mac_screen_access()
                # Bez Zpřístupnění jde pohyb (warp), ale ne klik/klávesy z Windows.
                stream_control.ensure_mac_accessibility()
            stream_rtc.get_runtime().start()
        except Exception as error:
            print(f"Stream server: {error}")

    def enterEvent(self, event):
        self._animate_to(self.HOVER)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self._dragging:
            self._animate_to(self.BASE)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self._dragging
            and self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        was_dragging = self._dragging
        self._dragging = False
        if was_dragging and not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._animate_to(self.BASE)
        super().mouseReleaseEvent(event)

    def closeEvent(self, event):
        # Windows: × / zavření = skrytí do tray, ne exit (Ukončit v tray menu).
        if (
            sys.platform == "win32"
            and self._tray is not None
            and not self._force_quit
        ):
            self.hide()
            if self._settings_window is not None:
                self._settings_window.hide()
            event.ignore()
            return
        if self._monitor_busy():
            self._monitor_task.wait(4000)
        for window in list(self._streams.values()):
            window.close()
        if self._settings_window is not None:
            self._settings_window.close()
        try:
            self._rd_announce_timer.stop()
        except Exception:
            pass
        try:
            self._input_sync.stop()
        except Exception:
            pass
        try:
            stream_rtc.get_runtime().stop()
        except Exception:
            pass
        if self._tray is not None:
            self._tray.hide()
        super().closeEvent(event)

    def _ensure_rustdesk_host_online(self):
        """Když je toto PC připravené jako RD host, spusť RD na pozadí."""
        settings = self.settings
        if not str(settings.get("rustdesk_local_id") or "").strip():
            # I bez uloženého ID: pokud je RD nainstalovaný, drž server vzhůru.
            if not rustdesk_bridge.rustdesk_installed():
                return
        import threading

        def _worker():
            try:
                rustdesk_bridge.ensure_running()
            except Exception as error:
                print(f"RD host online: {error}")

        threading.Thread(target=_worker, name="vibe-rd-online", daemon=True).start()

    def announce_rustdesk(self):
        """Pošli lokální RD + celý roster (3 PC) ostatním Monitorům na LAN."""
        settings = self.settings
        devices, pcs = _normalize_device_slots(
            settings.get("devices"), settings.get("pcs")
        )
        settings["devices"] = devices
        settings["pcs"] = pcs
        settings["third_pc"] = True
        rd_id = str(settings.get("rustdesk_local_id") or "").strip()
        password = str(settings.get("rustdesk_host_password") or "").strip()
        this_pc = int(settings.get("this_pc") or 0)
        name = _canonical_pc_name(this_pc)
        host = rustdesk_bridge.local_ipv4()
        if 0 <= this_pc < len(devices) and isinstance(devices[this_pc], dict):
            if host:
                devices[this_pc]["host"] = host
            if rd_id:
                devices[this_pc]["rustdesk_id"] = rd_id
                devices[this_pc]["stream"] = "rustdesk"
            if password:
                devices[this_pc]["rustdesk_password"] = password
        # 1) vlastní slot (zpětná kompatibilita)
        if rd_id:
            try:
                self._input_sync.publish_rd(
                    name=name,
                    host=host,
                    rustdesk_id=rd_id,
                    rustdesk_password=password,
                    this_pc=this_pc,
                )
            except Exception as error:
                print(f"RD announce: {error}")
        # 2) plný roster — ostatní přepíšou sloty + Synology údaje
        roster_devices = []
        for index, device in enumerate(devices[:3]):
            if not isinstance(device, dict):
                continue
            roster_devices.append(
                {
                    "name": _canonical_pc_name(index),
                    "host": str(device.get("host") or "").strip()[:80],
                    "rustdesk_id": str(device.get("rustdesk_id") or "").strip()[:64],
                    "rustdesk_password": str(device.get("rustdesk_password") or "").strip()[
                        :128
                    ],
                    "stream": str(device.get("stream") or ""),
                }
            )
        try:
            self._input_sync.publish_roster(
                {
                    "this_pc": this_pc,
                    "devices": roster_devices,
                    "rustdesk_host_password": password[:128],
                    "rustdesk_id_server": str(
                        settings.get("rustdesk_id_server")
                        or rustdesk_bridge.DEFAULT_ID_SERVER
                    )[:120],
                    "rustdesk_relay_server": str(
                        settings.get("rustdesk_relay_server")
                        or rustdesk_bridge.DEFAULT_RELAY_SERVER
                    )[:120],
                    "rustdesk_key": str(settings.get("rustdesk_key") or "")[:200],
                }
            )
        except Exception as error:
            print(f"RD roster: {error}")

    def start_rustdesk_prepare(
        self,
        password: str,
        *,
        id_server: str = "",
        relay_server: str = "",
        key: str = "",
    ):
        import threading

        id_server = (
            str(id_server or "").strip()
            or str(self.settings.get("rustdesk_id_server") or "").strip()
            or rustdesk_bridge.DEFAULT_ID_SERVER
        )
        relay_server = (
            str(relay_server or "").strip()
            or str(self.settings.get("rustdesk_relay_server") or "").strip()
            or rustdesk_bridge.DEFAULT_RELAY_SERVER
        )
        key = str(key or "").strip() or str(self.settings.get("rustdesk_key") or "").strip()

        def _worker():
            def progress(msg: str):
                self._sync_bridge.prepare_status.emit(str(msg))

            result = rustdesk_bridge.prepare_host(
                password,
                progress=progress,
                id_server=id_server,
                relay_server=relay_server,
                key=key,
            )
            self._sync_bridge.prepare_done.emit(result)

        threading.Thread(target=_worker, name="vibe-rd-prepare", daemon=True).start()

    def start_update_check(self, *, force: bool = False):
        import threading

        def _worker():
            def progress(msg: str):
                self._sync_bridge.update_status.emit(str(msg))

            result = update_check.run_check(
                APP_VERSION,
                repo=str(self.settings.get("update_repo") or update_check.DEFAULT_REPO),
                token=str(self.settings.get("update_github_token") or ""),
                enabled=bool(self.settings.get("update_enabled", True)),
                force=force,
                on_status=progress,
            )
            self._sync_bridge.update_status.emit(str(result.get("message") or ""))
            if isinstance(result, dict) and result.get("state") == "updating":
                self._sync_bridge.update_restart.emit()

        threading.Thread(target=_worker, name="monitor-update-manual", daemon=True).start()

    def _on_update_status(self, text: str):
        if self._settings_window is not None:
            self._settings_window.set_update_status(text)

    def _quit_for_update(self):
        """Po spuštění updateru ukonči app, ať se uvolní DLL.

        Na Win nespěchat s os._exit — zabíjí job a dřív zabíjel i update skript.
        Nejdřív graceful quit; hard exit až jako pojistka po delší době.
        """
        self._sync_bridge.update_status.emit("Restartuji…")
        # Dej cmd/start + powershell čas se odpojit od našeho process jobu.
        # Win: VBS/schtasks musí stihnout naběhnout dřív, než zmizí job.
        delay_quit_ms = 4500 if sys.platform == "win32" else 700
        hard_exit_ms = 25000 if sys.platform == "win32" else 4500
        QTimer.singleShot(delay_quit_ms, self.quit_app)
        QTimer.singleShot(hard_exit_ms, lambda: os._exit(0))

    def _on_rd_prepare_status(self, text: str):
        if self._settings_window is not None:
            self._settings_window.set_prepare_status(text)

    def _on_rd_prepare_done(self, result: object):
        if not isinstance(result, dict):
            return
        if self._settings_window is not None:
            self._settings_window.set_prepare_done(result)
        if not result.get("ok"):
            return
        rd_id = str(result.get("id") or "").strip()
        host = str(result.get("host") or "").strip() or rustdesk_bridge.local_ipv4()
        password = str(self.settings.get("rustdesk_host_password") or "").strip()
        if self._settings_window is not None and hasattr(
            self._settings_window, "_rd_host_password"
        ):
            typed = self._settings_window._rd_host_password.text().strip()
            if typed:
                password = typed
                self.settings["rustdesk_host_password"] = password
        self.settings["rustdesk_local_id"] = rd_id
        this_pc = int(self.settings.get("this_pc") or 0)
        devices, pcs = _normalize_device_slots(
            self.settings.get("devices"), self.settings.get("pcs")
        )
        self.settings["devices"] = devices
        self.settings["pcs"] = pcs
        if isinstance(devices[this_pc], dict):
            if host:
                devices[this_pc]["host"] = host
            devices[this_pc]["rustdesk_id"] = rd_id
            devices[this_pc]["rustdesk_password"] = password
            devices[this_pc]["stream"] = "rustdesk"
            devices[this_pc]["name"] = _canonical_pc_name(this_pc)
        save_settings(self.settings)
        self.announce_rustdesk()
        self.rebuild_devices()
        if self._settings_window is not None:
            self._settings_window.refresh_device_rd_fields()

    def _on_rd_peer(self, payload: object):
        if not isinstance(payload, dict):
            return
        if str(payload.get("type") or "") == "vibe_roster":
            self._apply_rd_roster(payload)
            return
        rd_id = str(payload.get("rustdesk_id") or "").strip()
        if not rd_id:
            return
        local_id = str(self.settings.get("rustdesk_local_id") or "").strip()
        if local_id and rd_id == local_id:
            return
        host = str(payload.get("host") or "").strip()
        local_ip = rustdesk_bridge.local_ipv4()
        if host and local_ip and host == local_ip:
            return
        name = str(payload.get("name") or "").strip()
        password = str(payload.get("rustdesk_password") or "").strip()
        if not password:
            password = str(self.settings.get("rustdesk_host_password") or "").strip()
        peer_slot = payload.get("this_pc")
        devices, pcs = _normalize_device_slots(
            self.settings.get("devices"), self.settings.get("pcs")
        )
        self.settings["devices"] = devices
        self.settings["pcs"] = pcs
        index = self._match_rd_device_index(
            devices, pcs, name=name, host=host, peer_slot=peer_slot
        )
        if index is None:
            return
        this_pc = int(self.settings.get("this_pc") or 0)
        if index == this_pc:
            return
        entry = devices[index] if isinstance(devices[index], dict) else {}
        changed = False
        if rd_id and entry.get("rustdesk_id") != rd_id:
            entry["rustdesk_id"] = rd_id
            changed = True
        if password and entry.get("rustdesk_password") != password:
            entry["rustdesk_password"] = password
            changed = True
        if host and entry.get("host") != host:
            entry["host"] = host
            changed = True
        canon = _canonical_pc_name(index)
        if entry.get("name") != canon:
            entry["name"] = canon
            changed = True
        if rd_id and entry.get("stream") != "rustdesk":
            entry["stream"] = "rustdesk"
            changed = True
        entry["online"] = True
        devices[index] = entry
        if not changed:
            return
        save_settings(self.settings)
        # Credentials se na hlavním panelu neukazují — rebuild PIP řádků
        # (clear_layout) na Win problikával celé okno ~každých 15–30 s.
        self.rename_device(index, canon)
        if self._settings_window is not None and self._settings_window.isVisible():
            self._settings_window.refresh_device_rd_fields()
            self._settings_window.set_prepare_status(
                f"LAN sync · {canon or host or rd_id}"
            )

    def _apply_rd_roster(self, payload: dict) -> None:
        """Přepiš sloty 0..2 z plného rosteru (kromě vlastního this_pc identity)."""
        remote_devices = payload.get("devices")
        if not isinstance(remote_devices, list) or not remote_devices:
            return
        this_pc = int(self.settings.get("this_pc") or 0)
        devices, pcs = _normalize_device_slots(
            self.settings.get("devices"), self.settings.get("pcs")
        )
        changed = False
        shared_pw = str(payload.get("rustdesk_host_password") or "").strip()
        if shared_pw and self.settings.get("rustdesk_host_password") != shared_pw:
            self.settings["rustdesk_host_password"] = shared_pw[:128]
            changed = True
        for key in ("rustdesk_id_server", "rustdesk_relay_server", "rustdesk_key"):
            value = str(payload.get(key) or "").strip()
            if not value:
                continue
            limit = 200 if key == "rustdesk_key" else 120
            if str(self.settings.get(key) or "") != value:
                self.settings[key] = value[:limit]
                changed = True
        local_id = str(self.settings.get("rustdesk_local_id") or "").strip()
        local_ip = rustdesk_bridge.local_ipv4()
        for index in range(3):
            if index >= len(remote_devices) or not isinstance(remote_devices[index], dict):
                continue
            remote = remote_devices[index]
            entry = devices[index]
            canon = _canonical_pc_name(index)
            if entry.get("name") != canon:
                entry["name"] = canon
                pcs[index]["name"] = canon
                changed = True
            # Vlastní slot: neber cizí RD ID / host, jen doplň heslo a jméno.
            if index == this_pc:
                if shared_pw and entry.get("rustdesk_password") != shared_pw:
                    entry["rustdesk_password"] = shared_pw
                    changed = True
                if local_id and entry.get("rustdesk_id") != local_id:
                    entry["rustdesk_id"] = local_id
                    entry["stream"] = "rustdesk"
                    changed = True
                if local_ip and entry.get("host") != local_ip:
                    entry["host"] = local_ip
                    changed = True
                continue
            rd_id = str(remote.get("rustdesk_id") or "").strip()
            host = str(remote.get("host") or "").strip()
            rd_pw = str(remote.get("rustdesk_password") or "").strip() or shared_pw
            # Nepropsat omylem vlastní ID do cizího slotu.
            if local_id and rd_id and rd_id == local_id:
                continue
            if local_ip and host and host == local_ip:
                continue
            if rd_id and entry.get("rustdesk_id") != rd_id:
                entry["rustdesk_id"] = rd_id
                entry["stream"] = "rustdesk"
                changed = True
            if host and entry.get("host") != host:
                entry["host"] = host
                changed = True
            if rd_pw and entry.get("rustdesk_password") != rd_pw:
                entry["rustdesk_password"] = rd_pw
                changed = True
            if rd_id and entry.get("stream") != "rustdesk":
                entry["stream"] = "rustdesk"
                changed = True
            entry["online"] = True
        if not changed:
            return
        self.settings["devices"] = devices
        self.settings["pcs"] = pcs
        self.settings["third_pc"] = True
        save_settings(self.settings)
        for index in range(3):
            self.rename_device(index, _canonical_pc_name(index))
        if self._settings_window is not None and self._settings_window.isVisible():
            self._settings_window.refresh_device_rd_fields()
            if hasattr(self._settings_window, "_rd_id_server"):
                self._settings_window._rd_id_server.setText(
                    str(self.settings.get("rustdesk_id_server") or "")
                )
            if hasattr(self._settings_window, "_rd_relay_server"):
                self._settings_window._rd_relay_server.setText(
                    str(self.settings.get("rustdesk_relay_server") or "")
                )
            if hasattr(self._settings_window, "_rd_key"):
                self._settings_window._rd_key.setText(
                    str(self.settings.get("rustdesk_key") or "")
                )
            if hasattr(self._settings_window, "_rd_host_password") and shared_pw:
                self._settings_window._rd_host_password.setText(shared_pw)
            self._settings_window.set_prepare_status("LAN sync · roster")

    def _match_rd_device_index(
        self,
        devices: list,
        pcs: list,
        *,
        name: str,
        host: str,
        peer_slot,
    ) -> int | None:
        # 1) explicitní slot z announce
        try:
            if peer_slot is not None:
                slot = int(peer_slot)
                if 0 <= slot < len(devices):
                    return slot
        except (TypeError, ValueError):
            pass
        host_l = host.strip().lower()
        name_l = name.strip().lower()
        # 2) shoda IP
        if host_l:
            for index, device in enumerate(devices):
                if not isinstance(device, dict):
                    continue
                if str(device.get("host") or "").strip().lower() == host_l:
                    return index
        # 3) shoda jména (pcs / devices)
        if name_l:
            for index, device in enumerate(devices):
                if not isinstance(device, dict):
                    continue
                if str(device.get("name") or "").strip().lower() == name_l:
                    return index
            for index, pc in enumerate(pcs):
                if not isinstance(pc, dict):
                    continue
                if str(pc.get("name") or "").strip().lower() == name_l:
                    return index
        # 4) první cizí slot bez RD ID
        this_pc = int(self.settings.get("this_pc") or 0)
        for index, device in enumerate(devices):
            if index == this_pc or not isinstance(device, dict):
                continue
            if not str(device.get("rustdesk_id") or "").strip():
                return index
        return None

    def _section_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(
            "color: rgba(255, 255, 255, 120); font-size: 10px; font-weight: 700; background: transparent;"
        )
        return label

    def _note_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFixedHeight(18)
        label.setStyleSheet("color: rgba(255, 255, 255, 160); font-size: 11px; background: transparent;")
        return label

    def _show_input_status(self, text: str):
        clear_layout(self._input_layout)
        self._input_rows.clear()
        self._input_layout.addWidget(self._section_label("MONITOR"))
        self._input_layout.addWidget(self._note_label(text))
        if self.isVisible():
            self._fit_to_content(recenter=False)

    def _monitor_busy(self) -> bool:
        task = self._monitor_task
        if task is None:
            return False
        try:
            return task.isRunning()
        except RuntimeError:
            self._monitor_task = None
            return False

    def _load_monitors(self):
        if self._monitor_busy():
            return
        self._start_monitor_task(monitors.load, self._monitors_loaded)

    def _start_monitor_task(self, action, slot):
        previous = self._monitor_task
        task = _MonitorTask(action)
        task.done.connect(slot)
        self._monitor_task = task
        task.start()
        if previous is None:
            return
        try:
            if not previous.isRunning():
                previous.deleteLater()
        except RuntimeError:
            pass

    def _monitors_loaded(self, result):
        if not self.isVisible():
            return
        if not isinstance(result, tuple) or result[0] != "ok":
            self._show_input_status("Nelze načíst")
            return
        loaded = result[1]
        current = self._keep_known_inputs(loaded)
        self._last_monitors = current
        self._rebuild_inputs(current)
        if self._pending_switch is not None and self.isVisible() and self._input_retries < 8:
            self._input_retries += 1
            QTimer.singleShot(1200, self._load_monitors)

    def _saved_input_rows(self, name: str) -> tuple[monitors.InputSource, ...]:
        rows = (self.settings.get("known_inputs") or {}).get(_monitor_token(name)) or []
        return tuple(monitors.InputSource(int(item["code"]), str(item["name"]), False) for item in rows)

    def _store_known_inputs(self, name: str, inputs: tuple[monitors.InputSource, ...]):
        token = _monitor_token(name)
        payload = [{"code": source.code, "name": source.name} for source in inputs]
        table = self.settings.setdefault("known_inputs", {})
        if table.get(token) == payload:
            return
        table[token] = payload
        save_settings(self.settings)

    def _keep_known_inputs(self, current: list[monitors.MonitorInfo]) -> list[monitors.MonitorInfo]:
        """Krátké čtení během přepnutí nesmí smazat vstupy, které už monitor jednou hlásil."""
        previous = {item.key: item for item in self._last_monitors}
        merged: list[monitors.MonitorInfo] = []
        for item in current:
            old = previous.get(item.key)
            known = old.inputs if old and old.inputs else self._saved_input_rows(item.name)
            fresh_codes = {source.code for source in item.inputs}
            known_codes = {source.code for source in known}
            use_fresh = bool(item.listed and item.inputs and (not known_codes or known_codes <= fresh_codes))
            if not use_fresh and item.listed and item.inputs and known_codes & fresh_codes and len(item.inputs) > len(known):
                use_fresh = True
            base = item.inputs if use_fresh else known or item.inputs
            if use_fresh and item.inputs:
                self._store_known_inputs(item.name, item.inputs)
            active = self._resolve_active(item, base)
            inputs = tuple(
                monitors.InputSource(source.code, source.name, source.code == active) for source in base
            )
            note = "" if inputs else item.note
            merged.append(
                monitors.MonitorInfo(
                    item.key,
                    item.name or (old.name if old else item.name),
                    item.builtin,
                    inputs,
                    note,
                    bool(use_fresh),
                )
            )
        return merged

    def _resolve_active(self, item: monitors.MonitorInfo, base: tuple[monitors.InputSource, ...]) -> int | None:
        codes = {source.code for source in base} | {source.code for source in item.inputs}
        pending = self._pending_switch
        if pending and pending[0] == item.key and pending[1] in codes:
            confirmed = item.listed and any(source.active and source.code == pending[1] for source in item.inputs)
            if confirmed or self._input_retries >= 8:
                self._pending_switch = None
                self._input_retries = 0
                if confirmed:
                    return pending[1]
            else:
                return pending[1]
        # LAN sync má přednost před DDC z neaktivního kabelu (ten často lže).
        token = _monitor_token(item.name)
        shared = self._shared_active.get(token)
        if shared is None:
            shared = self._input_sync.remembered(token)
        if shared is not None and shared in codes:
            return shared
        reported = next((source.code for source in item.inputs if source.active), None)
        if reported is not None:
            return reported
        return next((source.code for source in base if source.active), None)

    def _on_shared_active(self, token: str, code: int):
        token = str(token or "").strip().lower()
        if not token:
            return
        code = int(code)
        self._shared_active[token] = code
        if not self._last_monitors:
            return
        # Jen přepni highlight — full rebuild layoutu na Win problikává celé okno.
        touched = False
        rebuilt: list[monitors.MonitorInfo] = []
        for item in self._last_monitors:
            if _monitor_token(item.name) != token or not item.inputs:
                rebuilt.append(item)
                continue
            inputs = tuple(
                monitors.InputSource(source.code, source.name, source.code == code)
                for source in item.inputs
            )
            rebuilt.append(
                monitors.MonitorInfo(
                    item.key, item.name, item.builtin, inputs, item.note, item.listed
                )
            )
            touched = True
            for row in self._input_rows:
                if row.key == item.key:
                    row.set_active(row.code == code)
        self._last_monitors = rebuilt
        if touched:
            self._paint_roles()

    def _rebuild_inputs(self, found: list[monitors.MonitorInfo]):
        self.setUpdatesEnabled(False)
        try:
            clear_layout(self._input_layout)
            self._input_rows.clear()
            self._input_layout.addWidget(self._section_label("MONITOR"))
            if not found:
                self._input_layout.addWidget(self._note_label("Žádný monitor"))
            for monitor in found:
                art = MonitorArt()
                self._input_layout.addWidget(art, 0, Qt.AlignmentFlag.AlignHCenter)
                name = QLabel(monitor.name)
                name.setToolTip(monitor.name)
                name.setMinimumWidth(0)
                name.setFixedHeight(18)
                name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                name.setAlignment(Qt.AlignmentFlag.AlignCenter)
                name.setStyleSheet(
                    "color: white; font-size: 12px; font-weight: 600; background: transparent;"
                )
                self._input_layout.addWidget(name)
                if monitor.inputs:
                    for source in monitor.inputs:
                        row = InputRow(
                            monitor.key,
                            source.code,
                            source.name,
                            source.active,
                            self.settings["accent"],
                        )
                        row.monitor_name = monitor.name
                        row.source_name = source.name
                        title, subtitle, tip = self._input_caption(
                            monitor.name, source.name, source.active, source.code
                        )
                        row.set_caption(title, subtitle, tip)
                        row.chosen.connect(self._switch_input)
                        self._input_rows.append(row)
                        self._input_layout.addWidget(row)
                else:
                    self._input_layout.addWidget(
                        self._note_label(monitor.note or "Bez vstupů")
                    )
            if self._settings_window is not None and self._settings_window.isVisible():
                self._settings_window.reload_inputs()
            self._paint_roles()
            if self.isVisible():
                self._fit_to_content(recenter=False)
        finally:
            self.setUpdatesEnabled(True)

    def named_input_rows(self) -> list[tuple[str, int, str, str]]:
        rows: list[tuple[str, int, str, str]] = []
        listed = [monitor for monitor in self._last_monitors if monitor.inputs]
        if listed:
            for monitor in listed:
                for source in monitor.inputs:
                    rows.append(
                        (monitor.name, source.code, source.name, self.input_label(monitor.name, source.code))
                    )
            return rows
        for token, saved in (self.settings.get("known_inputs") or {}).items():
            for item in saved:
                code = int(item["code"])
                rows.append((str(token), code, str(item["name"]), self.input_label(str(token), code)))
        return rows

    def input_choices(self) -> list[tuple[int, str]]:
        choices: list[tuple[int, str]] = []
        seen: set[int] = set()
        for _monitor, code, port, _label in self.named_input_rows():
            if code in seen:
                continue
            seen.add(code)
            choices.append((code, port))
        if choices:
            return choices
        for code in (0x0F, 0x10, 0x11, 0x12, 0x14):
            choices.append((code, monitors.input_name(code)))
        return choices

    def input_label(self, monitor: str, code: int) -> str:
        numeric = int(code)
        third = bool(self.settings.get("third_pc", True))
        for index, pc in enumerate(self.settings.get("pcs") or []):
            if index >= 2 and not third:
                continue
            if pc.get("input") == numeric and pc.get("name"):
                return str(pc["name"])
        key = f"{_monitor_token(monitor)}:{numeric}"
        return str((self.settings.get("input_names") or {}).get(key) or "")

    def set_input_label(self, monitor: str, code: int, label: str):
        key = f"{_monitor_token(monitor)}:{int(code)}"
        table = self.settings.setdefault("input_names", {})
        text = label.strip()
        if text:
            table[key] = text[:40]
        else:
            table.pop(key, None)
        save_settings(self.settings)
        self._refresh_input_captions()

    def _input_caption(self, monitor: str, source_name: str, active: bool, code: int) -> tuple[str, str, str]:
        custom = self.input_label(monitor, code)
        title = custom or source_name
        subtitle = source_name if custom else ""
        prefix = "Aktivní vstup" if active else "Přepnout"
        tip = f"{prefix} · {title}" if not subtitle else f"{prefix} · {title} · {subtitle}"
        return title, subtitle, tip

    def _refresh_input_captions(self):
        for row in self._input_rows:
            title, subtitle, tip = self._input_caption(
                getattr(row, "monitor_name", ""),
                getattr(row, "source_name", ""),
                row._active,
                row.code,
            )
            row.set_caption(title, subtitle, tip)
        if self.isVisible():
            self._fit_to_content(recenter=False)

    def _switch_input(self, key: str, code: int):
        if self._monitor_busy():
            return
        self._pending_switch = (key, code)
        self._input_retries = 0
        monitor_name = next(
            (row.monitor_name for row in self._input_rows if row.key == key),
            "",
        )
        token = _monitor_token(monitor_name)
        if token:
            self._shared_active[token] = int(code)
            try:
                self._input_sync.publish(token, int(code))
            except Exception:
                pass
        for row in self._input_rows:
            if row.key == key:
                row.set_active(row.code == code)
        self._paint_roles()
        self._start_monitor_task(lambda: monitors.set_input(key, code), self._switch_done)

    def _switch_done(self, result):
        if not self.isVisible():
            return
        ok = isinstance(result, tuple) and result[0] == "ok" and result[1] is True
        if not ok:
            self._pending_switch = None
            self._show_input_status("Přepnutí se nepovedlo.")
        else:
            # Po úspěchu znovu pošli stav — ostatní Mac/PC sjednotí highlight.
            pending = self._pending_switch
            if pending:
                name = next(
                    (m.name for m in self._last_monitors if m.key == pending[0]),
                    "",
                )
                token = _monitor_token(name)
                if token:
                    try:
                        self._input_sync.publish(token, pending[1])
                    except Exception:
                        pass
        QTimer.singleShot(1100, self._load_monitors)

    def paintEvent(self, event):
        paint_glass(self, QColor(self.settings["accent"]), self.settings["transparency"])


def _unhide_qt_plugins():
    """macOS označí pluginy ve venv jako skryté a Qt je pak nenačte."""
    if sys.platform != "darwin":
        return
    import os
    import stat

    import PyQt6

    root = os.path.join(os.path.dirname(PyQt6.__file__), "Qt6", "plugins")
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            flags = os.stat(path, follow_symlinks=False).st_flags
            if flags & stat.UF_HIDDEN:
                os.chflags(path, flags & ~stat.UF_HIDDEN)


def _prepare_windows_plugins():
    """Cestu k pluginu nastavuje _bootstrap_windows_qt ještě před importem Qt."""
    return


def _window_flags(*, always_on_top: bool = True, tray_tool: bool = False):
    # Pozn.: Qt.Tool na Win způsobuje problikávání (z-order / aktivace).
    # Skrytí z taskbaru dělá _hide_from_taskbar přes WS_EX_TOOLWINDOW.
    del tray_tool  # zachováno v API kvůli volajícím
    flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window
    if always_on_top:
        flags |= Qt.WindowType.WindowStaysOnTopHint
    if sys.platform != "win32":
        flags |= Qt.WindowType.NoDropShadowWindowHint
    return flags


def _stream_window_flags(always_on_top: bool = True):
    flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window
    if always_on_top:
        flags |= Qt.WindowType.WindowStaysOnTopHint
    if sys.platform != "win32":
        flags |= Qt.WindowType.NoDropShadowWindowHint
    return flags


def _apply_win_exstyle(hwnd: int, style: int) -> None:
    """Nastav EXSTYLE bez aktivace okna (jinak DWM na Win problikne)."""
    import ctypes

    user32 = ctypes.WinDLL("user32")
    user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_ssize_t,
    ]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = ctypes.c_int
    user32.SetWindowLongPtrW(hwnd, -20, style)
    # SWP_NOACTIVATE | NOMOVE | NOSIZE | NOZORDER | FRAMECHANGED
    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0010 | 0x0002 | 0x0001 | 0x0004 | 0x0020)


def _hide_from_taskbar(widget, *, no_activate: bool = False) -> None:
    """Windows: schovej z taskbaru bez Qt.Tool (ten bliká)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        import ctypes

        user32 = ctypes.WinDLL("user32")
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_NOACTIVATE = 0x08000000
        style = int(user32.GetWindowLongPtrW(hwnd, -20))
        style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if no_activate:
            style |= WS_EX_NOACTIVATE
        _apply_win_exstyle(hwnd, style)
    except Exception:
        return


def _enable_windows_glass(widget, *, no_activate: bool = False):
    """Na Windows jinak zůstane průhledné okno neviditelné.

    Nikdy nevolat ShowWindow(SW_RESTORE) / SetForegroundWindow — to způsobovalo
    pravidelné probliknutí okna.
    """
    try:
        import ctypes

        class Margins(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        hwnd = int(widget.winId())
        dwmapi = ctypes.WinDLL("dwmapi")
        user32 = ctypes.WinDLL("user32")
        margins = Margins(-1, -1, -1, -1)
        dwmapi.DwmExtendFrameIntoClientArea.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(Margins),
        ]
        dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))

        dwmapi.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        # Bez systémové akrylové desky. Ta je obdélník a v zaoblení svítí černě.
        backdrop = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop))
        corners = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corners), ctypes.sizeof(corners))

        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        style = int(user32.GetWindowLongPtrW(hwnd, -20))
        # WS_EX_LAYERED pro průhlednost — bez ShowWindow/SetForegroundWindow.
        style |= 0x00080000
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_NOACTIVATE = 0x08000000
        style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if no_activate:
            style |= WS_EX_NOACTIVATE
        _apply_win_exstyle(hwnd, style)
    except Exception:
        return


def _windows_single_instance() -> object | None:
    """Jeden Monitor.exe — další starty ihned skončí (mutex)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        # Pojmenovaný mutex v session (ne Global\\ — bez admin).
        handle = kernel32.CreateMutexW(None, False, "Local\\cz.samek.monitor.single")
        ERROR_ALREADY_EXISTS = 183
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass
            return False
        return handle
    except Exception:
        return None


def main():
    _prepare_windows_plugins()
    _unhide_qt_plugins()
    # Single-instance před QApplication — jinak se nabalí tray/procesy.
    mutex = _windows_single_instance()
    if mutex is False:
        print(f"{APP_NAME} už běží.")
        raise SystemExit(0)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setWindowIcon(_app_icon())
    if sys.platform == "win32":
        # Zavření okna ≠ exit — app žije v tray (Ukončit = quit_app).
        app.setQuitOnLastWindowClosed(False)
        # Drž mutex živý po dobu procesu.
        app._monitor_mutex = mutex  # type: ignore[attr-defined]
    if sys.platform == "darwin":
        app.setFont(QFont(".AppleSystemUIFont", 13))
    elif sys.platform == "win32":
        app.setFont(QFont("Segoe UI", 10))
    window = VibeWindow()
    window.show()
    if sys.platform == "win32":
        # Bez raise_/activate — jinak always-on-top overlay ukradne fokus.
        QTimer.singleShot(
            0, lambda: _enable_windows_glass(window, no_activate=True)
        )
    else:
        window.raise_()
        window.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
