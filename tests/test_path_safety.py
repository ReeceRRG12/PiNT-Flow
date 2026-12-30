"""Synthetic adapters, sockets and stock output only. No engine or network required."""

import json
import platform
import socket
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from flow import exchange, latency, network, process, runner, safety
from flow.engine import Engine
from flow.model import Plan
from flow.storage import Store

WIFI = "192.0.2.50"
WIRED = "192.0.2.49"
PEER = "192.0.2.51"
LOCAL = "127.0.0.1"
ENGINE = Engine(
    "fake",
    "fixture",
    frozenset({"-c", "-p", "-t", "-i", "-B", "-b", "--bind-dev", "--json-stream"}),
)


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected live operation")


@pytest.fixture(autouse=True)
def adapters(monkeypatch):
    def row(ip):
        return SimpleNamespace(family=socket.AF_INET, address=ip, netmask="255.255.255.0")

    rows = {"lo0": [row(LOCAL)], "en0": [row(WIFI)], "en17": [row(WIRED)]}
    stats = {k: SimpleNamespace(isup=True, mtu=1500, speed=0) for k in rows}
    monkeypatch.setattr(network.psutil, "net_if_addrs", lambda: rows)
    monkeypatch.setattr(network.psutil, "net_if_stats", lambda: stats)
    monkeypatch.setattr(network, "_index", lambda device: 3)
    monkeypatch.setattr(network, "_output", forbidden)
    monkeypatch.setattr(network, "_mac_wifi", forbidden)
    monkeypatch.setattr(platform, "platform", lambda: "Fixture")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(latency.subprocess, "run", forbidden)
    monkeypatch.setattr(runner, "Managed", forbidden)
    return rows, stats


def test_native_preview_is_local_only():
    path = network.native_path(PEER, 5202, WIFI)
    assert path["source"] == WIFI and path["interface"] == "en0"
    assert path["destination"] == PEER and path["candidates"] == [PEER]
    assert network.native_path(LOCAL, 5202, LOCAL)["kind"] == "Loopback"
    sock = Mock()
    network.bind_device(sock, "lo0", LOCAL)
    sock.setsockopt.assert_not_called()


@pytest.mark.parametrize(
    "destination,source",
    [
        ("host.example", WIFI),
        ("::1", LOCAL),
        (LOCAL, "::1"),
        (PEER, ""),
        (PEER, "0.0.0.0"),
        (PEER, "192.0.2.85"),
        (LOCAL, WIFI),
        (PEER, LOCAL),
        (WIFI, WIFI),
        (WIRED, WIFI),
        ("192.0.2.0", WIFI),
        ("192.0.2.255", WIFI),
        ("255.255.255.255", WIFI),
        ("224.0.0.1", WIFI),
        ("0.0.0.0", WIFI),
    ],
)
def test_native_refuses_unsafe_paths(destination, source):
    with pytest.raises(ValueError):
        network.native_path(destination, 5202, source)


def test_owner_ambiguity_and_source_loss(adapters):
    rows, stats = adapters
    rows["en17"] = rows["en0"]
    with pytest.raises(ValueError, match="exactly one"):
        network.selected_device(WIFI)
    stats["en0"].isup = False
    with pytest.raises(ValueError, match="changed"):
        network.verify_device(WIFI, "en0")
    stats["en17"].isup = False
    with pytest.raises(ValueError):
        network.verify_device(WIFI, "en17")


def test_address_moves_to_another_adapter_before_start(adapters):
    rows, _ = adapters
    assert network.native_path(PEER, 5202, WIFI, expected_device="en0")["interface"] == "en0"
    rows["en17"] = rows.pop("en0")
    # The address is still unique and active. The earlier selection is no longer valid.
    assert network.native_path(PEER, 5202, WIFI)["interface"] == "en17"
    for lookup in (network.selected_device, network.assigned_device):
        with pytest.raises(ValueError, match="changed interface"):
            lookup(WIFI, expected_device="en0")
    with pytest.raises(ValueError, match="changed interface"):
        network.native_path(PEER, 5202, WIFI, expected_device="en0")
    assert network.native_path(PEER, 5202, WIFI, expected_device="en17")["source"] == WIFI


