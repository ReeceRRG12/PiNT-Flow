"""Offline command routing, privacy and guard checks. No live sockets or processes."""

import io
import json
from contextlib import nullcontext
from threading import Event
from unittest.mock import MagicMock, Mock

import pytest

from flow import cli, native, safety
from flow.model import Plan

CLIENT = ["client", "--host", "127.0.0.1", "--bind", "127.0.0.1"]
INVITE = "private-test-invitation"


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected live operation")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    for name in ("discover", "Server", "_endpoint", "_request", "_private_display", "_path"):
        monkeypatch.setattr(cli, name, forbidden)
    monkeypatch.setattr(native, "NativeServer", forbidden)
    monkeypatch.setattr(native, "run_native", forbidden)
    monkeypatch.setattr(cli, "_cancellation", lambda: nullcontext(Event()))


def test_native_doctor_never_probes_stock(capsys):
    assert cli.main(["--json", "doctor"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["engine"] == native.NAME
    assert data["port"] == 5202
    assert data["max_clients"] == 1
    assert data["live"] is False
    assert data["notice"] == safety.OFFLINE_NOTICE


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
def test_offline_guard_precedes_all_live_work(argv, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_read_invite", forbidden)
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


def test_managed_join_requires_stock_and_invite_cannot_be_an_argument(capsys):
    for argv in (
        ["join", "--controller", "127.0.0.1", "--bind", "127.0.0.1"],
        [*CLIENT, "--invite", INVITE],
    ):
        with pytest.raises(SystemExit) as error:
            cli.main(argv)
        assert error.value.code == 2
        assert INVITE not in capsys.readouterr().err


def test_native_client_defaults_and_private_input(monkeypatch):
    args = cli._parser().parse_args(CLIENT)
    mock = Mock(return_value={"outcome": "completed", "raw": []})
    monkeypatch.setattr(native, "run_native", mock)
    validate = Mock()
    monkeypatch.setattr(native, "validate_invite", validate)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(INVITE + "\n"))
    output = []
    assert cli._client(args, output.append) == 0
    validate.assert_called_once_with(INVITE)
    assert mock.call_args.args[:2] == (
        Plan(port=5202, bind="127.0.0.1", duration=2, rate=1, direction="sequential"),
        INVITE,
    )
    assert output == [{"outcome": "completed"}]


def test_native_server_invite_only_reaches_private_display(monkeypatch):
    args = cli._parser().parse_args(["server", "start"])
    server = Mock()
    server.status.side_effect = lambda: {
        "state": server.state,
        "running": server.state == "Ready",
        "invite": INVITE,
    }
    server.state = "Idle"
    server.start.side_effect = lambda: setattr(server, "state", "Ready")
    server.stop.side_effect = lambda: setattr(server, "state", "Stopped")
    create = Mock(return_value=server)
    monkeypatch.setattr(native, "NativeServer", create)
    terminal = io.StringIO()
    monkeypatch.setattr(cli, "_private_display", lambda: nullcontext(terminal))
    control, peer = Mock(), MagicMock()
    peer.recv.side_effect = [b"?", b"X"]
    control.accept.return_value = (peer, None)
    monkeypatch.setattr(cli, "_endpoint", lambda _: nullcontext(control))
    events = []
    assert cli._serve(args, None, events.append) == 0
    create.assert_called_once_with(
        "127.0.0.1", 5202, seconds=120, max_duration=2, max_rate_mbps=1
    )
    assert terminal.getvalue().count(INVITE) == 1
    replies = [json.loads(call.args[0]) for call in peer.sendall.call_args_list]
    assert [r["state"] for r in replies] == ["Ready", "Stopped"]
    assert [r["state"] for r in events] == ["Idle", "Ready", "Stopped"]
    assert all("invite" not in record for record in replies + events)
    assert INVITE not in json.dumps(replies + events)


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
