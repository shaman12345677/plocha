# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec pro Monitor (Windows onedir / macOS .app)."""

from __future__ import annotations

import re
import sys as _sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

try:
    spec_dir = Path(SPECPATH)
except NameError:
    spec_dir = Path(__file__).resolve().parent


def _app_version() -> str:
    try:
        text = (spec_dir / "main.py").read_text(encoding="utf-8")
    except OSError:
        return "0.0.0"
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "0.0.0"


APP_VERSION = _app_version()
BUNDLE_ID = "cz.samek.monitor"

datas = []
binaries = []
hiddenimports = [
    "aiortc",
    "aiohttp",
    "av",
    "cv2",
    "dxcam",
    "mss",
    "numpy",
    "PyQt6",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "stream_control",
    "stream_rtc",
    "stream_log",
    "desktop_capture",
    "monitors",
    "input_sync",
    "rustdesk_bridge",
    "update_check",
]

# PyQt6 collect_all na macOS rozbíjí Qt*.framework symlinky (FileExistsError).
# Win: collect_all včetně PyQt6/cv2/dxcam. Mac: PyQt6 necháme na hookách z importů.
if _sys.platform == "win32":
    _collect_pkgs = ["PyQt6", "aiortc", "av", "aiohttp", "cv2", "dxcam"]
elif _sys.platform == "darwin":
    _collect_pkgs = ["aiortc", "av", "aiohttp"]
else:
    _collect_pkgs = ["PyQt6", "aiortc", "av", "aiohttp"]

for pkg in _collect_pkgs:
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

try:
    binaries += collect_dynamic_libs("av")
except Exception:
    pass

# UI assety (monitor.png atd.) — jinak MonitorArt nemá obrázek.
for asset in (
    "monitor.png",
    "settings.json",
    "monitor-app.png",
    "monitor-app.ico",
    "monitor-app.icns",
    "vibe.png",
    "vibe.ico",
    "vibe.icns",
    "aktualizace.ps1",
):
    path = spec_dir / asset
    if path.is_file():
        datas.append((str(path), "."))
assets_dir = spec_dir / "assets"
if assets_dir.is_dir():
    for asset in (
        "monitor-app.png",
        "monitor-app.ico",
        "monitor-app.icns",
        "vibe.png",
        "vibe.ico",
        "vibe.icns",
        "obrazek_bez_pozadi.png",
    ):
        path = assets_dir / asset
        if path.is_file():
            datas.append((str(path), "assets"))

a = Analysis(
    ["main.py"],
    pathex=[str(spec_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(spec_dir / "pyi_rth_vibe.py")],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# Bez konzole — chyby jdou do vibe-crash.log (pyi_rth_vibe.py).
# Win: .ico · Mac: .icns (fallback .ico/.png).
_icon = None
_icon_candidates = []
if _sys.platform == "darwin":
    _icon_candidates = [
        spec_dir / "monitor-app.icns",
        spec_dir / "assets" / "monitor-app.icns",
        spec_dir / "vibe.icns",
        spec_dir / "monitor-app.ico",
        spec_dir / "assets" / "monitor-app.ico",
    ]
else:
    _icon_candidates = [
        spec_dir / "monitor-app.ico",
        spec_dir / "assets" / "monitor-app.ico",
        spec_dir / "vibe.ico",
        spec_dir / "assets" / "vibe.ico",
    ]
for _cand in _icon_candidates:
    if _cand.is_file():
        _icon = _cand
        break

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Monitor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(_icon) if _icon is not None and _icon.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Monitor",
)

# macOS: zabal onedir do .app (podpis + notarizace v build_mac.sh).
if _sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Monitor.app",
        icon=str(_icon) if _icon is not None and _icon.is_file() else None,
        bundle_identifier=BUNDLE_ID,
        info_plist={
            "CFBundleName": "Monitor",
            "CFBundleDisplayName": "Monitor",
            "CFBundleShortVersionString": APP_VERSION,
            "CFBundleVersion": APP_VERSION,
            "CFBundleIdentifier": BUNDLE_ID,
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            "LSMinimumSystemVersion": "12.0",
            "NSAppleEventsUsageDescription": "Monitor ovládá RustDesk a systémové dialogy.",
            "NSScreenCaptureUsageDescription": "Monitor potřebuje přístup k obrazovce pro stream / host.",
            "NSAccessibilityUsageDescription": "Monitor potřebuje Zpřístupnění pro vzdálený vstup.",
        },
    )
