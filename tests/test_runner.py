import errno
import os
import socket
import threading
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock

import pytest

from flow.cancellation import MeasurementStop
from flow.engine import Engine, discover
from flow.model import Plan
from flow.pilot import LOOP, _choose_port
from flow.runner import arguments, run


@pytest.fixture
def live(loopback_server):
    path = os.getenv("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE")
    e = discover(path)
    with loopback_server(e, mode="timed", seconds=40) as n:
        yield e, Plan(port=n, duration=1, rate=5, interval=0.5)


def transfer(plan, engine):
    record = run(plan, engine, threading.Event())
    if record["outcome"] != "completed":
        print(f"Client on port {plan.port}: {record['warnings']}")
        for capture in record["raw"]:
            print(capture["text"][-2048:])
    return record


def test_stop_before_stock_setup():
    # Cancellation precedes the live guard and all engine and path operations.
    closed = Mock()
    cancel = MeasurementStop(closed)
    cancel.set()
    result = run(Plan(), Engine("/unused", "fixture", frozenset()), cancel)
    assert result["outcome"] == "cancelled" and not result["legs"]
    assert cancel.finished and cancel.finish()
    closed.assert_called_once_with(cancel)


def test_plan():
    p = Plan(rate=20, streams=4)
    assert p.per_stream == 5_000_000
    assert replace(p, direction="bidir").load == 40
    for changes in [
        dict(rate=0, protocol="UDP"),
        dict(host="--debug"),
        dict(port=-1),
        dict(streams=False),
        dict(dscp=64),
        dict(rate=float("nan")),
        dict(probe_port=5201, probe="127.0.0.1"),
    ]:
        with pytest.raises(ValueError):
            replace(p, **changes).validate()
    with pytest.raises(ValueError, match="advertise"):
        arguments(p, Engine("/abs", "fixture", frozenset()), p.host)


@pytest.mark.parametrize(
    "code,windows",
    [(errno.EACCES, None), (errno.EADDRINUSE, None), (None, 10013), (None, 10048)],
)
def test_udp_port_selection(code, windows, capsys):
    occupied = OSError(code, "Unavailable")
    if windows:
        occupied.winerror = windows
    ports = iter([51000, 51001])
    held, checked = [], []

    @contextmanager
    def open_socket(type=socket.SOCK_STREAM):
        sock = Mock()
        if type == socket.SOCK_STREAM:
            assert not held
            port = next(ports)
            sock.getsockname.return_value = (LOOP, port)
        else:
            assert type == socket.SOCK_DGRAM and len(held) == 1
            port = held[0].getsockname()[1]
            if port == 51000:
                sock.bind.side_effect = occupied
        held.append(sock)
        try:
            yield sock
        finally:
            if type == socket.SOCK_DGRAM:
                held[0].bind.assert_called_once_with((LOOP, 0))
                sock.bind.assert_called_once_with((LOOP, port))
                checked.append(port)
            assert held.pop() is sock

    assert _choose_port(open_socket) == 51001
    assert checked == [51000, 51001] and not held
    output = capsys.readouterr().out
    assert "51000" in output and "51001" in output


def test_udp_port_exhaustion_and_unexpected_errors():
    udp = Mock()
    udp.bind.side_effect = PermissionError(errno.EACCES, "Denied")

    @contextmanager
    def open_socket(type=socket.SOCK_STREAM):
        if type == socket.SOCK_DGRAM:
            yield udp
        else:
            tcp = Mock()
            tcp.getsockname.return_value = (LOOP, 51000)
            yield tcp

    with pytest.raises(RuntimeError, match="TCP and UDP"):
        _choose_port(open_socket)
    assert udp.bind.call_count == 12
    udp.reset_mock()
    udp.bind.side_effect = OSError(errno.EINVAL, "Unexpected")
    with pytest.raises(OSError, match="Unexpected"):
        _choose_port(open_socket)
    udp.bind.assert_called_once()


@pytest.mark.parametrize(
    "direction,protocol,final",
    [
        ("sequential", "TCP", False),
        ("bidir", "TCP", False),
        ("upload", "UDP", False),
        ("download", "UDP", True),
    ],
)
def test_traffic(live, direction, protocol, final):
    e, p = live
    if final:
        e = replace(e, flags=e.flags - {"--json-stream"})
    # iPerf3 on Windows can only serve one UDP stream at a time.
    streams = 1 if protocol == "UDP" and os.name == "nt" else 2
    p = replace(p, direction=direction, protocol=protocol, streams=streams)
    r = transfer(p, e)
    print(direction, protocol, r["summaries"], r["warnings"])
    assert r["outcome"] == "completed", r["warnings"]
    assert len(r["summaries"]) == (2 if direction in ("sequential", "bidir") else 1)
    assert all(s["mbps"] > 0 for s in r["summaries"])
    assert r["intervals"] and r["raw"][0]["format"] == ("json" if final else "ndjson")


@pytest.mark.skipif(os.name != "nt", reason="Only iPerf3 on Windows has this limit")
@pytest.mark.parametrize("changes", [dict(streams=2), dict(direction="bidir")])
def test_windows_udp_limit_is_explained(live, changes):
    e, p = live
    p = replace(p, protocol="UDP", duration=10)
    r = transfer(replace(p, **changes), e)
    leg = r["legs"][0]
    # It must not wait for the length of the test as well.
    assert r["outcome"] == "invalid" and leg["end"] - leg["start"] < 12, r["warnings"]
    assert any("one UDP stream at a time" in w for w in r["warnings"]), r["warnings"]
    # The same server must then take the test that Flow suggests instead.
    r = transfer(replace(p, duration=1, direction="sequential"), e)
    assert r["outcome"] == "completed" and len(r["summaries"]) == 2, r["warnings"]


def test_probed(live):
    e, p = live
    r = run(replace(p, warmup=1, idle=1, recovery=1, probe="127.0.0.1"), e, threading.Event())
    print(r.get("latency", {}).get("stats"), r["warnings"])
    assert r["outcome"] == "completed" and r["latency"]["samples"]
    assert r["summaries"][0]["seconds"] < 1.5


@pytest.mark.parametrize(
    "target", ["setup", "idle", "warm-up", "measured", "recovery", "finalising", "cooldown"]
)
def test_stop(live, target):
    e, p = live
    cancel = threading.Event()
    if target == "setup":
        cancel.set()

    def action(event, item):
        if event == "phase" and item["name"] == target:
            cancel.set()

    r = run(
        replace(
            p,
            repetitions=2,
            idle=int(target == "idle"),
            warmup=int(target == "warm-up"),
            recovery=int(target == "recovery"),
        ),
        e,
        cancel,
        action,
    )
    assert r["outcome"] == "cancelled", r["warnings"]
