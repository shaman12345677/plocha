"""PyInstaller runtime hook — Qt cesty + viditelné chyby při startu."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _setup_qt() -> None:
    if sys.platform != "win32":
        return
    base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    for root in (
        base / "PyQt6" / "Qt6",
        Path(sys.executable).resolve().parent / "_internal" / "PyQt6" / "Qt6",
        Path(sys.executable).resolve().parent / "PyQt6" / "Qt6",
    ):
        platforms = root / "plugins" / "platforms"
        if (platforms / "qwindows.dll").is_file():
            os.environ["QT_PLUGIN_PATH"] = str(root / "plugins")
            os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(platforms)
            os.environ["PATH"] = str(root / "bin") + os.pathsep + os.environ.get("PATH", "")
            return


_setup_qt()

# Zachyť fatální chyby do vibe-crash.log vedle exe (i když okno naskočí).
_log = Path(sys.executable).resolve().parent / "vibe-crash.log"


def _excepthook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        _log.write_text(text, encoding="utf-8")
    except Exception:
        pass
    sys.__excepthook__(exc_type, exc, tb)


sys.excepthook = _excepthook