@pytest.mark.parametrize(
    "platform,expected",
    [
        ("darwin", (socket.IPPROTO_IP, 25, 3)),
        ("linux", (socket.SOL_SOCKET, 25, b"en0\0")),
        ("win32", (socket.IPPROTO_IP, 31, b"\0\0\0\3")),
    ],
)
def test_socket_device_scope(monkeypatch, platform, expected):
    monkeypatch.setattr(network.sys, "platform", platform)
    if platform == "linux":
        monkeypatch.setattr(socket, "SO_BINDTODEVICE", 25, raising=False)
    sock = Mock()
    network.bind_device(sock, "en0", WIFI)
    sock.setsockopt.assert_called_once_with(*expected)
    sock.setsockopt.side_effect = PermissionError()
    with pytest.raises(PermissionError):
        network.bind_device(sock, "en0", WIFI)


def test_stock_and_latency_hold_precedes_all_io(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "Held")
    plan = Plan(host=PEER, bind=WIFI)
    record = runner.run(plan, ENGINE, Event())
    assert record["warnings"] == ["Held"] and not record["legs"]
    for fn, args in (
        (network.inspect_path, (PEER, 5201, WIFI)),
        (latency._icmp, (["stub"],)),
        (latency._tcp, (PEER, 1234, WIFI)),
        (latency.Probe(PEER).start, (0, None, None)),
    ):
        with pytest.raises(ValueError, match="Held"):
            fn(*args)


def test_stock_device_scope_and_no_unsupported_fallback(monkeypatch):
    monkeypatch.setattr(network.sys, "platform", "darwin")
    plan = Plan(host=PEER, bind=WIFI)
    with pytest.raises(ValueError, match="changed interface"):
        runner.arguments(plan, ENGINE, PEER, expected_device="en17")
    args = runner.arguments(plan, ENGINE, PEER, expected_device="en0")
    index = args.index("-B")
    assert args[index : index + 4] == ["-B", WIFI, "--bind-dev", "en0"]
    unsupported = Engine("fake", "fixture", ENGINE.flags - {"--bind-dev"})
    with pytest.raises(ValueError, match="--bind-dev"):
        runner.arguments(plan, unsupported, PEER)
    assert latency._command(PEER, WIFI, "en0")[-5:] == ["-b", "en0", "-S", WIFI, PEER]
    monkeypatch.setattr(network.sys, "platform", "win32")
    with pytest.raises(ValueError):
        runner.arguments(plan, ENGINE, PEER)
    with pytest.raises(ValueError):
        latency._command(PEER, WIFI, "en0")


