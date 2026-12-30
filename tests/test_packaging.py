"""What each package must contain and support, checked without building one."""

import hashlib
import re
import subprocess
from pathlib import Path

import pytest

from flow.brand import VERSION

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def builder(monkeypatch):
    pytest.importorskip("PyInstaller")
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import build_desktop

    return build_desktop


@pytest.mark.parametrize(
    "name,digest",
    [
        ("GPL", "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
        ("LGPL", "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768"),
    ],
)
def test_gnu_licence_texts_are_complete(name, digest):
    text = (ROOT / "licences" / f"{name}-3.0.txt").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(text).hexdigest() == digest


@pytest.mark.parametrize("system", ["darwin", "win32"])
def test_packages_carry_licences_and_real_versions(builder, monkeypatch, tmp_path, system):
    if system != builder.sys.platform:
        # Python keeps its own licence elsewhere, and PyObjC is only installed on a Mac.
        monkeypatch.setattr(builder.sys, "platform", system)
        monkeypatch.setattr(builder.sys, "base_prefix", str(tmp_path))
        monkeypatch.setattr(builder.sysconfig, "get_path", lambda _: str(tmp_path))
        monkeypatch.setattr(builder, "version", lambda name: "1.2.3")
        (tmp_path / "LICENSE.txt").write_text("PYTHON SOFTWARE FOUNDATION LICENSE")
    folder = builder.notices(tmp_path / "licences")
    files = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in folder.iterdir()}
    mac = system == "darwin"
    assert ("PyObjC.txt" in files) == mac
    assert files.keys() >= {"GPL-3.0.txt", "LGPL-3.0.txt", "Python.txt", "VERSIONS.txt"}
    assert "PYTHON SOFTWARE FOUNDATION LICENSE" in files["Python.txt"]
    listed = files["VERSIONS.txt"]
    assert f"PiNT Flow {VERSION}\n" in listed and "\niPerf3 3." in listed
    # Each of these has its own copy.
    for owner in ("Python", "cryptography"):
        assert re.search(rf"\nOpenSSL \d+\.\d+\.\d+.* \(in {owner}\)\n", listed)
    assert ("pyobjc-core" in listed) == mac and ("\nCygwin 3." in listed) != mac
    for part in ("PySide6-Essentials", "shiboken6", "cryptography", "PyInstaller"):
        assert f"\n{part} {builder.version(part)}\n" in listed
    # A second build must not keep anything from the last one.
    (folder / "old.txt").touch()
    assert not (builder.notices(folder) / "old.txt").exists()


def test_notices_leave_versions_to_each_package():
    text = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
    # This notice also ships in the Linux archive without the desktop build tree.
    assert (
        f"](https://github.com/ReeceRRG12/PiNT-Flow/blob/v{VERSION}/scripts/build_iperf.py)"
        in text
    )
    assert "](scripts/build_iperf.py)" not in text
    table = text[text.index("## Desktop packages") : text.index("## Included desktop")]
    assert not re.search(r"\d+\.\d+\.\d+", table)
    for file in (ROOT / "licences").iterdir():
        assert f"`licences/{file.name}`" in table
    build = (ROOT / "scripts/build_desktop.py").read_text(encoding="utf-8")
    assert 'str(notices(ROOT / "build" / "licences")) + ":licences"' in build


def test_mac_build_and_guide_agree_on_the_oldest_system(builder, monkeypatch):
    mac = builder.build_iperf
    assert f"macOS {mac.MACOS} or later" in (ROOT / "README.md").read_text(encoding="utf-8")
    build = (ROOT / "scripts/build_desktop.py").read_text(encoding="utf-8")
    assert 'info["LSMinimumSystemVersion"] = build_iperf.MACOS' in build
    shown = "      cmd LC_BUILD_VERSION\n    minos {}\n      sdk 27.3\n"
    for found in ("14.4", mac.MACOS):
        monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: shown.format(found))
        mac.check_target("iperf3")
    # A Mac app holds both kinds of processor code in some files, each with its own minimum.
    for found in (shown.format("26.0"), shown.format("14.4") + shown.format("26.0"), "none"):
        monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: found)
        with pytest.raises(ValueError, match="or earlier"):
            mac.check_target("iperf3")


def test_windows_build_tools_come_from_a_version_that_stays_the_same():
    script = (ROOT / "scripts/setup_cygwin.ps1").read_text(encoding="utf-8")
    # Cygwin replaces setup-x86_64.exe with each release, and the checksum then fails.
    assert re.search(r" https://cygwin\.com/setup/setup-\d+\.\d+\.x86_64\.exe\n", script)
    assert re.search(r"Hash -ne '[0-9a-f]{64}'", script)


def test_sample_service_waits_for_its_address_and_tries_again():
    unit = (ROOT / "packaging/flow.service").read_text().split("[")
    settings = {part.split("]")[0]: part.splitlines() for part in unit}
    assert {"Wants=network-online.target", "After=network-online.target"} <= set(
        settings["Unit"]
    )
    assert {"Restart=on-failure", "RestartSec=5"} <= set(settings["Service"])


@pytest.mark.parametrize("name", ["draft-packages", "full-suite", "macos"])
def test_hosted_checks_run_for_this_version(name):
    workflow = (ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
    assert f"'release/{VERSION}'" in workflow


def test_udp_counter_fix_refuses_unreviewed_source(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import build_iperf

    with pytest.raises(ValueError, match="Review the UDP interval fix"):
        build_iperf.udp_interval_fix(b"unreviewed upstream revision")
