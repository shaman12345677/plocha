# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec pro Vibe (Windows). Spouštěj přes build_win.bat."""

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
for asset in ("monitor.png", "settings.json"):
    path = spec_dir / asset
    if path.is_file():
        datas.append((str(path), "."))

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
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Vibe",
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
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Vibe",
)
