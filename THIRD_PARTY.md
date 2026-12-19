# Local build notices

PiNT Flow is provided under the repository [MIT licence](LICENSE). The original PiNT design informed the palette and layout. This standalone implementation has its own program, mark and assets.

The development build used Python 3.14.4 (PSF), psutil 7.2.2 (BSD-3-Clause), cryptography 50.0.2 (Apache-2.0 or BSD-3-Clause), cffi 2.1.1 (MIT-0), pycparser 3.12 (BSD-3-Clause), PyObjC core 13.1 (MIT), PySide6 Essentials and shiboken6 6.12.0 (LGPL-3.0-only or applicable GPL options), Qt runtime components and PyInstaller 6.22.3 (GPL with bootloader exception). Keep their upstream licence texts and Qt notices with any future distribution and review included Qt components, OpenSSL notices and relinking requirements before packaging for others. The current outputs are local validation builds only.

The separate [ESnet iPerf3 source and licence](https://github.com/esnet/iperf) remain outside the package. The test build used the official 3.22.2 source archive, SHA-256 b9c1cc6c7e16152e0fff7921bd3a88d9d242c4670edf4df6ef815e89d9b260a4, configured with --disable-shared and --without-openssl. Stock iPerf authentication was therefore unavailable. Managed TLS is independent. No external binary is fetched at application startup.
