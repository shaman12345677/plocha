#!/bin/bash
# Build Monitor.app → Developer ID podpis → notarytool → staple → DMG.
# Credentials: Podpis/ (nebo .env.build). Výstup mimo Documents (/tmp), kvůli
# com.apple.provenance (resource fork / Finder detritus).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

PODPIS_DIR="${PODPIS_DIR:-$ROOT/../Podpis}"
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

if [[ -z "${APPLE_API_KEY:-}" ]]; then
  APPLE_API_KEY="$(ls "$PODPIS_DIR"/AuthKey_*.p8 2>/dev/null | head -n 1 || true)"
fi
API_KEY="${APPLE_API_KEY:-}"
if [[ -z "${APPLE_API_KEY_ID:-}" && -n "$API_KEY" ]]; then
  APPLE_API_KEY_ID="$(basename "$API_KEY" | sed -E 's/^AuthKey_([^.]+)\.p8$/\1/')"
fi
API_KEY_ID="${APPLE_API_KEY_ID:-}"
API_ISSUER="${APPLE_API_ISSUER_ID:-}"
TEAM_ID="${APPLE_TEAM_ID:-}"
# Preferuj hash (bez UTF-8 jména TOMÁŠ — v shellu se snadno rozbije encoding).
SIGN_ID="${APPLE_SIGN_IDENTITY:-}"
if [[ -z "$SIGN_ID" ]]; then
  SIGN_ID="$(
    security find-identity -v -p codesigning 2>/dev/null \
      | awk '/Developer ID Application/ {print $2; exit}'
  )"
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "build_mac.sh jen na macOS." >&2
  exit 1
fi
if [[ ! -f "$API_KEY" ]]; then
  echo "Chybí API klíč: $API_KEY" >&2
  echo "Očekávám Podpis AuthKey, nebo APPLE_API_KEY v .env.build." >&2
  exit 1
fi
if [[ -z "$API_ISSUER" || -z "$TEAM_ID" ]]; then
  echo "Doplň APPLE_API_ISSUER_ID a APPLE_TEAM_ID do .env.build." >&2
  exit 1
fi
if [[ ! -f "$ENTITLEMENTS" ]]; then
  echo "Chybí entitlements: $ENTITLEMENTS" >&2
  exit 1
fi
if [[ -z "$SIGN_ID" ]]; then
  echo "V Keychain není Developer ID Application certifikát." >&2
  security find-identity -v -p codesigning >&2 || true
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
DMG_NAME="Monitor-${VERSION}-macos-${ARCH_TAG}.dmg"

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
  --exclude '.venv.nosync.*/' \
  --exclude '.venv.nosync.*' \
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

echo "==> Codesign (uvnitř → ven) · identity $SIGN_ID"
# Všechny Mach-O od nejhlubších cest (Python.framework Versions/3.14/Python, Qt, .so…).
# macOS bash 3.2: bez mapfile.
_MACH_LIST="$OUT/macho-list.txt"
: > "$_MACH_LIST"
find "$APP" -type f -print0 | while IFS= read -r -d '' f; do
  if file -b "$f" 2>/dev/null | grep -q 'Mach-O'; then
    depth=$(awk -v p="$f" 'BEGIN{print gsub(/\//,"/",p)}')
    printf '%05d\t%s\n' "$depth" "$f" >> "$_MACH_LIST"
  fi
done
# Hlubší dřív
sort -rn "$_MACH_LIST" | while IFS=$'\t' read -r _depth f; do
  [[ -n "$f" ]] || continue
  echo "  sign ${f#"$APP"/}"
  sign_one "$f"
done
# Bundle nakonec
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

echo "==> DMG (Monitor.app + Applications)"
DMG_ROOT="$OUT/dmg-root"
DMG_PATH="$OUT/$DMG_NAME"
rm -rf "$DMG_ROOT" "$DMG_PATH"
mkdir -p "$DMG_ROOT"
# Čistá kopie stapled app (bez aktualizace.sh ve volume — jen app + Applications)
cp -R "$APP" "$DMG_ROOT/Monitor.app"
ln -s /Applications "$DMG_ROOT/Applications"

# RW → komprese UDZO (spolehlivější než rovnou UDZO u velkých app)
RW_DMG="$OUT/pack-rw.dmg"
rm -f "$RW_DMG"
hdiutil create \
  -volname "Monitor" \
  -srcfolder "$DMG_ROOT" \
  -ov \
  -format UDRW \
  -fs HFS+ \
  "$RW_DMG"
hdiutil convert "$RW_DMG" -format UDZO -imagekey zlib-level=9 -o "$DMG_PATH"
rm -f "$RW_DMG"

echo "==> Codesign DMG"
codesign --force --sign "$SIGN_ID" --timestamp "$DMG_PATH"
codesign --verify --verbose=2 "$DMG_PATH"

echo "==> Notarizace DMG"
API_KEY_ABS="$(cd "$(dirname "$API_KEY")" && pwd)/$(basename "$API_KEY")"
xcrun notarytool submit "$DMG_PATH" \
  --key "$API_KEY_ABS" \
  --key-id "$API_KEY_ID" \
  --issuer "$API_ISSUER" \
  --wait

echo "==> Staple DMG"
xcrun stapler staple "$DMG_PATH"
xcrun stapler validate "$DMG_PATH"

DEST_DMG="$ROOT/dist-mac/$DMG_NAME"
mkdir -p "$ROOT/dist-mac"
cp -f "$DMG_PATH" "$DEST_DMG"
# Alias se „signed“ — auto-update skóruje i tento název, ale preferuje macos-*.dmg.
cp -f "$DMG_PATH" "$ROOT/dist-mac/Monitor-${VERSION}-signed.dmg"

# Distribuční zip (ditto = symlinky Frameworks OK). Kořen: Monitor.app + aktualizace.sh.
ZIP_NAME="Monitor-${VERSION}-macos-${ARCH_TAG}.zip"
DEST_ZIP="$ROOT/dist-mac/$ZIP_NAME"
rm -f "$DEST_ZIP"
# Bez --keepParent → Monitor.app a skripty přímo v kořeni zipu (ne složka stage/).
cp -f "$ROOT/aktualizace.sh" "$STAGE/aktualizace.sh"
chmod +x "$STAGE/aktualizace.sh"
ditto -c -k "$STAGE" "$DEST_ZIP"

echo
echo "Hotovo."
echo "  App:  $APP"
echo "  DMG:  $DMG_PATH"
echo "  Copy: $DEST_DMG"
echo "  Zip:  $DEST_ZIP"
echo "  Bundle ID: $BUNDLE_ID · Team: $TEAM_ID"
echo
echo "Nahraj na GitHub Release:"
echo "  gh release create v${VERSION} \"$DEST_DMG\" \"$DEST_ZIP\" --title \"Monitor ${VERSION}\" --notes \"Mac: preferuj DMG (oprava symlinků po zip update).\""
echo "  # nebo: gh release upload v${VERSION} \"$DEST_DMG\" \"$DEST_ZIP\" --clobber"