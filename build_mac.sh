#!/bin/bash
# Build Monitor.app → Developer ID podpis → notarytool → staple → zip.
# Credentials: Podpis/ (nebo .env.build). Výstup mimo Documents (/tmp), kvůli
# com.apple.provenance (resource fork / Finder detritus).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

PODPIS_DIR="${PODPIS_DIR:-/Users/samekt/Documents/programovani/Podpis}"
WORK="${MONITOR_BUILD_DIR:-/tmp/monitor-mac-build}"
OUT="${MONITOR_DIST_DIR:-/tmp/monitor-mac-dist}"
ENTITLEMENTS="$ROOT/packaging/entitlements.mac.plist"
BUNDLE_ID="${APPLE_BUNDLE_ID:-cz.samek.monitor}"

# Volitelně načti .env.build
if [[ -f "$ROOT/.env.build" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env.build"
  set +a
fi

API_KEY="${APPLE_API_KEY:-$PODPIS_DIR/AuthKey_248C9LR3S4.p8}"
API_KEY_ID="${APPLE_API_KEY_ID:-248C9LR3S4}"
API_ISSUER="${APPLE_API_ISSUER_ID:-64ad6492-e2fe-4973-9b41-79217eaaa6c5}"
TEAM_ID="${APPLE_TEAM_ID:-5VL45NGMHA}"
SIGN_ID="${APPLE_SIGN_IDENTITY:-Developer ID Application: s TOMÁŠ SAMEK (5VL45NGMHA)}"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "build_mac.sh jen na macOS." >&2
  exit 1
fi
if [[ ! -f "$API_KEY" ]]; then
  echo "Chybí API klíč: $API_KEY" >&2
  echo "Očekávám Podpis AuthKey, nebo APPLE_API_KEY v .env.build." >&2
  exit 1
fi
if [[ ! -f "$ENTITLEMENTS" ]]; then
  echo "Chybí entitlements: $ENTITLEMENTS" >&2
  exit 1
fi
if ! security find-identity -v -p codesigning | grep -Fq "$SIGN_ID"; then
  echo "V Keychain není certifikát: $SIGN_ID" >&2
  exit 1
fi

VERSION="$(python3 - <<'PY'
import re
from pathlib import Path
text = Path("main.py").read_text(encoding="utf-8")
m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
print(m.group(1) if m else "0.0.0")
PY
)"
ARCH="$(uname -m)"
case "$ARCH" in
  arm64|aarch64) ARCH_TAG="arm64" ;;
  *) ARCH_TAG="x64" ;;
esac
ZIP_NAME="Monitor-${VERSION}-macos-${ARCH_TAG}.zip"

echo "==> Monitor $VERSION · $ARCH_TAG"
echo "    sign: $SIGN_ID"
echo "    key:  $API_KEY"
echo "    work: $WORK"
echo "    out:  $OUT"

# Python / PyInstaller
PY=""
for candidate in \
  "$ROOT/.venv.nosync/bin/python" \
  "$ROOT/.venv/bin/python" \
  python3.14 \
  /opt/homebrew/bin/python3.14 \
  python3
do
  if [[ -x "$candidate" ]] || command -v "$candidate" >/dev/null 2>&1; then
    PY="$(command -v "$candidate" 2>/dev/null || echo "$candidate")"
    [[ -x "$PY" ]] || continue
    break
  fi
done
if [[ -z "$PY" || ! -x "$PY" ]]; then
  echo "Chybí python (zkus ./spustit.command nejdřív)." >&2
  exit 1
fi
if ! "$PY" -c "import PyInstaller" 2>/dev/null; then
  echo "Instaluji pyinstaller…"
  "$PY" -m pip install -U pyinstaller
fi

rm -rf "$WORK" "$OUT"
mkdir -p "$WORK" "$OUT"

echo "==> Kopíruji zdroj do $WORK (mimo Documents)"
rsync -a \
  --exclude '.venv/' \
  --exclude '.venv.nosync/' \
  --exclude '.venv-win/' \
  --exclude 'venv/' \
  --exclude 'dist/' \
  --exclude 'build/' \
  --exclude 'dist-win/' \
  --exclude '__pycache__/' \
  --exclude '.git/' \
  --exclude '*.pyc' \
  --exclude 'settings.json' \
  --exclude 'update_token.txt' \
  --exclude '.env.build' \
  "$ROOT/" "$WORK/src/"