def test_stock_scoped_route_and_mismatches(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(
        network, "interfaces", lambda: [{"name": "en0", "up": True, "addresses": [WIFI]}]
    )
    lookup = Mock(return_value="interface: en0")
    monkeypatch.setattr(network, "_output", lookup)
    assert network.inspect_path(PEER, 5201, WIFI)["interface"] == "en0"
    lookup.assert_called_once_with("/sbin/route", "-n", "get", "-inet", "-ifscope", "en0", PEER)
    for reply in (
        "",
        "interface: en17",
        "interface: en0\nflags: <REJECT>",
        "interface: en0\ninterface: en17",
    ):
        lookup.return_value = reply
        with pytest.raises(ValueError, match="verify"):
            network.inspect_path(PEER, 5201, WIFI)


def test_mac_automatic_route_is_passive_and_requires_unique_source(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    wired = {"name": "en17", "up": True, "addresses": [WIRED, "2001:db8::49"]}
    wifi = {"name": "en0", "up": True, "addresses": [WIFI]}
    monkeypatch.setattr(network, "interfaces", lambda: [wifi, wired])
    lookup = Mock(return_value="  interface: en17")
    monkeypatch.setattr(network, "_output", lookup)
    path = network.inspect_path(PEER, 5201)
    assert path["source"] == WIRED and path["interface"] == "en17"
    lookup.assert_called_once_with("/sbin/route", "-n", "get", "-inet", PEER)
    wired["up"] = False
    with pytest.raises(ValueError, match="unique source"):
        network.inspect_path(PEER, 5201)
    wired["up"] = True
    wired["addresses"].append("192.0.2.52")
    with pytest.raises(ValueError, match="unique source"):
        network.inspect_path(PEER, 5201)
    record = runner.run(Plan(host=PEER), ENGINE, Event())
    assert not record["legs"] and record["outcome"] == "invalid"
    assert network.inspect_path(PEER, 5201, WIRED)["source"] == WIRED


def test_mac_automatic_stock_pins_the_checked_path_on_each_launch(monkeypatch, live_engine):
    path = network.native_path(PEER, 5201, WIFI)
    inspect = Mock(return_value=path)
    monkeypatch.setattr(runner, "inspect_path", inspect)
    launches = Mock(wraps=runner.Managed)
    monkeypatch.setattr(runner, "Managed", launches)
    plan = Plan(host=PEER, repetitions=2, cooldown=0)
    record = runner.run(plan, ENGINE, Event())
    assert record["outcome"] == "completed", record["warnings"]
    assert record["config"]["bind"] == "" and launches.call_count == 2
    assert all(call.args[2] == "" for call in inspect.call_args_list)
    for call in launches.call_args_list:
        args = call.args[0]
        assert "-B" in args and "--bind-dev" in args
        assert args[args.index("-B") + 1] == WIFI
        assert args[args.index("--bind-dev") + 1] == "en0"


def test_mac_automatic_refuses_unpinnable_helper_before_probe(monkeypatch, live_engine):
    path = network.native_path(PEER, 5201, WIFI)
    monkeypatch.setattr(runner, "inspect_path", Mock(return_value=path))
    probe = Mock()
    probe.return_value.stop.return_value = {"warnings": []}
    monkeypatch.setattr(runner, "Probe", probe)
    launches = Mock(wraps=runner.Managed)
    monkeypatch.setattr(runner, "Managed", launches)
    engine = Engine("fake", "fixture", ENGINE.flags - {"--bind-dev"})
    record = runner.run(Plan(host=PEER, probe=PEER), engine, Event())
    probe.assert_not_called()
    launches.assert_not_called()
    assert record["outcome"] == "invalid" and not record["legs"]
    assert "--bind-dev" in record["warnings"][-1]
    # The generic argument builder is also used for offline AV fixtures.
    assert "-c" in runner.arguments(Plan(host=PEER), engine, PEER)


@pytest.mark.parametrize(
    "source,peer,device", [(LOCAL, LOCAL, "lo0"), ("2001:db8::2", "2001:db8::1", "en0")]
)
def test_mac_automatic_preserves_loopback_and_ipv6(
    monkeypatch, live_engine, source, peer, device
):
    path = dict(source=source, destination=peer, interface=device, wifi={})
    monkeypatch.setattr(runner, "inspect_path", Mock(return_value=path))
    monkeypatch.setattr(runner, "verify_device", Mock())
    launches = Mock(
        side_effect=lambda _, feed: Finished([json.dumps(report(source, peer))], feed)
    )
    monkeypatch.setattr(runner, "Managed", launches)
    flags = ENGINE.flags - {"-B", "--bind-dev", "--json-stream"} | {"-J"}
    record = runner.run(Plan(host=peer), Engine("fake", "fixture", flags), Event())
    assert record["outcome"] == "completed", record["warnings"]
    launches.assert_called_once()
    assert "-B" not in launches.call_args.args[0]


@pytest.mark.parametrize("fault", ["scope", "source"])
def test_mac_tcp_probe_stops_before_connect_on_bad_binding(monkeypatch, live_engine, fault):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    sock.getsockopt.return_value = 0 if fault == "scope" else 3
    sock.getsockname.return_value = (WIRED if fault == "source" else WIFI, 49152)
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    with pytest.raises(ValueError):
        latency._tcp(PEER, 5203, WIFI, "en0")
    sock.connect.assert_not_called()
    sock.__exit__.assert_called_once()


@pytest.mark.parametrize("port", [0, 5203])
def test_mac_automatic_probe_uses_its_own_checked_device(monkeypatch, live_engine, port):
    path = network.native_path(PEER, 5201, WIRED)
    monkeypatch.setattr(latency, "inspect_path", Mock(return_value=path))
    sample = Mock(return_value=("error", None))
    monkeypatch.setattr(latency, "_tcp" if port else "_icmp", sample)
    probe = latency.Probe(PEER, port=port, listener=(PEER, 5201))
    probe._work(0, lambda: "idle", lambda _: None)
    if port:
        sample.assert_called_once_with(PEER, port, WIRED, "en17")
    else:
        assert sample.call_args.args[0][-5:] == ["-b", "en17", "-S", WIRED, PEER]


def test_mac_automatic_loopback_requires_unique_family(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    local = {"name": "lo0", "up": True, "addresses": [LOCAL, "::1"], "kind": "Loopback"}
    monkeypatch.setattr(network, "interfaces", lambda: [local])
    path = network.inspect_path(LOCAL, 5201)
    assert path["source"] == LOCAL and path["interface"] == "lo0"
    local["addresses"].append("127.0.0.2")
    with pytest.raises(ValueError, match="unique source"):
        network.inspect_path(LOCAL, 5201)


def test_mac_refuses_ambiguous_dns_without_a_probe(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_: [(socket.AF_INET, 1, 6, "", (ip, 5201)) for ip in (PEER, "192.0.2.52")],
    )
    with pytest.raises(ValueError, match="unique destination"):
        network.inspect_path("fixture.example", 5201)


def test_no_measurement_phase_until_engine_confirms_endpoints(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    plan = Plan(host=PEER, bind=WIFI)
    proc = Mock(error="", stderr="", truncated=False, stdout="stub")
    proc.start.return_value = proc
    proc.poll.return_value = proc.wait.return_value = 1

    def start(args, feed):
        try:
            feed(json.dumps(output))
        except ValueError as exc:
            proc.error = str(exc)
        return proc

    monkeypatch.setattr(runner, "Managed", start)
    for source, expected in (
        (None, ["setup"]),
        (WIRED, ["setup"]),
        (WIFI, ["setup", "measured"]),
    ):
        output = {"event": "error", "data": "Operation timed out"}
        if source:
            output = {
                "event": "start",
                "data": {
                    "test_start": {"protocol": "TCP"},
                    "connected": [{"local_host": source, "remote_host": PEER}],
                },
            }
        proc.error = ""
        record = runner.run(plan, ENGINE, Event())
        assert [p["name"] for p in record["phases"]] == expected
        assert record["outcome"] == "invalid"


class Finished:
    """An iPerf3 that has already printed its output and exited."""

    error = stderr = ""
    truncated = False

    def __init__(self, lines, feed):
        self.stdout, self.feed = "\n".join(lines), feed

    def start(self):
        for line in self.stdout.splitlines():
            self.feed(line)
        return self

    def poll(self):
        return 0

    wait = poll


class Stuck(Finished):
    """An iPerf3 that prints any output it is given, then never exits by itself."""

    child, code = object(), None

    def start(self):
        try:
            return super().start()
        except ValueError as exc:
            self.error = str(exc)
            return self

    def poll(self):
        return self.code

    def stop(self):
        self.code = 1

    wait = poll


class Clock:
    """A clock and cancel signal in one. Time only passes while the runner waits."""

    now = 0.0

    def monotonic(self):
        return self.now

    def is_set(self):
        return False

    def wait(self, seconds):
        self.now += seconds
        return False


def report(source=WIFI, destination=PEER):
    total = dict(start=0, end=10, seconds=10, bytes=125_000_000, bits_per_second=1e8)
    return {
        "start": {
            "test_start": {"protocol": "TCP"},
            "connected": [{"local_host": source, "remote_host": destination}],
        },
        "intervals": [{"sum": {**total, "sender": True, "omitted": False}}],
        "end": {"sum_sent": total, "sum_received": total},
    }


@pytest.fixture
def live_engine(monkeypatch):
    """Stand in for a streaming iPerf3 that finishes at once."""
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    data = report()
    lines = [
        json.dumps({"event": "start", "data": data["start"]}),
        json.dumps({"event": "interval", "data": data["intervals"][0]}),
        json.dumps({"event": "end", "data": data["end"]}),
    ]
    monkeypatch.setattr(runner, "Managed", lambda _, feed: Finished(lines, feed))


@pytest.mark.parametrize(
    "change",
    [
        OSError("Adapter list unavailable"),
        {"mtu": 1400},
        {"destination": WIRED},
        # A roam only warns, but it must not hide another change.
        {"mtu": 1400, "wifi": {"bssid": "b"}},
    ],
)
def test_finished_result_survives_a_failed_closing_check(monkeypatch, live_engine, change):
    path = {**network.native_path(PEER, 5201, WIFI), "wifi": {"bssid": "a"}}
    last = change if isinstance(change, OSError) else {**path, **change}
    checks = Mock(side_effect=[path, path, last])
    monkeypatch.setattr(runner, "inspect_path", checks)
    record = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, Event())
    assert checks.call_count == 3 and record["outcome"] == "partial"
    assert record["summaries"][0]["mbps"] == 100 and len(record["intervals"]) == 1
    assert any("unavailable" in w or "Path changed" in w for w in record["warnings"])


@pytest.mark.parametrize(
    ("failures", "outcome", "looks"),
    [((), "completed", 3), ((2,), "completed", 4), ((3,), "completed", 4)]
    + [((2, 3), "invalid", 3), ((3, 4), "partial", 4), ((1,), "invalid", 1)],
)
def test_one_slow_look_at_the_route_does_not_end_a_test(
    monkeypatch, live_engine, failures, outcome, looks
):
    path = network.native_path(PEER, 5201, WIFI)
    lost = ValueError("Cannot verify the route through the selected interface.")
    checks = Mock(side_effect=[lost if i in failures else path for i in range(1, 6)])
    monkeypatch.setattr(runner, "inspect_path", checks)
    record = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, Event())
    assert (record["outcome"], checks.call_count) == (outcome, looks), record["warnings"]


def test_evidence_survives_an_iperf3_that_will_not_stop(
    monkeypatch, live_engine, lingering, tmp_path
):
    path = network.native_path(PEER, 5201, WIFI)
    monkeypatch.setattr(runner, "inspect_path", lambda *_, **__: path)
    finished, cancel, launched = runner.Managed, Event(), []

    def launch(args, feed):
        lines = finished(args, feed).stdout.splitlines()[:2]

        def start():
            for line in lines:
                feed(line)
            cancel.set()
            return lingering

        lingering.start, lingering.stdout = start, "\n".join(lines)
        launched.append((feed, lines[1]))
        return lingering

    monkeypatch.setattr(runner, "Managed", launch)
    record = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, cancel)
    assert record["outcome"] == "cancelled" and len(record["intervals"]) == 1
    (raw,), (leg,) = record["raw"], record["legs"]
    assert raw["text"] == lingering.stdout and raw["truncated"]
    assert leg["end"] >= leg["launch_at"] and "exit" not in leg
    lingering.wait.assert_not_called()  # Without a time limit it could block for ever.
    assert process.NOT_STOPPED in record["warnings"]
    assert not any("Command" in w for w in record["warnings"])

    # It can print more after the record is saved.
    store, saved = Store(tmp_path), json.dumps(record)
    store.save(record)
    assert store.read(record["id"])["raw"] == record["raw"]
    feed, line = launched[0]
    feed(line)
    assert json.dumps(record) == saved

    assert process.held()
    again = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, Event())
    assert again["outcome"] == "invalid" and process.STILL_RUNNING in again["warnings"]
    assert len(launched) == 1
    lingering.poll.return_value = -9
    assert not process.held()


