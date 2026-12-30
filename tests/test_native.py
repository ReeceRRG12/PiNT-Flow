"""Native TLS, limits, failure paths and receiver evidence. Never use an OS socket."""

import json
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from jsonschema import Draft202012Validator

from flow import exchange, native, simulation
from flow.cancellation import MeasurementStop


def test_tls_pair_and_record_round_trip(tmp_path):
    cancel = MeasurementStop()
    result = simulation.simulate(cancel=cancel)
    assert cancel.finished
    cancel.set()
    assert not cancel.is_set()
    assert result["outcome"] == "simulated", result["warnings"]
    assert result["source"] == "simulated" and result["engine"] == native.NAME
    assert "PF1." not in json.dumps(result)
    assert "raw" not in result and result["host"] == "Simulation"
    assert [row["direction"] for row in result["summaries"]] == ["upload", "download"]
    assert len(result["intervals"]) == 4
    for row in result["summaries"]:
        points = [i for i in result["intervals"] if i["direction"] == row["direction"]]
        assert row["role"] == "receiver"
        assert row["bytes"] == sum(p["bytes"] for p in points)
        assert 0 < row["bytes"] <= 250_000
        assert row["seconds"] == pytest.approx(sum(p["seconds"] for p in points))
        assert row["mbps"] == pytest.approx(8 * row["bytes"] / row["seconds"] / 1e6)
    assert not any(t.name == "PiNT Flow simulated peer" for t in threading.enumerate())
    exchange.validate(result)
    schema = json.loads(Path("docs/integration/run-v1.schema.json").read_text())
    Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(
        result
    )
    evidence = tmp_path / "simulation.json"
    exchange.export(result, evidence, "json")
    assert exchange.load(evidence) == {**result, "raw": []}
    exchange.validate(exchange.redacted(result))


def test_offline_mode_covers_low_level_entry_points(monkeypatch):
    from flow import pilot, safety, transport
    from flow.engine import Engine, probe
    from flow.model import Plan
    from flow.process import Managed
    from flow.server import Server

    monkeypatch.setenv("FLOW_TEST_ENGINE", "/ignored")
    monkeypatch.setenv("FLOW_LIVE", "1")
    monkeypatch.setenv("PINT_FLOW_OFFLINE", "1")
    assert safety._offline()
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    stock = Engine("fixture", "fixture", frozenset(("-s", "-B", "-p", "--version4", "-1")))
    client = Plan(bind="127.0.0.1", port=native.PORT, duration=2, rate=1)
    listener = native.NativeServer("127.0.0.1")
    for operation in (
        listener.start,
        lambda: native.run_ip(client, threading.Event()),
        Server(stock).start,
        lambda: Managed(["fixture"]).start(),
        lambda: probe("/ignored", "--version"),
        lambda: transport.Gate("127.0.0.1", 0, None),
        lambda: transport.join("127.0.0.1", 5210, ""),
        lambda: pilot.free_ports(1),
        pilot.available_port,
    ):
        with pytest.raises(ValueError) as caught:
            operation()
        assert str(caught.value) == safety.OFFLINE_NOTICE
    with pytest.raises(ValueError) as caught, pilot.lab(stock):
        pytest.fail("The offline lab must refuse before entering")
    assert str(caught.value) == safety.OFFLINE_NOTICE
    assert listener.status()["state"] == "Idle" and "invite" not in listener.status()


def test_offline_setting_fails_safe(monkeypatch):
    import sys

    from flow import safety

    # A packaged app ignores the checkout's own hold, which leaves only the setting.
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    for value in ("1", "1 ", " 1", '"1"', "01", "true", "YES", "on", "offline"):
        monkeypatch.setenv("PINT_FLOW_OFFLINE", value)
        assert safety._offline(), value
    for value in ("", " ", "0", "0 ", "false", "No", "OFF"):
        monkeypatch.setenv("PINT_FLOW_OFFLINE", value)
        assert not safety._offline(), value
    monkeypatch.delenv("PINT_FLOW_OFFLINE")
    assert not safety._offline()


