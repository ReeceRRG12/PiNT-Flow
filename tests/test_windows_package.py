"""Keep the installer and the desktop runtime compatible with Windows 10."""

import re
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

from flow.brand import VERSION


def test_windows_installer():
    installer = Path(__file__).resolve().parents[1] / "packaging" / "windows.iss"
    settings = dict(re.findall(r"^(\w+)=(.+)$", installer.read_text(), re.MULTILINE))
    # Qt 6.12 supports x64 from Windows 10 version 1809 onwards.
    assert settings["MinVersion"] == "10.0.17763"
    assert settings["ArchitecturesAllowed"] == "x64compatible"
    assert settings["AppVersion"] == VERSION
    fields = VERSION.split(".")
    assert settings["VersionInfoVersion"] == ".".join(fields + ["0"] * (4 - len(fields)))
    assert settings["OutputBaseFilename"] == f"PiNT-Flow-{VERSION}-Windows-x64"


def test_windows_qt_support():
    config = Path(__file__).resolve().parents[1] / "pyproject.toml"
    desktop = tomllib.loads(config.read_text())["project"]["optional-dependencies"]["desktop"]
    qt = [
        req.specifier
        for req in map(Requirement, desktop)
        if req.name == "PySide6-Essentials"
        and (req.marker is None or req.marker.evaluate({"sys_platform": "win32"}))
    ]
    assert qt and all("6.12.0" in spec for spec in qt)
    assert not all("6.13.0" in spec for spec in qt)
    if sys.platform == "win32":
        from PySide6.QtCore import qVersion

        assert (6, 8) <= tuple(map(int, qVersion().split(".")[:2])) <= (6, 12)
