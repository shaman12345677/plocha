#!/bin/bash
cd "$(dirname "$0")" || exit 1

PY=""
for candidate in python3.14 /opt/homebrew/bin/python3.14 /usr/local/bin/python3.14; do
    if command -v "$candidate" >/dev/null 2>&1; then
        PY="$candidate"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "Chybí Python 3.14."
    echo "Na Macu s Homebrew: brew install python@3.14"
    echo "Jinak instalátor z https://www.python.org/downloads/macos/"
    exit 1
fi

"$PY" -c 'import struct, sys; raise SystemExit(0 if sys.version_info[:2]==(3, 14) and struct.calcsize("P")==8 else 1)' || {
    echo "Python 3.14 musí být 64bitový."
    exit 1
}

# Přípona .nosync řekne iCloudu, ať složku nesynchronizuje.
# Sdílené .venv mezi Macy dorazí bez QtCore.framework a okno spadne.
VENV=".venv.nosync"

qt_ok() {
    "$VENV/bin/python" -c 'from PyQt6.QtCore import Qt; import aiortc, aiohttp, mss' >/dev/null 2>&1
}

NEED_NEW=0
if [ ! -x "$VENV/bin/python" ]; then
    NEED_NEW=1
elif ! "$VENV/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info[:2]==(3, 14) else 1)'; then
    NEED_NEW=1
elif ! qt_ok; then
    echo "PyQt6 v prostředí je neúplné, vytvářím ho znovu..."
    NEED_NEW=1
fi

if [ "$NEED_NEW" -eq 1 ]; then
    echo "Vytvářím prostředí pro Python 3.14..."
    rm -rf "$VENV"
    "$PY" -m venv "$VENV" || exit 1
    "$VENV/bin/python" -m pip install -r requirements.txt || exit 1
    if ! qt_ok; then
        echo "QtCore.framework po instalaci stále chybí."
        echo "Spusť znovu: ./spustit.command"
        exit 1
    fi
fi

exec "$VENV/bin/python" main.py
