"""Keep the installer and the desktop runtime compatible with Windows 10."""

import re
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
from packaging.requirements import Requirement

from flow.brand import VERSION
from flow.exchange import load
from flow.storage import Store
from scripts import check_windows_stop as installed


def test_installed_stop_requires_a_hosted_runner(monkeypatch):
    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    with pytest.raises(SystemExit, match="GitHub-hosted Windows"):
        installed.check(None, None)


@pytest.mark.parametrize("scenario", ["clean", "probe only", "survivor", "hung driver"])
def test_installed_stop_watches_the_transfer_helper(monkeypatch, scenario):
    monkeypatch.setenv("SystemRoot", "fixture")
    driver = MagicMock(returncode=0)
    driver.poll.side_effect = [None, None] if scenario == "hung driver" else [None, 0, 0]
    shell = MagicMock()
    shell.Popen.return_value.__enter__.return_value = driver
    monkeypatch.setattr(installed, "subprocess", shell)
    clock = Mock()
    clock.monotonic.side_effect = [0, 36 if scenario == "hung driver" else 1]
    monkeypatch.setattr(installed, "time", clock)
    probe = Mock()
    probe.cmdline.side_effect = installed.psutil.AccessDenied(1)
    client = Mock()
    client.cmdline.return_value = ["iperf3", "-c", "127.0.0.1", "-p", "5201"]
    client.exe.return_value = __file__
    client.is_running.return_value = scenario == "survivor"
    app = Mock(pid=10)
    app.children.side_effect = [[probe] if scenario == "probe only" else [probe, client], []]
    if scenario == "hung driver":
        with pytest.raises(TimeoutError):
            installed.exercise(app, Path(__file__))
        driver.kill.assert_called_once_with()
    elif scenario == "clean":
        installed.exercise(app, Path(__file__))
        driver.kill.assert_not_called()
    else:
        with pytest.raises(AssertionError, match="Expected one|survived Stop"):
            installed.exercise(app, Path(__file__))


def test_installed_stop_requires_one_measured_cancelled_upload(tmp_path):
    store = Store(tmp_path)
    assert installed.history(store.path) == []
    record = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")
    record.update(
        app=VERSION,
        source="live",
        engine="fixture",
        config=asdict(installed.PLAN),
        legs=[dict(direction="upload")],
        outcome="cancelled",
        summaries=[],
    )
    store.save(record)
    (saved,) = installed.history(store.path)
    installed.check_cancelled([saved], "fixture")
    point = saved["intervals"][0]
    for change in (
        dict(outcome="completed"),
        dict(source="simulated"),
        dict(engine="other"),
        dict(config=saved["config"] | dict(host="192.0.2.1")),
        dict(summaries=[point]),
        dict(legs=saved["legs"] + [dict(direction="download")]),
        dict(intervals=[]),
        dict(intervals=[point | dict(bytes=0)]),
        dict(intervals=[point | dict(omitted=True)]),
        dict(intervals=[point | dict(direction="download")]),
    ):
        with pytest.raises(AssertionError):
            installed.check_cancelled([saved | change], "fixture")
    with pytest.raises(ValueError):
        installed.check_cancelled([saved, saved], "fixture")
    assert installed.history(store.path) == [saved]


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
