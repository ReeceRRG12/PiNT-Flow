import os
import socket
import threading
from dataclasses import replace

import pytest

from flow.engine import Engine, discover
from flow.model import Plan
from flow.runner import arguments, run
from flow.server import Server


@pytest.fixture
def live(live_io):
    path = os.getenv("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE")
    e = discover(path)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        n = sock.getsockname()[1]
    server = Server(e, port=n, mode="timed", seconds=40)
    try:
        server.start()
        yield e, Plan(port=n, duration=1, rate=5, interval=0.5)
    finally:
        server.stop()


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
    r = run(p, e, threading.Event())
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
    r = run(replace(p, **changes), e, threading.Event())
    leg = r["legs"][0]
    # It must not wait for the length of the test as well.
    assert r["outcome"] == "invalid" and leg["end"] - leg["start"] < 12, r["warnings"]
    assert any("one UDP stream at a time" in w for w in r["warnings"]), r["warnings"]
    # The same server must then take the test that Flow suggests instead.
    r = run(replace(p, duration=1, direction="sequential"), e, threading.Event())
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
