#!/bin/sh
# Build "Tejl Sign.app" (a double-clickable launcher for the desktop app) into ~/Applications.
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
UV="$(command -v uv || echo /opt/homebrew/bin/uv)"
"$UV" --directory "$REPO" sync --quiet
APP="${1:-$HOME/Applications}/Tejl Sign.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$REPO/assets/TejlSign.icns" "$APP/Contents/Resources/TejlSign.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Tejl Sign</string>
  <key>CFBundleDisplayName</key><string>Tejl Sign</string>
  <key>CFBundleIdentifier</key><string>hr.tejl.sign</string>
  <key>CFBundleExecutable</key><string>tejl-sign</string>
  <key>CFBundleIconFile</key><string>TejlSign</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>0.1.0</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
cat > "$APP/Contents/MacOS/tejl-sign" <<SH
#!/bin/sh
# exec keeps this process (and its window) owned by the app bundle
exec "$REPO/.venv/bin/python" -m tejl_sign.app "\$@"
SH
chmod +x "$APP/Contents/MacOS/tejl-sign"
touch "$APP"  # refresh the Finder / Dock icon cache
echo "built: $APP"