def test_clock_set_back_during_a_test_keeps_the_result(monkeypatch, live_engine):
    path = network.native_path(PEER, 5201, WIFI)
    monkeypatch.setattr(runner, "inspect_path", lambda *_: path)
    monkeypatch.setattr(runner, "utc", lambda: "2000-01-01T00:00:00+00:00")
    record = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, Event())
    assert record["outcome"] == "completed" and record["summaries"]
    assert record["ended"] is None and record["started"] > "2026"
    record.pop("raw", None)
    exchange.validate(record)


def test_roam_only_warns_and_the_name_is_looked_up_once(monkeypatch, live_engine):
    hosts = []

    def inspect(host, *_):
        hosts.append(host)
        path = network.native_path(PEER, 5201, WIFI)
        return {**path, "host": host, "wifi": {"bssid": "a" if len(hosts) < 3 else "b"}}

    monkeypatch.setattr(runner, "inspect_path", inspect)
    plan = Plan(host="server.example", bind=WIFI, repetitions=2, cooldown=0)
    record = runner.run(plan, ENGINE, Event())
    assert record["outcome"] == "completed", record["warnings"]
    assert len(record["summaries"]) == 2
    assert record["warnings"].count(network.ROAMED) == 1
    assert hosts == ["server.example", PEER, PEER, PEER, PEER]
    assert {leg["path"]["host"] for leg in record["legs"]} == {"server.example"}


