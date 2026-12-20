import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from flow import latency as l


def test_distribution_and_loss():
    rows = [{"phase": "measured", "rtt_ms": i} for i in range(1, 101)] + [
        {"phase": "idle", "rtt_ms": 1.1},
        {"phase": "idle", "rtt_ms": 1.9},
        {"phase": "idle", "rtt_ms": None, "status": "timeout"},
        {"phase": "idle", "rtt_ms": None, "status": "below_resolution"},
        {"phase": "warm-up", "rtt_ms": 9999},
        {"phase": "recovery", "rtt_ms": None, "status": "timeout"},
    ]
    stats = l.statistics(rows)
    assert stats["idle"]["count"] == 2 and stats["idle"]["attempts"] == 4
    assert stats["idle"]["timeout_rate"] == 25
    assert stats["measured"]["median"] == 50.5 and stats["measured"]["p95"] == 95
    assert stats["measured"]["p99"] == 99 and not stats["measured"]["sparse"]
    assert stats["delta_ms"] == 49 and stats["idle"]["sparse"]
    assert stats["recovery"]["median"] is None
    assert stats["recovery"]["timeout_rate"] == 100
    assert l.statistics([])["delta_ms"] is None
    assert l.statistics([])["idle"]["timeout_rate"] is None


@pytest.mark.parametrize(
    ("reply", "status", "rtt"),
    [
        ("64 bytes: icmp_seq=0 ttl=64 time=0.109 ms", "ok", 0.109),
        ("16 bytes from ::1, icmp_seq=0 hlim=64 time=0.151 ms", "ok", 0.151),
        ("Reply from 127.0.0.1: time<1ms TTL=128", "below_resolution", None),
        ("Reply from 127.0.0.1: time=12ms TTL=128", "ok", 12),
        ("Request timed out.", "timeout", None),
        ("1 packets transmitted, 0 received, 100% packet loss", "timeout", None),
    ],
)
def test_ping_formats(monkeypatch, reply, status, rtt):
    monkeypatch.setattr("flow.safety.OFFLINE_NOTICE", "")
    monkeypatch.setattr(
        l.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=reply, returncode=0)
    )
    assert l._icmp(["stub"]) == (status, rtt)


def test_unavailable_vs_timeout(monkeypatch):
    monkeypatch.setattr("flow.safety.OFFLINE_NOTICE", "")

    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], kw["timeout"])

    monkeypatch.setattr(l.subprocess, "run", timeout)
    assert l._icmp(["stub"]) == ("timeout", None)
    monkeypatch.setattr(
        l.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout="permission denied", returncode=1),
    )
    with pytest.raises(OSError):
        l._icmp(["stub"])


@pytest.mark.parametrize("port", [True, 65536, -1, 1.0, "80"])
def test_invalid_port(port):
    with pytest.raises(ValueError):
        l.Probe("localhost", port=port)


def test_refuses_iperf_alias(monkeypatch):
    monkeypatch.setattr("flow.safety.OFFLINE_NOTICE", "")
    with pytest.raises(ValueError):
        l.Probe("localhost", port=5201)
    monkeypatch.setattr(
        l, "inspect_path", lambda *_: {"source": "127.0.0.1", "destination": "127.0.0.1"}
    )
    monkeypatch.setattr(l, "_tcp", lambda *_: pytest.fail("Probe reached active listener."))
    probe = l.Probe("localhost", port=5201, listener=("::ffff:127.0.0.1", 5201))
    probe.start(time.monotonic(), lambda: "idle", lambda _: None)
    probe._thread.join(1)
    result = probe.stop()
    assert not result["available"] and not result["samples"]
    assert "listener" in result["warnings"][0]


