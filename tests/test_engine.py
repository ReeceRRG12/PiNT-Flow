import io
import os
import socket
import sys
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from flow import engine as engines
from flow.engine import discover
from flow.model import Plan
from flow.process import Managed
from flow.runner import arguments, run
from flow.server import Server


@pytest.fixture
def engine(live_io):
    path = os.environ.get("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE to an absolute trusted iPerf3 path")
    return discover(path)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize(
    ("platform", "name"), [("darwin", "iperf3"), ("win32", "iperf3.exe"), ("linux", None)]
)
def test_bundled_location(tmp_path, monkeypatch, platform, name):
    runtime = SimpleNamespace(platform=platform, frozen=False, _MEIPASS=str(tmp_path))
    monkeypatch.setattr(engines, "sys", runtime)
    assert engines.bundled_path() is None
    runtime.frozen = True
    expected = tmp_path / "engine" / name if name else None
    assert engines.bundled_path() == expected


def test_bundled_discovery(tmp_path, monkeypatch):
    root = tmp_path / "PiNT Flow" / "_internal"
    binary = root / "engine" / "iperf3.exe"
    binary.parent.mkdir(parents=True)
    custom = tmp_path / "iperf3.exe"
    custom.touch(mode=0o700)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(
        engines, "sys", SimpleNamespace(platform="win32", frozen=True, _MEIPASS=str(root))
    )
    calls = []

    def probe(path, flag, *, cancel):
        assert cancel is None
        calls.append((path, flag))
        return "iperf 3.22.2" if flag == "--version" else "-c -s -p -J -t"

    monkeypatch.setattr(engines, "probe", probe)
    with pytest.raises(ValueError, match="Bundled iPerf3 unavailable"):
        discover()
    assert calls == []
    binary.touch(mode=0o700)
    assert discover().path == str(binary.resolve())
    assert calls == [(str(binary.resolve()), flag) for flag in ("--version", "--help")]
    assert discover(str(custom)).path == str(custom.resolve())
    with pytest.raises(ValueError, match="iPerf3 unavailable"):
        discover(str(tmp_path / "stale.exe"))
    if os.name != "nt":
        binary.unlink()
        binary.symlink_to(custom)
        with pytest.raises(ValueError, match="outside the application"):
            discover()


def test_cancelled_probe_stops_helper_and_skips_next_check(monkeypatch):
    from unittest.mock import Mock

    process = Mock()
    process.poll.return_value = None
    factory = Mock(return_value=process)
    cancel = Mock()
    cancel.is_set.side_effect = (False, True)
    cancel.wait.return_value = True
    monkeypatch.setattr(engines, "Managed", factory)
    for flag in ("--version", "--help"):
        with pytest.raises(ValueError, match="Cancelled"):
            engines.probe("fixture", flag, cancel=cancel)
    process.start.assert_called_once()
    process.stop.assert_called_once()
    factory.assert_called_once_with(["fixture", "--version"])


def test_missing_wrong(tmp_path, monkeypatch, live_io):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        discover("iperf3")
    with pytest.raises(ValueError):
        discover(str(tmp_path / "missing"))
    with pytest.raises(ValueError):
        discover(sys.executable)
    if os.name != "nt":
        file = tmp_path / "iperf"
        file.write_text("#!/bin/sh\necho 'iperf version 2.2'\n")
        file.chmod(0o700)
        with pytest.raises(ValueError, match="iPerf2"):
            discover(str(file))


@pytest.mark.parametrize(
    ("version", "works"),
    [
        ("iperf 3.9 (cJSON 1.7.13)", False),
        ("iperf 3.10.1 (cJSON 1.7.13)", False),
        ("iperf 3.11 (cJSON 1.7.13)", True),
        ("iperf 3.22.2 (cJSON 1.7.19)", True),
    ],
)
def test_two_way_tests_need_named_directions(version, works):
    flags = "-c -s -J -p -t -i -b -R --bidir".split()
    engine = engines.Engine("/usr/bin/iperf3", version, frozenset(flags))
    one_way = replace(Plan(), direction="download", rate=5, bind="", dscp=-1)
    assert "-R" in arguments(one_way, engine, "192.0.2.10")
    if works:
        both = arguments(replace(one_way, direction="bidir"), engine, "192.0.2.10")
        assert "--bidir" in both
    else:
        with pytest.raises(ValueError, match="Use iPerf3 3.11 or later"):
            arguments(replace(one_way, direction="bidir"), engine, "192.0.2.10")


