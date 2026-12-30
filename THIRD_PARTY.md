# PiNT Flow third-party notices

PiNT Flow is provided under the repository [MIT licence](LICENSE). The original PiNT design informed the palette and layout. This standalone implementation has its own program, mark and assets.

The desktop update checks, verified download handling and tests adapt code from [PiNT Terminal](https://github.com/ReeceRRG12/PiNT-Terminal/tree/8ce2eb60d6d815c0ff7b2ec614a6ce37037e206d), copyright (c) 2026 ReeceRRG12, under the same MIT licence.

## Desktop packages

The Windows and Mac packages include the components below. Look in `_internal` on Windows or `Contents/Resources` inside the Mac app. The `licences` folder there holds the texts named in this table and `VERSIONS.txt`, which lists the exact versions in that package. Each other component has its licence in its own `.dist-info` folder.

| Component | Licence | Text |
| --- | --- | --- |
| Python | PSF | `licences/Python.txt` |
| Qt, PySide6 Essentials and shiboken6 | LGPL-3.0-only or applicable GPL options | `licences/LGPL-3.0.txt` and `licences/GPL-3.0.txt` |
| PyObjC core, on macOS | MIT | `licences/PyObjC.txt` |
| cryptography | Apache-2.0 or BSD-3-Clause | `.dist-info` |
| OpenSSL | Apache-2.0 | `LICENSE.APACHE` in the cryptography folder |
| cffi | MIT-0 | `.dist-info` |
| psutil | BSD-3-Clause | `.dist-info` |
| zeroconf | LGPL-2.1-or-later | `.dist-info` |
| ifaddr | MIT | `.dist-info` |
| PyInstaller bootloader | GPL with bootloader exception | The exception covers bundled apps |

Qt and PySide6 are unmodified and stay in separate library files, so you can replace them with your own builds. On macOS, sign the app again afterwards. Their source is on the [Qt](https://download.qt.io/archive/qt/) and [Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/) download pages. Qt lists [the other code it contains](https://doc.qt.io/qt-6/licenses-used-in-qt.html).

## Local network discovery

PiNT Flow uses [python-zeroconf](https://github.com/python-zeroconf/python-zeroconf) (LGPL-2.1-or-later) and [ifaddr](https://github.com/pydron/ifaddr) (MIT) to advertise a running native server.

## Included desktop measurement engine

The Windows x64 and Apple Silicon desktop packages include [ESnet iPerf3 3.22.2](https://downloads.es.net/pub/iperf/iperf-3.22.2.tar.gz) as a separate executable. The [published SHA-256](https://software.es.net/iperf/news.html) is `b9c1cc6c7e16152e0fff7921bd3a88d9d242c4670edf4df6ef815e89d9b260a4`. Flow verifies that archive and applies a [UDP interval accounting fix](https://github.com/ReeceRRG12/PiNT-Flow/blob/v0.7.6/scripts/build_iperf.py) to its temporary build copy. It reads and clears each UDP byte counter in one atomic operation. The archive stays unchanged. The build uses `--disable-shared --without-openssl`. Stock iPerf authentication is unavailable in the included executable. Flow’s managed TLS is independent. The installed `IPERF3-LICENSE.txt` includes upstream copyright, conditions, disclaimers and component notices. Find it in `_internal/engine` on Windows or `Contents/Resources/engine` inside the Mac app.

## Windows runtime

The Windows helper uses an unmodified, dynamically loaded Cygwin 3.6.12-1 x64 runtime distributed under [LGPL v3 or later with the Cygwin linking exception](https://cygwin.com/licensing.html). Its `cygwin1.dll`, `CYGWIN_LICENSE`, `COPYING`, `COPYING.LIB` and `COPYING.NEWLIB` are together in `_internal/engine`. No system Cygwin installation is needed. The [corresponding source and build recipe](https://github.com/ReeceRRG12/PiNT-Flow/releases/download/v0.7.6/cygwin-3.6.12-1-src.tar.xz) are available at no charge alongside the installer. The archive contains the Cygport recipe and the upstream Newlib/Cygwin source. To rebuild, extract the archive and run `cygport cygwin.cygport all` in the resulting directory with the necessary Cygwin development packages. See `scripts/build_iperf.py` for the exact runtime and source hashes.

Linux host archives and Python wheels do not contain iPerf3 or the Cygwin runtime. No application downloads an executable at startup.