@pytest.mark.parametrize(
    "target,port,blocked",
    [
        (PEER, 5202, True),
        ("::ffff:" + PEER, 5202, True),
        (PEER, 5203, False),
        ("192.0.2.99", 5202, False),
    ],
)
def test_managed_probe_checks_the_resolved_address(
    monkeypatch, live_engine, target, port, blocked
):
    # Deliver a single synthetic lookup and a single probe result, without a timer or socket.
    path = network.native_path(PEER, 5201, WIFI)
    lookup = Mock(return_value={**path, "destination": target})
    tcp = Mock(return_value=("error", None))
    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    monkeypatch.setattr(latency, "inspect_path", lookup)
    monkeypatch.setattr(latency, "_tcp", tcp)
    monkeypatch.setattr(latency.Probe, "start", latency.Probe._work)
    plan = Plan(host=PEER, port=5201, bind=WIFI, probe="probe.example", probe_port=port)
    record = runner.run(plan, ENGINE, Event(), managed=True, group_ports=range(5201, 5203))
    assert record["outcome"] == "completed", record["warnings"]
    lookup.assert_called_once_with(plan.probe, port, WIFI, expected_device="en0")
    if blocked:
        tcp.assert_not_called()
        assert not record["latency"]["samples"]
        assert any("listener" in warning for warning in record["warnings"])
    else:
        tcp.assert_called_once_with(target, port, WIFI, "en0")


