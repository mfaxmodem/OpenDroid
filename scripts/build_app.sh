#!/bin/bash
# Build dist/OpenDroid.app and dist/OpenDroid-<version>.dmg from the sources
# in this repository.  Needs only the tools that ship with macOS (python3,
# sips, iconutil, codesign, ditto, hdiutil).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/dist/OpenDroid.app"

echo ">> Cleaning $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app" "$APP/Contents/Resources/vendor"

echo ">> Copying app files"
cp "$ROOT/packaging/Info.plist" "$APP/Contents/Info.plist"
cp -R "$ROOT/opendroid" "$APP/Contents/Resources/app/opendroid"
find "$APP/Contents/Resources/app" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$APP/Contents/Resources/app" -name "*.pyc" -delete 2>/dev/null || true
cp -R "$ROOT/vendor/." "$APP/Contents/Resources/vendor/"

# App icon (optional: only if packaging/AppIcon.icns exists, or a PNG we can convert)
if [ -f "$ROOT/packaging/AppIcon.icns" ]; then
    cp "$ROOT/packaging/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
elif [ -f "$ROOT/packaging/icon.png" ]; then
    echo ">> Building AppIcon.icns from packaging/icon.png"
    TMP="$(mktemp -d)"
    ICONSET="$TMP/AppIcon.iconset"
    mkdir -p "$ICONSET"
    SRC="$ROOT/packaging/icon.png"
    for size in 16 32 128 256 512; do
        sips -z "$size" "$size" "$SRC" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
        dbl=$((size * 2))
        sips -z "$dbl" "$dbl" "$SRC" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
    done
    if iconutil -c icns "$ICONSET" -o "$ROOT/packaging/AppIcon.icns" 2>/dev/null; then
        cp "$ROOT/packaging/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
    else
        echo "   (iconutil failed; continuing without an icon)"
    fi
    rm -rf "$TMP"
fi

echo ">> Writing launcher"
cat > "$APP/Contents/MacOS/OpenDroid" <<'LAUNCHER'
#!/bin/bash
# OpenDroid launcher: runs the local control panel and opens it in the browser.
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
export OPENDROID_HOME="$RES"

LOG_DIR="$HOME/Library/Logs/OpenDroid"
mkdir -p "$LOG_DIR"
PIDFILE="${TMPDIR:-/tmp}/opendroid-$(id -u).pid"
URLFILE="${TMPDIR:-/tmp}/opendroid-$(id -u).url"

# Already running? Just show the panel again.
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null && [ -s "$URLFILE" ]; then
    /usr/bin/open "$(cat "$URLFILE")" >/dev/null 2>&1 || true
    exit 0
fi

echo $$ > "$PIDFILE"
export OPENDROID_URL_FILE="$URLFILE"
export OPENDROID_PID_FILE="$PIDFILE"
: > "$LOG_DIR/app.log"
exec /usr/bin/python3 -u "$RES/app/opendroid/__main__.py" gui >> "$LOG_DIR/app.log" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/OpenDroid"

echo ">> Signing (ad-hoc)"
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || echo "   (codesign skipped)"

# Keep a copy of the launcher-safe ls check for the bundle layout
test -f "$APP/Contents/Resources/app/opendroid/__main__.py"
test -f "$APP/Contents/Resources/app/opendroid/webui/index.html"
test -x "$APP/Contents/Resources/vendor/platform-tools/adb"

echo "Built $APP"
echo "Launch it with:  open \"$APP\"   (or drag it to /Applications)"

# ------------------------------------------------------------- DMG installer
# The DMG holds OpenDroid.app next to an Applications shortcut, so the user
# opens it and drags the app into /Applications.  Built with hdiutil.
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$ROOT/packaging/Info.plist")"
DMG="$ROOT/dist/OpenDroid-$VERSION.dmg"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

echo ">> Building $DMG"
ditto "$APP" "$STAGE/OpenDroid.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -quiet -volname "OpenDroid" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
test -f "$DMG"

echo "Built $DMG"
echo "Install it with:  open \"$DMG\"   (drag OpenDroid to Applications)"
