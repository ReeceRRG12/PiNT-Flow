"""Build the private desktop helper from verified upstream archives, never at runtime."""

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".local" / "engine-cache"
IPERF = "iperf-3.22.2"
IPERF_SHA256 = "b9c1cc6c7e16152e0fff7921bd3a88d9d242c4670edf4df6ef815e89d9b260a4"
# PySide6's QtCore module needs C++ library names that Apple added in this version. The rest of Qt
# would run on 14.4. README.md gives the same version.
MACOS = "15.4"
CYGWIN = "cygwin-3.6.12-1"
MIRROR = "https://mirrors.dotsrc.org/cygwin"
CYGWIN_SHA512 = (
    "c2ceaed3f6fb6c52c30c3fc06fe0ace4b5d9c452dc0a20fd31ffbeb46fd3f98c"
    "dea82136ff2feb6d889cb56731336808925f93b85bd9315f5fd544848a2bc582"
)
SOURCE_SHA512 = (
    "9d70312a931f06d1158e7e913a23fb4aec4bb5fce6c5b55caf274a6d63905248"
    "625beaf1391f2d4518fbf5099523fdab2aa26834651856f4693fbf8862027889"
)


def archive(url, digest):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / url.rsplit("/", 1)[1]
    if not path.exists():
        subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--proto",
                "=https",
                "--retry",
                "3",
                "--connect-timeout",
                "15",
                "--max-time",
                "120",
                "--output",
                str(path),
                url,
            ],
            check=True,
        )
    algorithm = hashlib.sha256 if len(digest) == 64 else hashlib.sha512
    if algorithm(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Unexpected checksum for {path}. Check the upstream archive.")
    return path


def windows_runtime(folder):
    """Ship just the pinned DLL, its notices and the matching source as a release asset."""
    runtime = archive(f"{MIRROR}/x86_64/release/cygwin/{CYGWIN}-x86_64.tar.xz", CYGWIN_SHA512)
    source = archive(f"{MIRROR}/src/release/cygwin/{CYGWIN}-src.tar.xz", SOURCE_SHA512)
    with tarfile.open(runtime) as package:
        for member in (
            "usr/bin/cygwin1.dll",
            "usr/share/doc/Cygwin/CYGWIN_LICENSE",
            "usr/share/doc/Cygwin/COPYING",
        ):
            (folder / Path(member).name).write_bytes(package.extractfile(member).read())
    with tarfile.open(source) as package:
        src = package.extractfile(f"{CYGWIN}.src/newlib-cygwin-3.6.12.tar.bz2")
        with tarfile.open(fileobj=io.BytesIO(src.read())) as upstream:
            for member in ("winsup/COPYING.LIB", "COPYING.NEWLIB"):
                licence = upstream.extractfile(f"newlib-cygwin/{member}")
                (folder / Path(member).name).write_bytes(licence.read())
    return source


def check_target(binary):
    """Stop if a binary is marked for a newer macOS than the one we document."""
    shown = subprocess.check_output(["vtool", "-show-build", binary], text=True)
    found = [tuple(map(int, v.split("."))) for v in re.findall(r"minos ([\d.]+)", shown)]
    if not found or max(found) > tuple(map(int, MACOS.split("."))):
        raise ValueError(f"Expected macOS {MACOS} or earlier as the minimum. {shown}")


def prepare_source(directory, shell="/bin/sh", prefix=""):
    """Use the same verified, UDP-corrected source for CI and both desktop packages."""
    source = archive(f"https://downloads.es.net/pub/iperf/{IPERF}.tar.gz", IPERF_SHA256)
    directory = Path(directory)
    shutil.copyfile(source, directory / source.name)
    subprocess.run([shell, "-ec", prefix + f"tar xzf {source.name}"], cwd=directory, check=True)
    src = directory / IPERF
    api = src / "src" / "iperf_api.c"
    api.write_bytes(udp_interval_fix(api.read_bytes()))
    return src


def udp_interval_fix(source):
    """A concurrent UDP increment must land in this sample or the next one."""
    if hashlib.sha256(source).hexdigest() != (
        "ff390ff870052f1799ce53059d5123846f3ad2c260377316954c6d1f41e48f44"
    ):
        raise ValueError("Review the UDP interval fix against the new iPerf3 source.")
    # In 3.22.2 iperf_stats_callback reads bytes, collects other stats, then
    # clears the interval. A datagram received in between disappears from the
    # samples. Use the same atomic snapshots for reporting and the rate limit.
    start = source.index(b"\ttemp.bytes_transferred = sp->sender ?")
    end = source.index(b"\tirp = TAILQ_LAST", start)
    reset = source.index(b"        rp->bytes_sent_this_interval =", end)
    return (
        source[:start]
        + b"""        if (test->protocol->id == Pudp) {
#ifndef HAVE_STDATOMIC_H
#error PiNT Flow requires C11 atomics for UDP interval accounting
#endif
            iperf_size_t sent = atomic_exchange(&rp->bytes_sent_this_interval, 0);
            iperf_size_t received = atomic_exchange(&rp->bytes_received_this_interval, 0);
            temp.bytes_transferred = sp->sender ? sent : received;
            total_interval_bytes_transferred += sent + received;
        } else {
"""
        + source[start:end]
        + b"        }\n"
        + source[end:reset]
        + b"        if (test->protocol->id != Pudp)\n    "
        + source[reset:]
    )


def build():
    folder = ROOT / "build" / "engine"
    folder.mkdir(parents=True, exist_ok=True)
    windows = sys.platform == "win32"
    binary = "iperf3.exe" if windows else "iperf3"
    shell = "/bin/sh"
    prefix = ""
    if windows:
        shell = str(Path(os.environ["CYGWIN_ROOT"]) / "bin" / "bash.exe")
        prefix = "export PATH=/usr/bin:/bin CFLAGS='-O2 -DNOCRYPT' LDFLAGS=-static-libgcc; "
        windows_runtime(folder)
    # Autotools needs a directory without spaces. Keep the original archive untouched.
    with tempfile.TemporaryDirectory() as tmp:
        src = prepare_source(tmp, shell, prefix)
        subprocess.run(
            [
                shell,
                "-ec",
                prefix + f"cd {IPERF}; "
                "./configure --disable-shared --without-openssl; "
                f"make -C src -j2 {binary}",
            ],
            cwd=tmp,
            # Without this, the compiler only targets the build machine's own macOS.
            env=os.environ | {"MACOSX_DEPLOYMENT_TARGET": MACOS},
            check=True,
        )
        shutil.copy2(src / "LICENSE", folder / "IPERF3-LICENSE.txt")
        shutil.copy2(src / "src" / binary, folder / binary)
    engine = folder / binary
    if not windows:
        subprocess.run(["lipo", engine, "-verify_arch", "arm64"], check=True)
        check_target(engine)
        linked = subprocess.check_output(["otool", "-L", engine], text=True)
        for library in linked.splitlines()[1:]:
            if not library.strip().startswith(("/usr/lib/", "/System/Library/")):
                raise ValueError(f"Unexpected iPerf3 dependency: {library}")
    version = subprocess.check_output([engine, "--version"], text=True, timeout=10)
    if version.splitlines()[0].split()[:2] != ["iperf", IPERF.removeprefix("iperf-")]:
        raise ValueError(f"Unexpected iPerf3 version: {version}")
    print(version)
    return engine
