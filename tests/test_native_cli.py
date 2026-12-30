"""Offline command routing, privacy and guard checks. No live sockets or processes."""

import io
import json
import signal
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from flow import aggregate, cli, native, safety
from flow.engine import Engine
from flow.model import Plan

CLIENT = ["client", "--host", "127.0.0.1", "--bind", "127.0.0.1"]
cancellation = cli._cancellation
request = cli._request


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected live operation")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    for name in ("discover", "Server", "_endpoint", "_request", "_path"):
        monkeypatch.setattr(cli, name, forbidden)
    monkeypatch.setattr(native, "NativeServer", forbidden)
    monkeypatch.setattr(native, "run_ip", forbidden)
    monkeypatch.setattr(cli, "_cancellation", lambda: nullcontext(Event()))


def test_native_doctor_never_probes_stock(capsys):
    assert cli.main(["--json", "doctor"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["engine"] == native.NAME
    assert data["port"] == 5202
    assert data["max_clients"] == 1
    assert data["live"] is False
    assert data["notice"] == safety.OFFLINE_NOTICE


@pytest.mark.parametrize(("version", "both_ways"), [("iperf 3.9", False), ("iperf 3.12", True)])
def test_doctor_lists_only_what_flow_will_use(monkeypatch, capsys, version, both_ways):
    engine = Engine("/trusted/iperf3", version, frozenset(["--one-off", "--bidir"]))
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(cli, "discover", lambda _: engine)
    assert cli.main(["--json", "doctor", "--engine", engine.path]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["supports"] == ["--one-off", *(["--bidir"] if both_ways else [])]
    assert "--bidir" in data["flags"]


def test_simulate_stays_offline(monkeypatch, capsys):
    from flow import simulation

    data = {"source": "simulated", "outcome": "simulated"}
    monkeypatch.setattr(simulation, "simulate", lambda: data)
    assert cli.main(["--json", "simulate"]) == 0
    assert json.loads(capsys.readouterr().out) == data


@pytest.mark.parametrize(
    "argv",
    [
        CLIENT,
        ["server", "start"],
        ["server", "start", "--engine", "/trusted/iperf3"],
        ["doctor", "--engine", "/trusted/iperf3"],
        [
            "join",
            "--controller",
            "127.0.0.1",
            "--bind",
            "127.0.0.1",
            "--engine",
            "/trusted/iperf3",
        ],
    ],
)
def test_offline_guard_precedes_all_live_work(argv, capsys):
    assert cli.main(["--json", *argv]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == safety.OFFLINE_NOTICE


@pytest.mark.parametrize("action", ["status", "stop"])
def test_existing_local_control_available_offline(action, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_path", lambda instance: instance)
    request = Mock(return_value={"state": "Inactive", "running": False})
    monkeypatch.setattr(cli, "_request", request)
    assert cli.main(["--json", "server", action]) == 3
    request.assert_called_once_with("default", action)
    assert json.loads(capsys.readouterr().out)["state"] == "Inactive"


def test_server_that_closes_without_answering(monkeypatch, capsys):
    client = MagicMock()
    client.__enter__.return_value = client
    client.makefile.return_value = io.BytesIO(b"")
    sockets = SimpleNamespace(AF_UNIX=1, socket=lambda _: client)
    monkeypatch.setattr(cli, "_path", lambda instance: instance)
    monkeypatch.setattr(cli, "_request", request)
    monkeypatch.setattr(cli, "socket", sockets)
    assert cli.main(["--json", "server", "status"]) == 1
    assert "without answering" in json.loads(capsys.readouterr().out)["error"]
    client.makefile.return_value = io.BytesIO(b'{"state": "Ready"}\n')
    assert cli.main(["--json", "server", "status"]) == 0


def test_failed_stop_reports_failure_and_allows_a_manual_retry(monkeypatch, capsys):
    args = cli._parser().parse_args(["server", "start"])
    status = dict(state="Ready", running=True)
    fake = Mock()
    fake.status.side_effect = lambda: status.copy()

    def stop():
        if status["state"] == "Ready":
            status.update(state="Failed", error="Shutdown not confirmed")
            raise RuntimeError(status["error"])
        status.update(state="Stopped", running=False, error="")

    fake.stop.side_effect = stop
    control, peer = Mock(), MagicMock()
    peer.recv.side_effect = [b"X", b"?", b"X"]
    control.accept.return_value = (peer, None)
    monkeypatch.setattr(cli, "_server", lambda args: fake)
    monkeypatch.setattr(cli, "_endpoint", lambda _: nullcontext(control))
    assert cli._serve(args, None, Mock()) == 0
    replies = [json.loads(c.args[0]) for c in peer.sendall.call_args_list]
    assert [r["state"] for r in replies] == ["Failed", "Failed", "Stopped"]
    assert replies[0]["running"] and not replies[-1]["running"]
    monkeypatch.setattr(cli, "_path", lambda _: None)
    monkeypatch.setattr(cli, "_request", lambda *_: replies[0])
    assert cli.main(["--json", "server", "stop"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "Shutdown not confirmed"


def test_group_files_are_read_as_utf8(monkeypatch, tmp_path, capsys):
    # Windows would read "Á" in its own code page and fail. Some editors add the mark.
    files = [tmp_path / name for name in ("shared", "separate")]
    for file in files:
        file.write_text('{"name": "Á"}', encoding="utf-8-sig")
    monkeypatch.setattr(aggregate, "compare_groups", lambda a, b: {"names": [a, b]})
    assert cli.main(["--json", "penalty", *map(str, files)]) == 0
    assert json.loads(capsys.readouterr().out)["names"] == [{"name": "Á"}] * 2


def test_managed_join_requires_stock_and_legacy_arguments_are_rejected(capsys):
    for argv in (
        ["join", "--controller", "127.0.0.1", "--bind", "127.0.0.1"],
        [*CLIENT, "--invite", "obsolete-secret"],
    ):
        with pytest.raises(SystemExit) as error:
            cli.main(argv)
        assert error.value.code == 2
        assert "obsolete-secret" not in capsys.readouterr().err


def test_native_client_uses_ip_without_stdin(monkeypatch):
    args = cli._parser().parse_args(CLIENT)
    mock = Mock(return_value={"outcome": "completed", "raw": []})
    monkeypatch.setattr(native, "run_ip", mock)
    monkeypatch.setattr(cli.sys, "stdin", None)
    output = []
    assert cli._client(args, output.append) == 0
    mock.assert_called_once()
    plan, cancel = mock.call_args.args
    assert plan == Plan(port=5202, bind="127.0.0.1", duration=2, rate=1, direction="sequential")
    assert isinstance(cancel, Event)
    assert output == [{"outcome": "completed"}]


def test_native_server_reports_exposure_and_responds_without_a_terminal(monkeypatch):
    args = cli._parser().parse_args(["server", "start"])
    server = Mock()
    server.status.side_effect = lambda: {
        "state": server.state,
        "running": server.state == "Ready",
    }
    server.state = "Idle"
    server.start.side_effect = lambda: setattr(server, "state", "Ready")
    server.stop.side_effect = lambda: setattr(server, "state", "Stopped")
    create = Mock(return_value=server)
    monkeypatch.setattr(native, "NativeServer", create)
    monkeypatch.setattr(cli, "open", forbidden, raising=False)
    control, peer = Mock(), MagicMock()
    peer.recv.side_effect = [b"?", b"X"]
    control.accept.return_value = (peer, None)
    monkeypatch.setattr(cli, "_endpoint", lambda _: nullcontext(control))
    events = []
    assert cli._serve(args, None, events.append) == 0
    create.assert_called_once_with(
        "127.0.0.1", 5202, seconds=120, max_duration=2, max_rate_mbps=1, advertise=True
    )
    assert "Any reachable native client" in events[0]["exposure"]
    replies = [json.loads(call.args[0]) for call in peer.sendall.call_args_list]
    assert [r["state"] for r in replies] == ["Ready", "Stopped"]
    assert [r["state"] for r in events] == ["Idle", "Ready", "Stopped"]
    assert all("invite" not in record for record in replies + events)


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no hang-up signal")
def test_closed_terminal_stops_the_server_but_nohup_does_not():
    before = signal.signal(signal.SIGHUP, signal.SIG_DFL)
    try:
        # Call the handler. A real signal would end the test run if none was set.
        with cancellation() as done:
            signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)
            assert done.is_set()
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_DFL
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        with cancellation() as done:
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            assert done.is_set()
    finally:
        signal.signal(signal.SIGHUP, before)


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no hang-up signal")
def test_closed_terminal_ends_a_managed_host(monkeypatch):
    from flow import host

    endpoint = Mock(status="Ready", listeners=[], expires=0, code="123456")
    endpoint.closed.is_set.return_value = False
    monkeypatch.setattr(host, "discover", Mock())
    monkeypatch.setattr(host, "Store", Mock())
    monkeypatch.setattr(host, "Endpoint", Mock(return_value=endpoint))
    monkeypatch.setattr(host.sys, "stdin", Mock(readline=lambda _: "invitation"))
    control = Mock()

    def hang_up():
        signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)
        raise TimeoutError

    control.accept.side_effect = hang_up
    args = cli._parser().parse_args(
        ["join", "--controller", "192.0.2.1", "--bind", "192.0.2.2", "--engine", "/fixture"]
        + ["--ticket-stdin"]
    )
    before = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    try:
        # The tests themselves may be running under nohup.
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        assert host.serve(args, control, lambda _: None) == 0
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    control.accept.assert_called_once()
    endpoint.close.assert_called()


def test_native_server_without_mdns(monkeypatch):
    create = Mock()
    monkeypatch.setattr(native, "NativeServer", create)
    cli._server(
        cli._parser().parse_args(["server", "start", "--bind", "192.0.2.5", "--no-mdns"])
    )
    assert create.call_args.kwargs["advertise"] is False


def test_cli_announces_registration_without_a_tcp_state_change(monkeypatch):
    args = cli._parser().parse_args(["server", "start", "--bind", "192.0.2.51"])
    server = Mock()
    server.status.side_effect = [
        {"state": "Idle"},
        {"state": "Ready", "running": True, "mdns": {"state": "pending"}},
        {"state": "Ready", "running": True, "mdns": {"state": "advertising"}},
        {"state": "Ready", "running": True, "mdns": {"state": "advertising"}},
        {"state": "Expired", "running": False},
        {"state": "Expired", "running": False},
    ]
    monkeypatch.setattr(native, "NativeServer", Mock(return_value=server))
    control = Mock()
    control.accept.side_effect = TimeoutError
    monkeypatch.setattr(cli, "_endpoint", lambda _: nullcontext(control))
    events = []
    assert cli._serve(args, None, events.append) == 0
    assert [e["mdns"]["state"] for e in events if e["state"] == "Ready"] == [
        "pending",
        "advertising",
    ]


def test_stock_is_explicit_and_keeps_old_defaults(monkeypatch):
    parser = cli._parser()
    with pytest.raises(ValueError, match="iPerf3"):
        cli._server(parser.parse_args(["server", "start", "--mode", "persistent"]))
    discover, create = Mock(), Mock()
    monkeypatch.setattr(cli, "discover", discover)
    monkeypatch.setattr(cli, "Server", create)
    cli._server(parser.parse_args(["server", "start", "--engine", "/trusted/iperf3"]))
    discover.assert_called_once_with("/trusted/iperf3")
    create.assert_called_once_with(
        discover.return_value, "127.0.0.1", 5201, "once", 300, max_duration=0, max_rate_mbps=0
    )
