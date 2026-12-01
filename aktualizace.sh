#!/bin/bash
# Monitor self-update (macOS).
# Pro Monitor.app: atomic ditto replace (rsync/cp rozbiji symlinky + podpis).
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
sleep 3

pkill -f "/Monitor.app/Contents/MacOS/Monitor" 2>/dev/null || true
pkill -f "/Monitor/Monitor$" 2>/dev/null || true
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

install_app_bundle() {
  local src_app="$1"
  local dest_app="$2"
  local parent
  parent="$(dirname "$dest_app")"
  mkdir -p "$parent"
  local tmp="${dest_app}.updating"
  rm -rf "$tmp"
  log "ditto $src_app -> $tmp"
  if command -v ditto >/dev/null 2>&1; then
    if ! ditto "$src_app" "$tmp" >>"$LOG" 2>&1; then
      log "ditto failed"
      rm -rf "$tmp"
      return 1
    fi
  else
    if ! cp -R "$src_app" "$tmp" >>"$LOG" 2>&1; then
      log "cp -R failed"
      rm -rf "$tmp"
      return 1
    fi
  fi
  rm -rf "$dest_app"
  mv "$tmp" "$dest_app"
  chmod -R u+x "$dest_app/Contents/MacOS" 2>/dev/null || true
  xattr -dr com.apple.quarantine "$dest_app" 2>/dev/null || true
  xattr -dr com.apple.provenance "$dest_app" 2>/dev/null || true
  log "Installed app bundle $dest_app"
  return 0
}

log "Copying..."

# 1) Preferuj cely Monitor.app (zip/DMG payload)
if [[ -d "$ZDROJ/Monitor.app" ]]; then
  DEST_APP="$CIL/Monitor.app"
  if [[ "$CIL" == *.app ]]; then
    DEST_APP="$CIL"
  fi
  if ! install_app_bundle "$ZDROJ/Monitor.app" "$DEST_APP"; then
    log "FAIL app bundle install"
    exit 1
  fi
  # Vedlejsi skripty vedle .app (pokud cil je parent)
  if [[ "$DEST_APP" != "$CIL" ]]; then
    for extra in aktualizace.sh spustit.command; do
      if [[ -f "$ZDROJ/$extra" ]]; then
        cp -f "$ZDROJ/$extra" "$CIL/$extra"
        chmod +x "$CIL/$extra" 2>/dev/null || true
        log "OK $extra"
      fi
    done
  fi
else
  # 2) Source / onedir tree — rsync/cp bez merge do .app
  if command -v rsync >/dev/null 2>&1; then
    RSYNC_EX=()
    for item in "${EXCLUDE[@]}"; do
      RSYNC_EX+=(--exclude "$item")
    done
    if rsync -a "${RSYNC_EX[@]}" "$ZDROJ"/ "$CIL"/ >>"$LOG" 2>&1; then
      log "rsync OK"
    else
      log "rsync failed, trying cp"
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
  if [[ -d "$CIL/Monitor.app" ]]; then
    chmod -R u+x "$CIL/Monitor.app/Contents/MacOS" 2>/dev/null || true
    xattr -dr com.apple.quarantine "$CIL/Monitor.app" 2>/dev/null || true
  fi
  if [[ -x "$CIL/Monitor" ]]; then
    chmod +x "$CIL/Monitor"
  fi
fi

sleep 1

start_app() {
  if [[ -n "$RESTART" && -e "$RESTART" ]]; then
    log "Starting $RESTART"
    if [[ "$RESTART" == *.command || "$RESTART" == *.sh ]]; then
      nohup bash "$RESTART" >/dev/null 2>&1 &
    elif [[ "$RESTART" == *.app ]] || [[ -d "$RESTART" && "$RESTART" == *.app ]]; then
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
  if [[ "$CIL" == *.app && -d "$CIL" ]]; then
    log "open $CIL"
    open "$CIL"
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
