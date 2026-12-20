#!/bin/sh
# Package an existing arm64 app without changing the sealed bundle.
set -eu
cd "$(dirname "$0")/.."
app='PiNT Flow.app'
version=$(plutil -extract CFBundleShortVersionString raw "dist/$app/Contents/Info.plist")
image="$PWD/dist/PiNT-Flow-$version-macOS-arm64.dmg"
[ ! -e "$image" ] || { echo "Move the existing DMG before rebuilding." >&2; exit 1; }
codesign --verify --deep --strict "dist/$app"
lipo "dist/$app/Contents/MacOS/PiNT Flow" -verify_arch arm64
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
ditto --noextattr --norsrc "dist/$app" "$stage/$app"
ln -s /Applications "$stage/Applications"
cp LICENSE THIRD_PARTY.md "$stage/"
cat > "$stage/Read me.txt" <<EOF
PiNT Flow $version | Apple Silicon

Drag PiNT Flow to Applications and eject the disk image.
The app is ad hoc signed. It has no Developer ID signature
or notarisation. Follow your organisation's policy if macOS blocks it.

PiNT Flow TCP/1 is the default engine. Use Run simulation in Client
for the fixed example. No network performance is measured.

For native tests use two Flow peers, an explicit IPv4 source and a
private one-use invitation. Only test authorised paths. macOS may
request Local Network access. Check the selected interface first.
For stock peers choose iPerf3 explicitly. The included iPerf3 is
independent of native pairing and does not require an invitation.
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
python scripts/check_bundled_engine.py "$engine"
hdiutil detach "$mount"
attached=false
mv "$work/package.dmg" "$image"
shasum -a 256 "$image"