def test_probe_cannot_follow_an_address_to_a_different_adapter(
    monkeypatch, live_engine, adapters
):
    rows, _ = adapters

    def moved(*args, **kw):
        rows["en17"] = rows.pop("en0")
        return network.native_path(*args, **kw)

    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    monkeypatch.setattr(latency, "inspect_path", moved)
    monkeypatch.setattr(latency.Probe, "start", latency.Probe._work)
    monkeypatch.setattr(latency, "_tcp", forbidden)
    plan = Plan(host=PEER, bind=WIFI, probe=PEER, probe_port=5203)
    record = runner.run(plan, ENGINE, Event(), expected_device="en0")
    assert record["outcome"] == "invalid" and not record["legs"]
    assert not record["latency"]["samples"]
    assert "changed interface" in record["latency"]["warnings"][0]


def test_stock_run_refuses_a_reassigned_source(monkeypatch, live_engine):
    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    monkeypatch.setattr(runner, "Managed", forbidden)
    record = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, Event(), expected_device="en17")
    assert not record["legs"] and record["outcome"] == "invalid"
    assert "changed interface" in record["warnings"][-1]


def test_summary_without_intervals_proves_the_leg_ran():
    data = report()
    del data["intervals"]
    result = runner.parse(data)
    assert result["summaries"] and not result["intervals"]
    record = {
        "legs": [
            {"direction": "upload", "repetition": n, "start": t, "end": t + 10}
            for n, t in [(1, 0), (2, 12)]
        ],
        "summaries": [dict(s, repetition=1) for s in result["summaries"]],
        "intervals": [],
        "phases": [{"name": "measured", "at": t} for t in (0, 12)],
        "latency": {
            "samples": [
                dict(phase="measured", time=t, rtt_ms=rtt, status="ok")
                for t, rtt in [(1, 30), (2, 32), (13, 4)]
            ]
        },
    }
    runner.unload(record)
    assert record["latency"]["stats"]["measured"]["median"] == 31
    assert [p["name"] for p in record["phases"]] == ["measured", "setup"]


@pytest.mark.parametrize("stream", [True, False])
def test_latency_excludes_output_processing_and_route_checks(monkeypatch, live_engine, stream):
    probe = Mock()
    probe.stop.return_value = {"warnings": []}
    monkeypatch.setattr(runner, "Probe", lambda *a, **kw: probe)
    poll = Mock(return_value=0)
    monkeypatch.setattr(Finished, "poll", poll)
    observed = []

    def sample(stage):
        phase = probe.start.call_args.args[1]
        observed.append((stage, phase()))

    def inspect(*args):
        if probe.start.called:
            sample("route")
        return network.native_path(*args)

    def emit(kind, item):
        if kind == "phase" and item["name"] == "measured":
            # The probe can see the exit before the runner's next poll.
            poll.return_value = None
            sample("traffic")
            poll.return_value = 0
            sample("exited")
        if kind == "summary":
            sample("summary")

    def wait(self):
        sample("output drain")
        return 0

    monkeypatch.setattr(runner, "inspect_path", inspect)
    monkeypatch.setattr(Finished, "wait", wait)
    engine = ENGINE
    if not stream:
        engine = Engine("fake", "older", ENGINE.flags - {"--json-stream"} | {"-J"})
        monkeypatch.setattr(
            runner, "Managed", lambda _, feed: Finished([json.dumps(report())], feed)
        )
    plan = Plan(host=PEER, bind=WIFI, probe=PEER, repetitions=2, cooldown=0)
    record = runner.run(plan, engine, Event(), emit)
    assert record["outcome"] == "completed", record["warnings"]
    stages = ["route", "traffic", "exited", "output drain", "summary", "route"]
    assert [stage for stage, _ in observed] == stages * 2
    assert [stage for stage, phase in observed if phase == "measured"] == ["traffic"] * 2


