#!/bin/sh
# Package an existing arm64 app without changing the sealed bundle.
set -eu
cd "$(dirname "$0")/.."
app='PiNT Flow.app'
version=$(plutil -extract CFBundleShortVersionString raw "dist/$app/Contents/Info.plist")
minimum=$(plutil -extract LSMinimumSystemVersion raw "dist/$app/Contents/Info.plist")
image="$PWD/dist/PiNT-Flow-$version-macOS-arm64.dmg"
[ ! -e "$image" ] || { echo "Move the existing DMG before rebuilding." >&2; exit 1; }
codesign --verify --deep --strict "dist/$app"
lipo "dist/$app/Contents/MacOS/PiNT Flow" -verify_arch arm64
mkdir -p build
work=$(mktemp -d "$PWD/build/dmg.XXXXXX")
stage="$work/stage"
mount="$work/mounted"
attached=false
cleanup() {
    if [ "$attached" = true ]; then
        hdiutil detach "$mount" || return 1
    fi
    rm -rf "$work"
}
trap cleanup EXIT
mkdir "$stage" "$mount"
case "${1:-}" in
    --signed)
        xcrun stapler validate "dist/$app"
        ditto "dist/$app" "$stage/$app"
        signing='The app is Developer ID signed and notarised by Apple.'
        ;;
    '')
        ditto --noextattr --norsrc "dist/$app" "$stage/$app"
        signing='The app is ad hoc signed. It has no Developer ID signature
or notarisation. Follow your organisation’s policy if macOS blocks it.'
        ;;
    *) exit 2 ;;
esac
ln -s /Applications "$stage/Applications"
cp LICENSE THIRD_PARTY.md "$stage/"
cat > "$stage/Read me.txt" <<EOF
PiNT Flow $version | Apple Silicon

Requires macOS $minimum or later.
Drag PiNT Flow to Applications and eject the disk image.
$signing

PiNT Flow TCP/1 is the default engine. Use Run simulation in Client
for the fixed example. No network performance is measured.

For an IP test, select a LAN interface on the Flow server and enter
its IPv4 address in Desktop, Beacon or Flow. Use a trusted network.
Any reachable client can use the single test slot. macOS may request
Local Network access. For stock peers choose iPerf3 explicitly.
See LICENSE and THIRD_PARTY.md.
EOF
hdiutil create -quiet -srcfolder "$stage" -fs HFS+ -format UDZO \
    -volname "PiNT Flow $version" "$work/package.dmg"
hdiutil verify "$work/package.dmg"
hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$mount" "$work/package.dmg"
attached=true
test "$(readlink "$mount/Applications")" = /Applications
test -s "$mount/$app/Contents/Resources/app.icns"
test -s "$mount/Read me.txt"
cmp LICENSE "$mount/LICENSE"
cmp THIRD_PARTY.md "$mount/THIRD_PARTY.md"
codesign --verify --deep --strict --verbose=1 "$mount/$app"
cmp "dist/$app/Contents/MacOS/PiNT Flow" "$mount/$app/Contents/MacOS/PiNT Flow"
engine="$mount/$app/Contents/Frameworks/engine/iperf3"
test -x "$engine"
test -s "$mount/$app/Contents/Resources/engine/IPERF3-LICENSE.txt"
for name in GPL-3.0 LGPL-3.0 Python PyObjC VERSIONS; do
    test -s "$mount/$app/Contents/Resources/licences/$name.txt"
done
cat "$mount/$app/Contents/Resources/licences/VERSIONS.txt"
# The protected signer must never execute candidate code.
if [ "${1:-}" = --signed ]; then
    cmp "dist/$app/Contents/Frameworks/engine/iperf3" "$engine"
else
    python scripts/check_bundled_engine.py "$engine"
fi
hdiutil detach "$mount"
attached=false
mv "$work/package.dmg" "$image"
shasum -a 256 "$image"
