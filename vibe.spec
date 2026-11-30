# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec pro Monitor (Windows). Spouštěj přes build_win.bat."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

try:
    spec_dir = Path(SPECPATH)
except NameError:
    spec_dir = Path(__file__).resolve().parent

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

for pkg in ("PyQt6", "aiortc", "av", "aiohttp", "cv2", "dxcam"):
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
import sys as _sys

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
    icon=str(_icon) if _icon.is_file() else None,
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
