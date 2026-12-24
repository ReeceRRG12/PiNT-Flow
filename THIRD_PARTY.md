# PiNT Flow third-party notices

PiNT Flow is provided under the repository [MIT licence](LICENSE). The original PiNT design informed the palette and layout. This standalone implementation has its own program, mark and assets.

The desktop update checks, verified download handling and tests adapt code from [PiNT Terminal](https://github.com/ReeceRRG12/PiNT-Terminal/tree/8ce2eb60d6d815c0ff7b2ec614a6ce37037e206d), copyright (c) 2026 ReeceRRG12, under the same MIT licence.

The development build used Python 3.14.4 (PSF), psutil 7.2.2 (BSD-3-Clause), cryptography 50.0.2 (Apache-2.0 or BSD-3-Clause), cffi 2.1.1 (MIT-0), pycparser 3.12 (BSD-3-Clause), PyObjC core 13.1 (MIT), PySide6 Essentials and shiboken6 6.12.0 (LGPL-3.0-only or applicable GPL options), Qt runtime components and PyInstaller 6.22.3 (GPL with bootloader exception).

## Local network discovery

PiNT Flow uses [python-zeroconf](https://github.com/python-zeroconf/python-zeroconf) (LGPL-2.1-or-later) and [ifaddr](https://github.com/pydron/ifaddr) (MIT) to advertise a running native server. The development environment uses zeroconf 0.154.1 and ifaddr 0.2.0. The desktop build copies their licences with each package’s `.dist-info` directory under `_internal` on Windows or `Contents/Resources` on macOS.

## Included desktop measurement engine

The Windows x64 and Apple Silicon desktop packages include [ESnet iPerf3 3.22.2](https://downloads.es.net/pub/iperf/iperf-3.22.2.tar.gz) as a separate executable. The [published SHA-256](https://software.es.net/iperf/news.html) is `b9c1cc6c7e16152e0fff7921bd3a88d9d242c4670edf4df6ef815e89d9b260a4`. The build uses the unmodified source with `--disable-shared --without-openssl`. Stock iPerf authentication is unavailable in the included executable. Flow’s managed TLS is independent. The installed `IPERF3-LICENSE.txt` includes upstream copyright, conditions, disclaimers and component notices. Find it in `_internal/engine` on Windows or `Contents/Resources/engine` inside the Mac app.

## Windows runtime

The Windows helper uses an unmodified, dynamically loaded Cygwin 3.6.12-1 x64 runtime distributed under [LGPL v3 or later with the Cygwin linking exception](https://cygwin.com/licensing.html). Its `cygwin1.dll`, `CYGWIN_LICENSE`, `COPYING`, `COPYING.LIB` and `COPYING.NEWLIB` are together in `_internal/engine`. No system Cygwin installation is needed. The [corresponding source and build recipe](https://github.com/ReeceRRG12/PiNT-Flow/releases/download/v0.6.3/cygwin-3.6.12-1-src.tar.xz) are available at no charge alongside the installer. The archive contains the Cygport recipe and the upstream Newlib/Cygwin source. To rebuild, extract the archive and run `cygport cygwin.cygport all` in the resulting directory with the necessary Cygwin development packages. See `scripts/build_iperf.py` for the exact runtime and source hashes.

Linux host archives and Python wheels do not contain iPerf3 or the Cygwin runtime. No application downloads an executable at startup.
