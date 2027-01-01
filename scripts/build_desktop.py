"""Build the native desktop application using the active virtual environment."""

import os
import platform
import plistlib
import shutil
import ssl
import subprocess
import sys
import sysconfig
from importlib.metadata import version
from pathlib import Path

import build_iperf
from cryptography.hazmat.backends.openssl.backend import backend as openssl

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
from flow.brand import NAME, VERSION  # noqa: E402


def app_icon():
    """Render the same local mark as the desktop sidebar, at native icon sizes."""
    from PySide6.QtWidgets import QApplication

    from flow.widgets import mark

    app = QApplication(["icon", "-platform", "offscreen"])
    base = ROOT / "build" / "app"
    if sys.platform == "darwin":
        folder = base.with_suffix(".iconset")
        folder.mkdir(exist_ok=True)
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                name = f"icon_{size}x{size}" + ("@2x" if scale == 2 else "") + ".png"
                if not mark(size * scale).save(str(folder / name)):
                    raise RuntimeError("Cannot render app icon")
        dest = base.with_suffix(".icns")
        subprocess.run(
            ["/usr/bin/iconutil", "-c", "icns", str(folder), "-o", str(dest)], check=True
        )
    else:
        dest = base.with_suffix(".ico")
        if not mark(256).save(str(dest), "ICO"):
            raise RuntimeError("Cannot render Windows icon")
    app.quit()
    return str(dest)


def notices(folder):
    """Gather the licence texts and exact versions of what goes into this package."""
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(ROOT / "licences", folder)
    parts = "PySide6-Essentials shiboken6 cryptography cffi psutil zeroconf ifaddr".split()
    lines = [
        f"{NAME} {VERSION}",
        f"Python {platform.python_version()}",
        f"{ssl.OPENSSL_VERSION} (in Python)",
        f"{openssl.openssl_version_text()} (in cryptography)",
        build_iperf.IPERF.replace("iperf-", "iPerf3 ") + " (Flow UDP interval fix)",
    ]
    if sys.platform == "darwin":
        python = Path(sysconfig.get_path("stdlib"))
        parts.append("pyobjc-core")
    else:
        python = Path(sys.base_prefix)
        lines.append(build_iperf.CYGWIN.replace("cygwin-", "Cygwin "))
        (folder / "PyObjC.txt").unlink()
    shutil.copyfile(python / "LICENSE.txt", folder / "Python.txt")
    lines += [f"{part} {version(part)}" for part in [*parts, "PyInstaller"]]
    (folder / "VERSIONS.txt").write_text("\n".join(lines) + "\n")
    return folder


if __name__ == "__main__":
    if (sys.platform, platform.machine().lower()) not in {
        ("darwin", "arm64"),
        ("win32", "amd64"),
    }:
        raise SystemExit("Use Apple Silicon macOS or Windows x64 for this native build")
    os.environ.setdefault("PYINSTALLER_CONFIG_DIR", str(ROOT / ".local" / "pyinstaller"))
    import PyInstaller.__main__

    Path("build").mkdir(exist_ok=True)
    helper = build_iperf.build()
    flags = [
        "--windowed",
        "--icon",
        app_icon(),
        "--add-data",
        str(ROOT / "LICENSE") + ":.",
        "--add-data",
        str(ROOT / "THIRD_PARTY.md") + ":.",
        "--add-data",
        str(notices(ROOT / "build" / "licences")) + ":licences",
        "--add-data",
        str(ROOT / "flow" / "av" / "v1") + ":flow/av/v1",
        "--onedir",
        "--name",
        NAME,
        "--specpath",
        "build",
        "--log-level",
        "WARN",
        "--copy-metadata",
        "psutil",
        "--copy-metadata",
        "cryptography",
        "--copy-metadata",
        "cffi",
        # Compiled zeroconf modules import peers that static analysis can miss.
        "--collect-submodules",
        "zeroconf",
        "--hidden-import",
        "ifaddr",
        "--copy-metadata",
        "zeroconf",
        "--copy-metadata",
        "ifaddr",
        "--copy-metadata",
        "PySide6-Essentials",
        "--copy-metadata",
        "shiboken6",
    ]
    # Windows needs a private, unmodified DLL beside the EXE. On macOS
    # PyInstaller signs the helper as native code inside Contents/Frameworks.
    if sys.platform == "win32":
        for name in (
            "iperf3.exe",
            "cygwin1.dll",
            "CYGWIN_LICENSE",
            "COPYING",
            "COPYING.LIB",
            "COPYING.NEWLIB",
            "IPERF3-LICENSE.txt",
        ):
            flags += ["--add-data", str(helper.parent / name) + ":engine"]
    else:
        flags += [
            "--add-binary",
            str(helper) + ":engine",
            "--add-data",
            str(helper.parent / "IPERF3-LICENSE.txt") + ":engine",
            "--osx-bundle-identifier",
            "com.pinetworktools.measurements",
            "--hidden-import",
            "objc",
        ]
    PyInstaller.__main__.run([*flags, str(ROOT / "run.py")])
    if sys.platform == "darwin":
        from flow.discovery import SERVICE_TYPE

        # PyInstaller's generated bundle defaults to 0.0.0. Set the Finder version
        # and renew the ad hoc signature before creating the disk image.
        bundle = ROOT / "dist" / f"{NAME}.app"
        plist = bundle / "Contents" / "Info.plist"
        info = plistlib.loads(plist.read_bytes())
        info["CFBundleShortVersionString"] = VERSION
        info["CFBundleVersion"] = VERSION
        qt = bundle / "Contents/Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore"
        build_iperf.check_target(qt)
        info["LSMinimumSystemVersion"] = build_iperf.MACOS
        info["NSBonjourServices"] = [SERVICE_TYPE.removesuffix(".local.")]
        info["NSLocalNetworkUsageDescription"] = (
            "PiNT Flow connects to the test peer you select and advertises your server "
            "on the local network while it waits for a test."
        )
        plist.write_bytes(plistlib.dumps(info))
        subprocess.run(["codesign", "--force", "--sign", "-", bundle], check=True)
