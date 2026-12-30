"""Keep the installer and the desktop runtime compatible with Windows 10."""

import re
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, Mock
from uuid import uuid4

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


@pytest.mark.parametrize(
    "scenario",
    [
        "clean",
        "probe only",
        "upload survivor",
        "no reverse",
        "wrong direction",
        "survivor",
        "hung driver",
    ],
)
def test_installed_stop_watches_the_transfer_helper(monkeypatch, scenario, tmp_path):
    monkeypatch.setenv("SystemRoot", "fixture")
    driver = MagicMock(returncode=0)
    shell = MagicMock()
    shell.Popen.return_value.__enter__.return_value = driver
    monkeypatch.setattr(installed, "subprocess", shell)
    clock = Mock()
    clock.monotonic.side_effect = [0, 51] if scenario == "hung driver" else range(8)
    monkeypatch.setattr(installed, "time", clock)
    probe = Mock()
    probe.cmdline.side_effect = installed.psutil.AccessDenied(1)

    def helper(*flags):
        child = Mock()
        child.cmdline.return_value = ["iperf3", "-c", "127.0.0.1", "-p", "5201", *flags]
        child.exe.return_value = __file__
        child.is_running.return_value = False
        return child

    first, second = helper(), helper()
    if scenario == "upload survivor":
        # Looking only after the second cancellation would miss this leak.
        first.is_running.side_effect = [True, False]
    reverse = helper() if scenario == "wrong direction" else helper("-R")
    reverse.is_running.return_value = scenario == "survivor"

    # Repeated observations of one process must not count as separate transfers.
    def snapshots():
        yield [probe]
        if scenario != "probe only":
            yield [first]
            yield [first]
        (tmp_path / "upload.stopped").touch()
        yield []
        yield []  # No children at the first cancellation.
        assert (tmp_path / "upload.checked").is_file()
        yield [second]
        if scenario != "no reverse":
            yield [reverse]
        yield []  # No children at the second cancellation.

    polls = 5 if scenario == "no reverse" else 6
    driver.poll.side_effect = [None] * polls + [0, 0]
    app = Mock(pid=10)
    app.children.side_effect = snapshots()
    if scenario == "hung driver":
        with pytest.raises(TimeoutError):
            installed.exercise(app, Path(__file__), tmp_path)
        driver.kill.assert_called_once_with()
    elif scenario == "clean":
        installed.exercise(app, Path(__file__), tmp_path)
        driver.kill.assert_not_called()
    else:
        with pytest.raises(AssertionError, match="Unexpected installed|survived Stop"):
            installed.exercise(app, Path(__file__), tmp_path)
        if scenario == "upload survivor":
            assert not (tmp_path / "upload.checked").exists()


def installed_stop_records():
    """Synthetic History from one interrupted upload and one interrupted download."""
    fixture = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")
    point = fixture["intervals"][0] | dict(end=1, seconds=1, bytes=2_500_000, mbps=20)
    first = fixture | dict(
        app=VERSION,
        source="live",
        engine="fixture",
        config=asdict(installed.PLAN),
        outcome="cancelled",
        legs=[dict(direction="upload")],
        intervals=[point],
        summaries=[],
        raw=[],
    )
    second = first | dict(
        id=str(uuid4()),
        legs=[dict(direction="upload", exit=0), dict(direction="download")],
        summaries=[fixture["summaries"][0] | dict(bytes=25_000_000, mbps=20)],
        intervals=[
            point | dict(end=10, seconds=10, bytes=25_000_000),
            point | dict(direction="download", role="receiver", start=10, end=11),
        ],
    )
    return first, second


def test_installed_stop_requires_one_measured_cancelled_upload(tmp_path):
    store = Store(tmp_path)
    assert installed.history(store.path) == []
    record, _ = installed_stop_records()
    store.save(record)
    (saved,) = installed.history(store.path)
    installed.check_cancelled(saved, "fixture", "upload")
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
            installed.check_cancelled(saved | change, "fixture", "upload")
    assert installed.history(store.path) == [saved]


def test_installed_download_requires_a_new_run_and_retains_only_the_upload(tmp_path):
    store = Store(tmp_path)
    first, second = installed_stop_records()
    point, partial = second["intervals"]
    (summary,) = second["summaries"]
    store.save(first)
    store.save(second)
    rows = installed.history(store.path)
    installed.check_history(rows, "fixture")
    for invalid in (
        rows[:1],
        rows[::-1],
        rows + rows[:1],
        [first, second | dict(id=first["id"])],
    ):
        with pytest.raises(AssertionError):
            installed.check_history(invalid, "fixture")
    for change in (
        dict(outcome="completed"),
        dict(legs=first["legs"]),
        dict(legs=[second["legs"][0] | dict(exit=1), second["legs"][1]]),
        dict(legs=second["legs"] + [dict(direction="download")]),
        dict(intervals=[point]),
        dict(intervals=[point, partial | dict(omitted=True)]),
        dict(intervals=[point, partial | dict(bytes=0)]),
        dict(intervals=[point, partial | dict(role="sender")]),
        dict(summaries=[]),
        dict(summaries=[summary | dict(role="sender")]),
        dict(summaries=[summary | dict(bytes=0)]),
        dict(summaries=[summary | dict(direction="download")]),
        dict(summaries=[summary, summary | dict(direction="download")]),
    ):
        with pytest.raises(AssertionError):
            installed.check_history([first, second | change], "fixture")
    assert installed.history(store.path) == rows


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
