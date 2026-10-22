#!/bin/sh
# Builds Jarvis.app (the menu bar app) into ~/Applications. No Xcode needed, only the Command Line Tools.
#   app/build.sh            build and install
#   app/build.sh --run      build, then (re)start it
set -e
cd "$(dirname "$0")"
REPO="$(cd .. && pwd)"
APP="$HOME/Applications/Jarvis.app"
mkdir -p build
# Some Command Line Tools installs keep a stale module.modulemap next to bridging.modulemap, which
# breaks every Swift build ("redefinition of module 'SwiftBridging'"). Hide it with a VFS overlay
# instead of deleting a system file.
STALE=/Library/Developer/CommandLineTools/usr/include/swift/module.modulemap
OVERLAY=""
if [ -f "$STALE" ] && [ -f "$(dirname "$STALE")/bridging.modulemap" ]; then
    : > build/empty.modulemap
    cat > build/overlay.yaml <<YAML
{"version": 0, "roots": [{"name": "$(dirname "$STALE")", "type": "directory", "contents": [
  {"name": "module.modulemap", "type": "file", "external-contents": "$PWD/build/empty.modulemap"}]}]}
YAML
    OVERLAY="-vfsoverlay build/overlay.yaml -Xcc -ivfsoverlay -Xcc build/overlay.yaml"
fi
swiftc -O -swift-version 5 -enable-bare-slash-regex -target arm64-apple-macos14.0 -parse-as-library $OVERLAY \
    -o build/Jarvis Sources/*.swift
if [ ! -f build/AppIcon.icns ] || [ icon.swift -nt build/AppIcon.icns ]; then
    swiftc $OVERLAY -o build/icon icon.swift
    rm -rf build/AppIcon.iconset
    build/icon build/AppIcon.iconset
    iconutil -c icns build/AppIcon.iconset -o build/AppIcon.icns
fi
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
# Unlink first: a running Jarvis keeps its own copy (overwriting a running signed binary in place can crash it).
rm -f "$APP/Contents/MacOS/Jarvis"
cp build/Jarvis "$APP/Contents/MacOS/Jarvis"
cp build/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
rm -rf "$APP/Contents/Resources/Samples"
cp -R Samples "$APP/Contents/Resources/Samples"
sed -e "s|__REPO__|$REPO|" -e "s|__BUILD__|$(date +%Y%m%d%H%M)|" Info.plist > "$APP/Contents/Info.plist"
# A stable signature keeps macOS permissions (Full Disk Access, Accessibility...) across rebuilds; an
# ad-hoc signature changes every build and macOS then treats each build as a new app.
IDENTITY=$(security find-identity -p codesigning 2>/dev/null \
    | awk '/"Jarvis Local Signing"|"Finger Mouse Local Signing"/ {print $2; exit}')
codesign --force --sign "${IDENTITY:--}" "$APP"
echo "Signed with ${IDENTITY:-ad-hoc signature}"
echo "Built $APP (engine: $REPO/.venv/bin/jarvis)"
if [ "$1" = "--run" ]; then
    osascript -e 'tell application id "local.jarvis" to quit' >/dev/null 2>&1 || true
    sleep 1
    open "$APP"
fi