def test_engine_without_live_output_still_has_a_load_phase(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    monkeypatch.setattr(
        runner, "Managed", lambda _, feed: Finished([json.dumps(report())], feed)
    )
    probe = Mock()
    probe.stop.return_value = {"warnings": []}
    monkeypatch.setattr(runner, "Probe", Mock(return_value=probe))
    older = Engine("fake", "iperf 3.16", ENGINE.flags - {"--json-stream"} | {"-J", "-O"})
    for warmup, loaded in ((0, "measured"), (2, "warm-up")):
        plan = Plan(host=PEER, bind=WIFI, warmup=warmup, probe=PEER, probe_port=0)
        record = runner.run(plan, older, Event())
        assert [p["name"] for p in record["phases"]] == ["setup", loaded, "finalising"]
        assert record["outcome"] == "completed", record["warnings"]
        assert any("timed from its launch" in w for w in record["warnings"])
    # Without a result, nothing shows that there was ever any load.
    monkeypatch.setattr(runner, "Managed", lambda _, feed: Finished([], feed))
    record = runner.run(plan, older, Event())
    assert record["outcome"] == "invalid"
    assert {p["name"] for p in record["phases"]} == {"setup"}


@pytest.mark.parametrize(
    "changes,output,live,managed,ends,explained",
    [
        # A Windows server never answers the second UDP stream.
        (dict(streams=2), None, True, False, 9, True),
        (dict(direction="bidir"), None, True, False, 9, True),
        # An older iPerf3 prints nothing until it ends, so only the deadline can show it.
        (dict(streams=2), None, False, False, 39, True),
        # iPerf3 gives up first when the connect timeout is long.
        (
            dict(streams=2, timeout=30),
            "unable to read from stream socket",
            True,
            False,
            0,
            True,
        ),
        # The limit explains none of these.
        (dict(streams=2), "unable to connect to server", True, False, 0, False),
        (dict(streams=2), "start", True, False, 39, False),
        (dict(streams=2), None, True, True, 39, False),
        (dict(streams=2, protocol="TCP"), None, True, False, 39, False),
        (dict(), None, True, False, 39, False),
    ],
)
def test_udp_limit_is_explained_only_when_several_streams_never_start(
    monkeypatch, changes, output, live, managed, ends, explained
):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    clock = Clock()
    monkeypatch.setattr(runner, "time", clock)
    lines = [json.dumps({"event": "error", "data": output})] if output else []
    if output == "start":
        lines = [json.dumps({"event": "start", "data": report()["start"]})]
    monkeypatch.setattr(runner, "Managed", lambda _, feed: Stuck(lines, feed))
    flags = ENGINE.flags | {"-u", "-l", "-P", "--bidir", "-J"}
    engine = Engine("fake", "fixture", flags if live else flags - {"--json-stream"})
    plan = Plan(host=PEER, bind=WIFI, duration=30, **{"protocol": "UDP", **changes})
    record = runner.run(plan, engine, clock, managed=managed)
    leg = record["legs"][0]
    assert record["outcome"] == "invalid"
    assert leg["end"] - leg["start"] == pytest.approx(ends, abs=0.1)
    advice = [w for w in record["warnings"] if "one UDP stream at a time" in w]
    assert len(advice) == explained and all("UDP port 5201" in w for w in advice)


def test_only_the_leg_without_a_result_loses_its_load_phase():
    def row(phase, time):
        return {"phase": phase, "time": time, "rtt_ms": 1.0, "status": "reply"}

    record = {
        "legs": [
            {"direction": "upload", "repetition": 1, "start": 1, "end": 3},
            {"direction": "download", "repetition": 1, "start": 4, "end": 6},
        ],
        "intervals": [{"direction": "upload", "repetition": 1}],
        "phases": [
            {"name": n, "at": at} for n, at in (("idle", 0), ("measured", 1), ("measured", 4))
        ],
        "latency": {"samples": [row("idle", 0.5), row("measured", 2), row("measured", 5)]},
    }
    runner.unload(record)
    assert [p["name"] for p in record["phases"]] == ["idle", "measured", "setup"]
    assert [s["phase"] for s in record["latency"]["samples"]] == ["idle", "measured", "setup"]
    assert record["latency"]["stats"]["measured"]["attempts"] == 1


def test_link_local_connection_is_accepted_without_its_scope(monkeypatch, adapters):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(socket, "if_indextoname", lambda _: "en0")
    monkeypatch.setattr(socket, "if_nametoindex", lambda _: 3)
    adapters[0]["en0"].append(
        SimpleNamespace(family=socket.AF_INET6, address="fe80::a%en0", netmask=None)
    )
    path = dict(source="fe80::a%3", destination="fe80::1%3", interface="en0", mtu=1500, wifi={})
    monkeypatch.setattr(runner, "inspect_path", lambda *_: path)
    older = Engine("fake", "iperf 3.16", ENGINE.flags - {"--json-stream"} | {"-J"})
    for peer, outcome in (("fe80::1", "completed"), ("fe80::2", "invalid")):
        data = report("fe80::a", peer)
        monkeypatch.setattr(
            runner, "Managed", lambda _, feed, data=data: Finished([json.dumps(data)], feed)
        )
        record = runner.run(Plan(host="fe80::1%3"), older, Event())
        assert record["outcome"] == outcome, record["warnings"]


def test_link_loss_stops_active_engine(monkeypatch, adapters):
    _, stats = adapters
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(network.sys, "platform", "darwin")
    monkeypatch.setattr(runner, "inspect_path", network.native_path)
    clock = Mock(return_value=0.0)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=clock))
    proc = Mock(error="", stderr="", truncated=False, stdout="")
    proc.poll.side_effect = [None, None, 1]
    proc.wait.return_value = 1

    def start():
        clock.return_value = 0.6
        stats["en0"].isup = False
        return proc

    proc.start.side_effect = start
    monkeypatch.setattr(runner, "Managed", lambda *_: proc)
    record = runner.run(Plan(host=PEER, bind=WIFI), ENGINE, Event())
    proc.stop.assert_called_once()
    assert record["outcome"] == "invalid"
    assert any("active interface" in warning for warning in record["warnings"])


