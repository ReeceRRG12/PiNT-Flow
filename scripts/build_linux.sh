#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
case "$(uname -sm)" in
  "Linux x86_64"|"Linux aarch64") ;;
  *) echo "Use a native 64-bit Linux host" >&2; exit 1 ;;
esac
python3 -m pip wheel --no-build-isolation --no-deps --no-index --wheel-dir dist .
python3 -m flow.cli --json version
