#!/bin/sh
# Package an existing arm64 app without changing the sealed bundle.
set -eu
cd "$(dirname "$0")/.."
app='PiNT Flow.app'
version=$(plutil -extract CFBundleShortVersionString raw "dist/$app/Contents/Info.plist")
image="$PWD/dist/PiNT-Flow-$version-macOS-arm64.dmg"
[ ! -e "$image" ] || { echo "Move the existing DMG before rebuilding." >&2; exit 1; }
codesign --verify --deep --strict "dist/$app"
lipo -verify_arch arm64 "dist/$app/Contents/MacOS/PiNT Flow"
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

Flow includes iPerf3. Settings lets you select a trusted alternative or
return to the included copy with Use bundled iPerf3.

For a local check, open Server, keep 127.0.0.1 and Timed, then select
Start server. Once Ready, switch to Client and select Start test. Return to
Server and select Stop server when finished. This tests only the local Mac.

Only use authorised network paths. A stock iPerf3 port is accessible
independently of controller pairing. See LICENSE and THIRD_PARTY.md.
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