cd "$WORK/src"

echo "==> PyInstaller"
"$PY" -m PyInstaller --noconfirm --clean vibe.spec

APP="$WORK/src/dist/Monitor.app"
if [[ ! -d "$APP" ]]; then
  echo "PyInstaller nevytvořil Monitor.app (dist/Monitor.app)." >&2
  ls -la "$WORK/src/dist" >&2 || true
  exit 1
fi

# Doplň aktualizační skripty vedle .app (do zipu).
STAGE="$OUT/stage"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/Monitor.app"
cp -f "$ROOT/aktualizace.sh" "$STAGE/aktualizace.sh"
cp -f "$ROOT/aktualizace.ps1" "$STAGE/aktualizace.ps1" 2>/dev/null || true
chmod +x "$STAGE/aktualizace.sh"
APP="$STAGE/Monitor.app"

echo "==> Čistím xattr / provenance"
xattr -cr "$APP" || true
find "$APP" -print0 | xargs -0 xattr -c 2>/dev/null || true

sign_one() {
  local path="$1"
  codesign \
    --force \
    --options runtime \
    --timestamp \
    --entitlements "$ENTITLEMENTS" \
    --sign "$SIGN_ID" \
    "$path"
}

echo "==> Codesign (uvnitř → ven)"
# .so / .dylib / framework binaries
while IFS= read -r -d '' f; do
  sign_one "$f" || true
done < <(find "$APP" \( -name '*.so' -o -name '*.dylib' -o -name '*.framework' \) -print0)

# nested executables (bez samotného .app)
while IFS= read -r -d '' f; do
  if [[ -f "$f" && -x "$f" ]]; then
    file "$f" 2>/dev/null | grep -q 'Mach-O' || continue
    sign_one "$f" || true
  fi
done < <(find "$APP/Contents" -type f -perm +111 -print0)

# hlavní binárka + bundle
if [[ -f "$APP/Contents/MacOS/Monitor" ]]; then
  sign_one "$APP/Contents/MacOS/Monitor"
fi
sign_one "$APP"

echo "==> Ověření podpisu"
codesign --verify --deep --strict --verbose=2 "$APP"
spctl --assess --type execute --verbose=4 "$APP" 2>&1 | cat || true

SUBMIT_ZIP="$OUT/Monitor-submit.zip"
echo "==> Zip pro notarytool: $SUBMIT_ZIP"
rm -f "$SUBMIT_ZIP"
ditto -c -k --keepParent "$APP" "$SUBMIT_ZIP"

echo "==> Notarizace (notarytool)"
# notarytool chce key v souboru; cesta absolutní
API_KEY_ABS="$(cd "$(dirname "$API_KEY")" && pwd)/$(basename "$API_KEY")"
xcrun notarytool submit "$SUBMIT_ZIP" \
  --key "$API_KEY_ABS" \
  --key-id "$API_KEY_ID" \
  --issuer "$API_ISSUER" \
  --wait

echo "==> Staple"
xcrun stapler staple "$APP"
xcrun stapler validate "$APP"
spctl --assess --type execute --verbose=4 "$APP" 2>&1 | cat

FINAL_ZIP="$OUT/$ZIP_NAME"
echo "==> Release zip: $FINAL_ZIP"
rm -f "$FINAL_ZIP"
(
  cd "$STAGE"
  zip -ry "$FINAL_ZIP" . -x '*.DS_Store'
)

# Kopie do projektu (volitelně) — jen zip, ne .app (Documents provenance)
DEST_ZIP="$ROOT/dist-mac/$ZIP_NAME"
mkdir -p "$ROOT/dist-mac"
cp -f "$FINAL_ZIP" "$DEST_ZIP"

echo
echo "Hotovo."
echo "  App:  $APP"
echo "  Zip:  $FINAL_ZIP"
echo "  Copy: $DEST_ZIP"
echo "  Bundle ID: $BUNDLE_ID · Team: $TEAM_ID"
echo
echo "Nahraj na GitHub Release:"
echo "  gh release upload v${VERSION} \"$DEST_ZIP\" --clobber"
echo "  # nebo nový tag: gh release create v${VERSION} \"$DEST_ZIP\""
