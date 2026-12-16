#!/usr/bin/env bash
# Build Ninaivu Viewer, the family app in a Mac window with its own photo
# store (installers/macos/viewer/Sources, README.md beside this script).
#
#   bash installers/macos/viewer/build.sh        on a Mac with the Xcode command line tools
#
# Makes installers/macos/build/Ninaivu-Viewer-<version>-macos-arm64.zip,
# holding "Ninaivu Viewer.app". Nothing but Swift and Apple's own
# frameworks: no Python, no downloads. Signed and notarised with the same
# identity and profile as the server app when NINAIVU_MAC_SIGN_IDENTITY and
# NINAIVU_NOTARY_PROFILE are set (installers/macos/build.sh), unsigned
# (ad hoc) otherwise.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
version=$(python3 -c "import re,pathlib;print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', pathlib.Path('$root/ninaivu/__init__.py').read_text()).group(1))")
out="$root/installers/macos/build"
work="$out/viewer"
app="$work/Ninaivu Viewer.app"
rm -rf "$work"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"

# 1. The program. macOS 13 is the oldest it runs on (NSLock, WKDownload,
#    async URLSession are all older; 13 keeps the build to one toolchain's
#    checks). Swift 5 language mode: the code keeps its own threads apart
#    (Proxy.swift's one queue, ThumbStore's lock).
xcrun swiftc -O -swift-version 5 -target arm64-apple-macos13.0 \
    -framework AppKit -framework WebKit -framework Network -framework CryptoKit \
    -o "$app/Contents/MacOS/NinaivuViewer" "$here"/Sources/*.swift

# 2. The icon (the server app's own) and the plist.
if ! iconutil -c icns "$root/installers/macos/ninaivu.iconset" -o "$app/Contents/Resources/ninaivu.icns"; then
    python3 "$root/installers/macos/pack_icon.py" "$root/installers/macos/ninaivu.iconset" "$app/Contents/Resources/ninaivu.icns"
fi
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Ninaivu Viewer</string>
  <key>CFBundleDisplayName</key><string>Ninaivu Viewer</string>
  <key>CFBundleIdentifier</key><string>org.ninaivu.viewer</string>
  <key>CFBundleVersion</key><string>$version</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>NinaivuViewer</string>
  <key>CFBundleIconFile</key><string>ninaivu</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.photography</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>Jagadeesh Rajendran · MIT licence</string>
  <key>NSLocalNetworkUsageDescription</key><string>Ninaivu Viewer shows the family app from your Ninaivu server on the home network.</string>
  <key>NSMicrophoneUsageDescription</key><string>Ninaivu records a voice story about a photograph when you ask it to.</string>
  <!-- A household's Ninaivu is usually plain HTTP on the home network or
       over Tailscale (which encrypts it on the way). -->
  <key>NSAppTransportSecurity</key><dict>
    <key>NSAllowsArbitraryLoads</key><true/>
    <key>NSAllowsLocalNetworking</key><true/>
  </dict>
</dict></plist>
PLIST

# 3. Signed, then zipped (and notarised when a profile is set).
zip="$out/Ninaivu-Viewer-$version-macos-arm64.zip"
rm -f "$zip"
if [ -n "${NINAIVU_MAC_SIGN_IDENTITY:-}" ]; then
    codesign --force --options runtime --timestamp --sign "$NINAIVU_MAC_SIGN_IDENTITY" \
        --entitlements "$here/entitlements.plist" "$app"
    codesign --verify --strict "$app"
else
    codesign --force --sign - --entitlements "$here/entitlements.plist" "$app"
    echo "warning: Ninaivu Viewer is signed ad hoc; set NINAIVU_MAC_SIGN_IDENTITY for a release" >&2
fi
(cd "$work" && ditto -c -k --keepParent "Ninaivu Viewer.app" "$zip")
if [ -n "${NINAIVU_MAC_SIGN_IDENTITY:-}" ] && [ -n "${NINAIVU_NOTARY_PROFILE:-}" ]; then
    xcrun notarytool submit "$zip" --keychain-profile "$NINAIVU_NOTARY_PROFILE" \
        ${NINAIVU_NOTARY_KEYCHAIN:+--keychain "$NINAIVU_NOTARY_KEYCHAIN"} --wait
    xcrun stapler staple "$app"
    xcrun stapler validate "$app"
    rm -f "$zip"
    (cd "$work" && ditto -c -k --keepParent "Ninaivu Viewer.app" "$zip")
fi
echo "made $zip"