def test_late_start_or_finish_is_explained():
    from flow import native_protocol as protocol
    from flow.model import new_run

    terms = protocol.Terms("sequential", 10, 0)
    plan = native.speed_plan(bind="192.0.2.50", host="192.0.2.51")
    usual = len(new_run(plan, native.NAME, simulated=True)["warnings"])
    for micros, late, says in (
        (10_113_000, 0.05, None),
        (10_300_000, 1.9, "up to 1.9 s late, so its rate could read up to 18% high"),
        (12_800_000, 0, "arrived 2.8 s after the test ended"),
    ):
        record = {**new_run(plan, native.NAME, simulated=True), "observed": {}}
        report = protocol.Report(micros, (protocol.SPEED_CHUNK,) * 10, 0, 0, late)
        native._append(record, "upload", report, terms, 0, lambda *_: None)
        added = record["warnings"][usual:]
        assert len(added) == bool(says) and (not says or says in added[0])
        assert record["summaries"][0]["seconds"] == micros / 1e6
        assert sum(i["seconds"] for i in record["intervals"]) == pytest.approx(micros / 1e6)
        assert all(i["seconds"] > 0 for i in record["intervals"])


def test_clock_and_legacy_results_cannot_be_mixed():
    from flow.comparison import compare
    from flow.native_io import rate_bps

    assert rate_bps(1.001) == 1_001_000
    record = dict(
        engine=native.NAME,
        source="live",
        outcome="completed",
        config=dict(duration=2, protocol="TCP", direction="upload", warmup=0),
        summaries=[dict(direction="upload", role="receiver", mbps=1, seconds=2)],
    )
    assert compare(record, record)["rows"][0]["delta"] == 0
    result = compare(record, {**record, "engine": "iperf 3.22.2"})
    assert result["rows"][0]["delta"] is None
    assert any("protocols differ" in reason for reason in result["reasons"])


@pytest.mark.parametrize("event", [threading.Event, MeasurementStop])
def test_cancel_during_tls_simulation(monkeypatch, event):
    from flow import native_protocol

    cancel = event()
    send = native_protocol.Wire.send

    def interrupt(wire, data, deadline, **kwargs):
        sent = send(wire, data, deadline, **kwargs)
        if len(data) > 1000:
            cancel.set()
        return sent

    monkeypatch.setattr(native_protocol.Wire, "send", interrupt)
    result = simulation.simulate(cancel=cancel)
    assert cancel.is_set() and result["outcome"] == "cancelled"
    assert not result["summaries"]
    assert not any(t.name == "PiNT Flow simulated peer" for t in threading.enumerate())
    exchange.validate(result)


def test_non_native_protocol_is_never_a_fallback(monkeypatch):
    from flow import native_protocol, process

    monkeypatch.setattr(process.Managed, "start", lambda *_: pytest.fail("Fallback to stock"))

    def refuse(*_):
        raise ValueError("Request rejected")

    monkeypatch.setattr(native_protocol, "request", refuse)
    result = simulation.simulate()
    assert result["outcome"] == "failed" and result["source"] == "simulated"
    assert "Request rejected" in result["warnings"]
    assert not result["summaries"]


def test_simulated_peer_failure_survives_eof(monkeypatch):
    from flow import native_protocol

    def reject(*args):
        raise ValueError("Test plan exceeds server limits")

    monkeypatch.setattr(native_protocol, "serve", reject)
    result = simulation.simulate()
    assert result["outcome"] == "failed"
    assert "Test plan exceeds server limits" in result["warnings"][-1]
    assert not result["summaries"]


def test_refused_request_tells_the_client_what_to_check(monkeypatch):
    from contextlib import contextmanager

    from flow import native_protocol

    pairs = []
    client = native._client

    def capture(plan, cancel, emit, *, simulation):
        pairs.append(simulation)
        return client(plan, cancel, emit, simulation=simulation)

    monkeypatch.setattr(native, "_client", capture)
    assert simulation.simulate()["outcome"] == "simulated"

    @contextmanager
    def remote(*args):
        # A remote client never sees the simulated peer's internal error.
        try:
            with pairs[0](*args) as wire:
                yield wire
        except RuntimeError as exc:
            assert "same test mode" in str(exc)
            raise exc.__cause__ from None

    # The in-memory peer accepts limited tests only.
    plan = native.speed_plan(bind="192.0.2.50", host="192.0.2.51")
    result = client(plan, threading.Event(), lambda *_: None, simulation=remote)
    assert result["outcome"] == "failed" and not result["summaries"]
    assert "same test mode at both ends" in result["warnings"][-1]

    for error in (ConnectionResetError(), ConnectionError("Peer closed during receive.")):
        monkeypatch.setattr(native_protocol, "request", Mock(side_effect=error))
        with pytest.raises(ConnectionError, match="same test mode"):
            native._request(None, None, None, None)
    monkeypatch.setattr(native_protocol, "request", Mock(side_effect=TimeoutError("Deadline")))
    with pytest.raises(TimeoutError, match="Deadline"):
        native._request(None, None, None, None)
