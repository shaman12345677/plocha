#!/bin/bash
# Monitor self-update (macOS) — stejný princip jako aktualizace.ps1 na Windows.
set -u

ZDROJ=""
CIL=""
RESTART=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -Zdroj|--zdroj) ZDROJ="$2"; shift 2 ;;
    -Cil|--cil) CIL="$2"; shift 2 ;;
    -Restart|--restart) RESTART="$2"; shift 2 ;;
    *) shift ;;
  esac
done

LOG_DIR="${HOME}/Library/Logs/Monitor"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/update.log"

log() {
  echo "$(date '+%Y-%m-%d %H:%M:%S')  $*" >>"$LOG"
}

log "=== Update start ==="
log "Zdroj=$ZDROJ"
log "Cil=$CIL"
log "Restart=$RESTART"

if [[ -z "$ZDROJ" || -z "$CIL" ]]; then
  log "Chybi Zdroj/Cil"
  exit 1
fi
if [[ ! -d "$ZDROJ" || ! -d "$CIL" ]]; then
  log "Zdroj nebo Cil neexistuje"
  exit 1
fi

# Dej app chvili na ukonceni.
sleep 2

# Zabij bezici Monitor / stare Vibe (ne cele Python ekosystem).
pkill -f "/Monitor.app/Contents/MacOS/Monitor" 2>/dev/null || true
pkill -f "/Monitor/Monitor$" 2>/dev/null || true
# Dev / spustit.command: main.py z teto slozky
pkill -f "$CIL/main.py" 2>/dev/null || true
sleep 1

EXCLUDE=(
  "settings.json"
  "vibe-crash.log"
  "update.log"
  ".venv"
  ".venv.nosync"
  "venv"
  "__pycache__"
  ".git"
  "dist"
  "dist-win"
  "build"
)

should_skip() {
  local name="$1"
  local item
  for item in "${EXCLUDE[@]}"; do
    if [[ "$name" == "$item" ]]; then
      return 0
    fi
  done
  return 1
}

log "Copying..."
# Prefer rsync, fallback cp
if command -v rsync >/dev/null 2>&1; then
  RSYNC_EX=()
  for item in "${EXCLUDE[@]}"; do
    RSYNC_EX+=(--exclude "$item")
  done
  # Bez --delete: nesmazat .venv / lokalni data mimo zip.
  if rsync -a --exclude "settings.json" "${RSYNC_EX[@]}" "$ZDROJ"/ "$CIL"/ >>"$LOG" 2>&1; then
    log "rsync OK"
  else
    log "rsync failed, trying cp"
    # Bez --delete pri fallbacku
    shopt -s dotglob nullglob
    for path in "$ZDROJ"/*; do
      name="$(basename "$path")"
      if should_skip "$name"; then
        log "Skip $name"
        continue
      fi
      rm -rf "$CIL/$name"
      cp -R "$path" "$CIL/$name"
      log "OK $name"
    done
  fi
else
  shopt -s dotglob nullglob
  for path in "$ZDROJ"/*; do
    name="$(basename "$path")"
    if should_skip "$name"; then
      log "Skip $name"
      continue
    fi
    rm -rf "$CIL/$name"
    cp -R "$path" "$CIL/$name"
    log "OK $name"
  done
fi

chmod +x "$CIL/aktualizace.sh" 2>/dev/null || true
chmod +x "$CIL/spustit.command" 2>/dev/null || true
# Binary v onedir / .app
if [[ -d "$CIL/Monitor.app" ]]; then
  chmod -R u+x "$CIL/Monitor.app/Contents/MacOS" 2>/dev/null || true
fi
if [[ -x "$CIL/Monitor" ]]; then
  chmod +x "$CIL/Monitor"
fi

sleep 1

start_app() {
  if [[ -n "$RESTART" && -e "$RESTART" ]]; then
    log "Starting $RESTART"
    if [[ "$RESTART" == *.command || "$RESTART" == *.sh ]]; then
      nohup bash "$RESTART" >/dev/null 2>&1 &
    elif [[ "$RESTART" == *.app || -d "$RESTART" && "$RESTART" == *.app ]]; then
      open "$RESTART"
    else
      nohup "$RESTART" >/dev/null 2>&1 &
    fi
    return
  fi
  if [[ -d "$CIL/Monitor.app" ]]; then
    log "open Monitor.app"
    open "$CIL/Monitor.app"
    return
  fi
  if [[ -x "$CIL/Monitor" ]]; then
    log "start Monitor binary"
    (cd "$CIL" && nohup ./Monitor >/dev/null 2>&1 &)
    return
  fi
  if [[ -f "$CIL/spustit.command" ]]; then
    log "start spustit.command"
    nohup bash "$CIL/spustit.command" >/dev/null 2>&1 &
    return
  fi
  if [[ -f "$CIL/main.py" ]]; then
    log "start python main.py"
    if [[ -x "$CIL/.venv.nosync/bin/python" ]]; then
      (cd "$CIL" && nohup "$CIL/.venv.nosync/bin/python" -u main.py >/dev/null 2>&1 &)
    elif [[ -x "$CIL/.venv/bin/python" ]]; then
      (cd "$CIL" && nohup "$CIL/.venv/bin/python" -u main.py >/dev/null 2>&1 &)
    else
      (cd "$CIL" && nohup python3 -u main.py >/dev/null 2>&1 &)
    fi
    return
  fi
  log "Neni co restartovat"
}

start_app
log "=== Update done ==="
exit 0