def test_phase_dispatch(monkeypatch):
    monkeypatch.setattr("flow.safety.OFFLINE_NOTICE", "")
    monkeypatch.setattr(
        l, "inspect_path", lambda *_: {"source": "127.0.0.1", "destination": "127.0.0.1"}
    )
    monkeypatch.setattr(l, "_command", lambda *_: ["stub"])
    monkeypatch.setattr(l, "_INTERVAL", 0.01)
    values = iter([("ok", 1.0), ("ok", 12), ("ok", 6.5), ("timeout", None), ("error", None)])
    labels = iter(["idle", "warm-up", "measured", "recovery", "recovery"])
    monkeypatch.setattr(l, "_icmp", lambda _: next(values))
    probe = l.Probe("localhost")
    received = []
    probe.start(time.monotonic(), lambda: next(labels), received.append)
    probe._thread.join(1)
    result = probe.stop()
    assert result["samples"] == received
    assert result["stats"]["delta_ms"] == 5.5
    assert result["stats"]["recovery"]["count"] == 0
    assert result["samples"][1]["interval_s"] > 0
    assert any("Sparse" in warning for warning in result["warnings"])
    with pytest.raises(RuntimeError):
        probe.start(time.monotonic(), lambda: "idle", lambda _: None)


def test_platform_arguments(monkeypatch):
    monkeypatch.setattr(l.sys, "platform", "darwin")
    assert l._command("::1", "::1") == ["/sbin/ping6", "-n", "-c", "1", "-S", "::1", "::1"]
    monkeypatch.setattr(l.sys, "platform", "win32")
    monkeypatch.setattr(l, "_system_dir", lambda: "system")
    with pytest.raises(ValueError, match="IPv6"):
        l._command("127.0.0.1", "127.0.0.1")
    assert "/S" in l._command("::1", "::1")
    monkeypatch.setattr(l.sys, "platform", "linux")
    monkeypatch.setattr(l.Path, "is_file", lambda _: True)
    assert "-I" in l._command("127.0.0.1", "127.0.0.1")


def test_loopback_tcp(live_io):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        try:
            server.bind(("127.0.0.1", 0))
            server.listen()
        except PermissionError:
            pytest.skip("Requires local sockets")
        port = server.getsockname()[1]
        probe = l.Probe("127.0.0.1", port=port, listener=("127.0.0.1", 5201))
        observed = threading.Event()
        probe.start(time.monotonic(), lambda: "idle", lambda _: observed.set())
        try:
            assert observed.wait(4)
        finally:
            record = probe.stop()
        assert record["available"] and record["method"] == "TCP connect"
        assert record["stats"]["idle"]["count"] >= 1
        assert record["destination"] == record["source"] == "127.0.0.1"
        assert not probe._thread.is_alive()


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_system_loopback_echo(host, live_io):
    try:
        l.inspect_path(host, 1)
        cmd = l._command(host, "")
    except (FileNotFoundError, OSError) as exc:
        if isinstance(exc.__cause__, PermissionError) or isinstance(exc, FileNotFoundError):
            pytest.skip("Requires loopback sockets and system ping")
        raise
    status, rtt = l._icmp(cmd)
    assert (status == "ok" and rtt is not None and rtt >= 0) or status == "below_resolution"


def test_echo_during_iperf_loopback(live_io):
    import os

    from flow.engine import discover
    from flow.model import Plan
    from flow.runner import run
    from flow.server import Server

    binary = os.environ.get("FLOW_TEST_ENGINE")
    if not binary:
        pytest.skip("Set FLOW_TEST_ENGINE to opt in to real loopback tests")
    engine = discover(binary)
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    server = Server(engine, port=port, mode="once", seconds=15)
    plan = Plan(port=port, idle=2, warmup=1, duration=2, rate=1, recovery=2, probe="127.0.0.1")
    try:
        server.start()
        record = run(plan, engine, threading.Event())
    finally:
        server.stop()
    assert record["outcome"] == "completed", record["warnings"]
    latency = record["latency"]
    assert (
        latency["method"] == "ICMP"
        and latency["source"] == latency["destination"] == "127.0.0.1"
    )
    assert all(latency["stats"][p]["attempts"] for p in ("idle", "measured", "recovery"))
    if l.sys.platform != "win32":
        assert latency["stats"]["delta_ms"] is not None, latency["warnings"]
    assert not server.status()["running"]