def test_stock_listener_drops_when_adapter_disappears(monkeypatch, adapters):
    from flow.server import Server

    listener = Server(
        Engine("fixture", "fixture", frozenset(("-s", "-B", "-p", "--version4", "-1"))),
        bind=WIFI,
    )
    listener._device = "en0"
    listener._start = 10
    monkeypatch.setattr("flow.server.monotonic", lambda: 10.2)
    adapters[1]["en0"].isup = False
    child = Mock()
    child.poll.return_value = None
    listener._watch(child)
    child.stop.assert_called_once()
    assert listener.status()["state"] == "Failed"
    assert "active interface" in listener.status()["error"]


def test_stock_reader_start_failure_does_not_abandon_child(monkeypatch):
    from flow import process

    fake = Mock()
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(process.subprocess, "Popen", Mock(return_value=fake))
    monkeypatch.setattr(
        process.threading.Thread, "start", Mock(side_effect=RuntimeError("no thread"))
    )
    with pytest.raises(RuntimeError, match="no thread"):
        process.Managed(["fixture"]).start()
    fake.kill.assert_called_once()
    fake.wait.assert_called_once_with(2)
    fake.stdout.close.assert_called_once()
    fake.stderr.close.assert_called_once()


def test_stock_watch_start_failure_does_not_abandon_server(monkeypatch):
    from unittest.mock import MagicMock

    from flow import server

    engine = Engine("fixture", "fixture", frozenset(("-s", "-B", "-p", "--version4", "-1")))
    listener = server.Server(engine, bind=WIFI)
    child = Mock()
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(server, "Managed", Mock(return_value=child))
    monkeypatch.setattr(server.socket, "socket", MagicMock())
    monkeypatch.setattr(
        server.socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 1, 6, "", (WIFI, 5201))]
    )
    monkeypatch.setattr(server.Thread, "start", Mock(side_effect=RuntimeError("no thread")))
    with pytest.raises(RuntimeError, match="no thread"):
        listener.start()
    # A server can run for days, so it keeps less output than a test does.
    assert server.Managed.call_args.kwargs["limit"] == 16 << 20
    assert listener.status()["state"] == "Failed"
    child.stop.assert_called_once()
    listener.stop()