def test_only_an_endless_line_is_refused():
    lines = []
    process = Managed(["fixture"])
    # A managed run ends with the server's whole report on one line.
    report = b"x" * (3 << 20)
    process._read(
        io.BytesIO(b"first\r\n" + report + b"\nlast"), process._out, 16 << 20, lines.append
    )
    assert [len(line) for line in lines] == [5, 3 << 20, 4]
    assert not process.error and not process.truncated
    del lines[:]
    process._read(
        io.BytesIO(b"first\n" + b"x" * 300_000 + b"\nlast"), bytearray(), 200_000, lines.append
    )
    assert lines == ["first"] and process.truncated
    assert process.error == "Oversized engine event"


def test_longest_accepted_test_is_captured_whole(monkeypatch):
    longest = replace(
        Plan(), direction="bidir", duration=600, interval=0.25, streams=16, rate=20
    )
    longest.validate()
    # One connection in one interval, as an iPerf3 before 3.17 sets it out.
    row = b"\t" * 5 + b'"snd_cwnd":\t1234567,\n'
    row *= 13
    rows = 2 * longest.streams * int(longest.duration / longest.interval)
    # The client's own rows come first, then the server's on the last line.
    output = io.BytesIO(row * rows + b"\n" + row.replace(b"\n", b" ") * rows)
    size = len(output.getbuffer())
    assert size > 40 << 20
    child = SimpleNamespace(stdout=output, stderr=io.BytesIO(), wait=lambda _: 0)
    monkeypatch.setattr("flow.process.require_live", lambda: None)
    monkeypatch.setattr("flow.process.subprocess.Popen", lambda *a, **k: child)
    process = Managed(["fixture"]).start()
    process.wait()
    assert not process.truncated and len(process._out) == size


def test_process(live_io):
    lines = []
    p = Managed(
        [
            sys.executable,
            "-c",
            "import sys,time;print('ab',flush=True,end='');time.sleep(0.03);sys.stdout.buffer.write(b'cd\\r\\n');print('err',file=sys.stderr)",
        ],
        lines.append,
    ).start()
    assert p.wait(3) == 0 and lines == ["abcd"] and "err" in p.stderr
    p = Managed([sys.executable, "-c", "import time;time.sleep(10)"])
    p.stop()
    with pytest.raises(RuntimeError):
        p.start()
    p = Managed([sys.executable, "-c", "import time;time.sleep(10)"]).start()
    p.stop()
    assert p.poll() is not None


def test_stock(engine):
    n = port()
    server = Managed([engine.path, "-s", "-B", "127.0.0.1", "-p", str(n)]).start()
    try:
        time.sleep(0.2)
        record = run(Plan(port=n, duration=1), engine, threading.Event())
        assert record["outcome"] == "completed", record["warnings"]
        assert record["summaries"][0]["mbps"] > 0
        print(record["summaries"])
    finally:
        server.stop()
    failed = run(Plan(port=n, duration=1), engine, threading.Event())
    assert failed["outcome"] != "completed" and failed["warnings"]


def test_own(engine):
    n = port()
    server = Server(engine, port=n)
    try:
        server.start()
        cli = Managed(
            [engine.path, "-c", "127.0.0.1", "-p", str(n), "-t", "1", "-b", "5M", "-J"]
        ).start()
        try:
            assert cli.wait(6) == 0
            assert "sum_received" in cli.stdout
        finally:
            cli.stop()
    finally:
        server.stop()
    assert not server.status()["running"]
