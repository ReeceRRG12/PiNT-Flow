import os
import socket
import sys
import threading
import time

import pytest

from flow.engine import discover
from flow.model import Plan
from flow.process import Managed
from flow.runner import run
from flow.server import Server


@pytest.fixture
def engine():
    path = os.environ.get("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE to an absolute trusted iPerf3 path")
    return discover(path)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_missing_wrong(tmp_path, monkeypatch):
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


def test_process():
    lines = []
    p = Managed(
        [
            sys.executable,
            "-c",
            "import sys,time;print('ab',flush=True,end='');time.sleep(0.03);print('cd');print('err',file=sys.stderr)",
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
