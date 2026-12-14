#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_NAME="Decrypto Host.app"
OUT_APP="$SCRIPT_DIR/dist/$APP_NAME"
CONTENTS="$OUT_APP/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RES_DIR="$CONTENTS/Resources"
APP_RES="$RES_DIR/app"

rm -rf "$OUT_APP"
mkdir -p "$MACOS_DIR" "$APP_RES/mac_app"

cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key>
  <string>DecryptoHost</string>
  <key>CFBundleIconFile</key>
  <string>DecryptoHost</string>
  <key>CFBundleIdentifier</key>
  <string>com.gavinwhitaker.decrypto.host</string>
  <key>CFBundleName</key>
  <string>Decrypto Host</string>
  <key>CFBundleDisplayName</key>
  <string>Decrypto Host</string>
  <key>CFBundleVersion</key>
  <string>1.0.0</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
</dict>
</plist>
PLIST

echo "Compiling DecryptoHost..."
swiftc -O "$SCRIPT_DIR/macos/DecryptoHost.swift" \
  -framework Cocoa \
  -framework WebKit \
  -o "$MACOS_DIR/DecryptoHost"

echo "Bundling server & assets..."
cp "$SCRIPT_DIR/macos/DecryptoHost.icns" "$RES_DIR/DecryptoHost.icns"
cp "$REPO_ROOT/wordlist.txt" "$APP_RES/wordlist.txt"
cp "$SCRIPT_DIR/__init__.py" "$APP_RES/mac_app/__init__.py"
cp "$SCRIPT_DIR/game.py" "$APP_RES/mac_app/game.py"
cp "$SCRIPT_DIR/server.py" "$APP_RES/mac_app/server.py"
cp -R "$SCRIPT_DIR/static" "$APP_RES/mac_app/static"
ln -s "$SCRIPT_DIR/.venv" "$APP_RES/mac_app/.venv"

echo "Built $OUT_APP"
