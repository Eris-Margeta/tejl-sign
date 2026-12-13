#!/bin/bash
# Build "Tejl Sign.app" as a standalone app, sign it with your Developer ID, notarize it with
# Apple, and package it as a DMG ready for a GitHub release.
#
#   scripts/build-release.sh            # sign + notarize (needs the one-time setup below)
#   scripts/build-release.sh --adhoc    # local test build: ad-hoc signed, not notarized
#
# One-time setup:
#   1. A "Developer ID Application" certificate in your keychain
#      (Xcode > Settings > Accounts > Manage Certificates > + > Developer ID Application).
#   2. Notary credentials stored in the keychain under the profile name below:
#      xcrun notarytool store-credentials tejl-sign-notary --apple-id YOU@example.com --team-id TEAMID
#      (it asks for an app-specific password from account.apple.com)
#
# Overrides: SIGN_IDENTITY="Developer ID Application: …"  NOTARY_PROFILE=name
set -euo pipefail
cd "$(dirname "$0")/.."

ADHOC=0
[[ "${1:-}" == "--adhoc" ]] && ADHOC=1
NOTARY_PROFILE="${NOTARY_PROFILE:-tejl-sign-notary}"
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
ARCH=$(uname -m)
APP="dist/Tejl Sign.app"
DMG="dist/Tejl-Sign-${VERSION}-macOS-${ARCH}.dmg"
ENT="packaging/entitlements.plist"

if [[ $ADHOC == 1 ]]; then
  IDENTITY="-"
else
  IDENTITY="${SIGN_IDENTITY:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: [^"]*\)".*/\1/p' | head -1)}"
  if [[ -z "$IDENTITY" ]]; then
    echo "No 'Developer ID Application' certificate found. See the setup notes at the top of this script," >&2
    echo "or run with --adhoc for a local test build." >&2
    exit 1
  fi
  xcrun notarytool history --keychain-profile "$NOTARY_PROFILE" >/dev/null 2>&1 || {
    echo "No notary credentials under profile '$NOTARY_PROFILE'. Run:" >&2
    echo "  xcrun notarytool store-credentials $NOTARY_PROFILE --apple-id YOU@example.com --team-id TEAMID" >&2
    exit 1
  }
fi
echo "==> Tejl Sign $VERSION ($ARCH), signing as: $IDENTITY"

echo "==> Icon and app bundle"
uv sync --quiet --group build
uv run --quiet python scripts/make-icon.py >/dev/null
rm -rf build "$APP" "$DMG"
uv run --group build pyinstaller --noconfirm --clean --log-level WARN \
  --distpath dist --workpath build packaging/tejl-sign.spec

echo "==> Code signing (hardened runtime)"
SIGN=(codesign --force --options runtime --timestamp --sign "$IDENTITY")
[[ $ADHOC == 1 ]] && SIGN=(codesign --force --options runtime --sign "$IDENTITY")
# every Mach-O inside the bundle first, innermost first, then the app itself
find "$APP/Contents" -type f \( -perm -u+x -o -name "*.dylib" -o -name "*.so" \) -print0 |
  while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q "Mach-O"; then "${SIGN[@]}" "$f" 2>/dev/null; fi
  done
"${SIGN[@]}" --entitlements "$ENT" "$APP/Contents/MacOS/Tejl Sign"
"${SIGN[@]}" --entitlements "$ENT" "$APP"
codesign --verify --deep --strict --verbose=1 "$APP"

notarize() {
  echo "==> Notarizing $(basename "$1") (usually a few minutes)"
  xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait --timeout 30m |
    tee build/notary.log
  grep -q "status: Accepted" build/notary.log || {
    id=$(sed -n 's/^ *id: //p' build/notary.log | head -1)
    [[ -n "$id" ]] && xcrun notarytool log "$id" --keychain-profile "$NOTARY_PROFILE"
    exit 1
  }
}

if [[ $ADHOC == 0 ]]; then
  ditto -c -k --keepParent "$APP" build/app.zip
  notarize build/app.zip
  xcrun stapler staple "$APP"
fi

echo "==> Disk image"
STAGE=build/dmg
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -quiet -volname "Tejl Sign $VERSION" -srcfolder "$STAGE" -fs HFS+ -format ULMO -ov "$DMG"

if [[ $ADHOC == 0 ]]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
  notarize "$DMG"
  xcrun stapler staple "$DMG"
  spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"
  spctl --assess --type execute --verbose=2 "$APP"
fi

shasum -a 256 "$DMG" | tee "$DMG.sha256"
echo "==> Done: $DMG"
