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
    "vibe.png",
    "vibe.ico",
    "aktualizace.ps1",
):
    path = spec_dir / asset
    if path.is_file():
        datas.append((str(path), "."))
assets_dir = spec_dir / "assets"
if assets_dir.is_dir():
    for asset in ("monitor-app.png", "monitor-app.ico", "vibe.png", "vibe.ico"):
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
_icon = spec_dir / "monitor-app.ico"
if not _icon.is_file():
    _icon = spec_dir / "vibe.ico"
if not _icon.is_file():
    _icon = spec_dir / "assets" / "monitor-app.ico"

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
