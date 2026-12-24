"""Managed group rules with inert devices. No sockets, engine or real transfer."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from flow import control
from flow.endpoint import Endpoint
from flow.model import Plan, new_run
from flow.network import ROAMED
from flow.storage import Store

PLAN = Plan(host="192.0.2.10", port=5201, rate=2, duration=10, direction="upload")
CLOCK = dict(method="minimum-rtt", samples=5, offset_ms=0, uncertainty_ms=1)


@pytest.fixture
def controller(tmp_path, monkeypatch):
    gate = SimpleNamespace(port=5210, close=lambda: None)
    monkeypatch.setattr(control, "Gate", lambda *_: gate)
    # The monitor only contacts devices. These have no connection to lose.
    monkeypatch.setattr(control.Controller, "_monitor", lambda self: None)
    session = control.Controller("192.0.2.20", 5210, Store(tmp_path))
    yield session
    session.close()


def device(role, name):
    info = dict(role=role, state="Ready", kind="Ethernet", name=name, label="", progress="")
    peer = SimpleNamespace(id=str(uuid4()), approved=True, info=info, ch=Mock(), clock=CLOCK)
    peer.sync = lambda: None
    return peer


def finished(group, peer, settings, planned):
    """One completed client result that matches the approved group settings."""
    example = Path(__file__).parents[1] / "docs/integration/examples/simulated-client-a.json"
    record = json.loads(example.read_text())
    fresh = new_run(PLAN, SimpleNamespace(version="iperf 3.22.2"))
    record.update(
        id=fresh["id"],
        source="live",
        endpoint_id=peer.id,
        group_id=group["group"],
        experiment_id=group["experiment"],
        clock=CLOCK,
        label="",
        config={**record["config"], **settings, "repetitions": 1},
        planned_controller_utc_s=planned,
    )
    return record


def join_group(session, names=("Laptop A", "Laptop B")):
    """Answer the controller as well-behaved devices would."""
    server = device("server", "Wired host")
    clients = [device("client", name) for name in names]
    group = {}

    def answer(peer, action, **kw):
        if action == "prepare":
            peer.settings = kw["plan"]
            group.update(group=kw["group"], experiment=kw["experiment"])
            return {
                "ready": True,
                "ports": [5201 + i for i in range(len(clients))] if peer is server else [],
            }
        if action == "arm":
            peer.planned = kw["at"]
        if action in ("poll", "recover"):
            if getattr(peer, "result", {}).get("group_id") != group["group"]:
                peer.result = finished(group, peer, peer.settings, peer.planned)
            record = json.loads(json.dumps(peer.result))
            return {"state": "Completed", "progress": "measured", "record": record}
        return {"ok": True}

    for peer in (server, *clients):
        peer.call = lambda action, peer=peer, **kw: answer(peer, action, **kw)
        session.members[peer.id] = peer
    return clients


def add_warning(client, text):
    call = client.call

    def answer(action, **kw):
        reply = call(action, **kw)
        if "record" in reply:
            reply["record"]["warnings"] = [text]
        return reply

    client.call = answer


def test_failed_save_keeps_the_client_in_the_group(controller, monkeypatch):
    clients = join_group(controller)
    save = controller.store.save

    def refuse_first(record):
        if record["endpoint_id"] == clients[0].id:
            raise ValueError("Local archive error. database is locked")
        return save(record)

    monkeypatch.setattr(controller.store, "save", refuse_first)
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    assert controller.status == "Completed", controller.warnings
    assert not controller.report["missing"] and len(controller.records) == 2
    assert [c.info["state"] for c in clients] == ["Completed", "Completed"]
    assert len(controller.store.list_runs()) == 1
    (note,) = [w for w in controller.report["warnings"] if "not saved" in w]
    assert "Laptop A" in note and "database is locked" in note
    assert "or on that client" not in note
    # Recover saves it once the archive works again. A client that rejoined is Ready.
    monkeypatch.setattr(controller.store, "save", save)
    clients[0].info["state"] = "Ready"
    for _ in range(2):
        controller.recover(clients[0].id)
        assert len(controller.store.list_runs()) == 2 and not controller.unsaved
        assert controller.status == clients[0].info["state"] == "Completed"
        assert not [w for w in controller.report["warnings"] if "not saved" in w]


def test_group_says_when_neither_end_saved_a_result(controller, monkeypatch):
    clients = join_group(controller)
    add_warning(clients[0], "Local archive unavailable. disk full")
    monkeypatch.setattr(controller.store, "save", Mock(side_effect=ValueError("disk full")))
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    notes = [w for w in controller.report["warnings"] if "not saved" in w]
    assert ["or on that client" in w for w in notes] == [True, False]
    # A failed retry replaces the note instead of adding another.
    controller.recover(clients[0].id)
    assert len([w for w in controller.report["warnings"] if "not saved" in w]) == 2


@pytest.mark.parametrize("lost", [False, True])
def test_controller_computer_as_a_client(controller, lost):
    clients = join_group(controller)
    del controller.members[clients[0].id]
    clients[0].id = controller.store.endpoint
    controller.members[clients[0].id] = clients[0]
    add_warning(clients[0], "Local archive unavailable. locked" if lost else "Steady")
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    assert controller.status == "Completed", controller.warnings
    # The client side has already saved its own run here, unless that failed.
    assert len(controller.store.list_runs()) == 1 + lost


def test_one_run_cannot_stand_for_two_clients(controller):
    clients = join_group(controller)
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    first, second = (controller.records[c.id] for c in clients)
    del controller.records[clients[1].id]
    with pytest.raises(ValueError, match="Conflicting"):
        controller._accept(clients[1], {**second, "id": first["id"]})


def test_group_report_names_a_client_that_roamed(controller):
    clients = join_group(controller)
    add_warning(clients[1], ROAMED)
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    assert controller.status == "Completed", controller.warnings
    roamed = [w for w in controller.report["warnings"] if "roaming" in w]
    assert roamed == [f"Laptop B: {ROAMED}"]
    # These stand-in results carry no engine timing, so the reason names both clients.
    reason = controller.report["directions"]["upload"]["reason"]
    assert "Laptop A unknown, Laptop B unknown" in reason


def test_group_needs_enough_of_the_session_left(controller):
    clients = join_group(controller)
    ids = [c.id for c in clients]
    controller.expires = time.monotonic() + PLAN.estimate + 20
    with pytest.raises(ValueError, match="Close the session and create a new one"):
        controller.start(PLAN, ids, 100)
    assert controller.job is None and controller.status == "Listening"
    controller.expires = time.monotonic() + PLAN.estimate + 30
    controller.start(PLAN, ids, 100)
    controller.job.join(5)
    assert controller.status == "Completed", controller.warnings


def test_device_outlasts_a_controller_waiting_for_silent_ones(tmp_path):
    engine = SimpleNamespace(version="fixture", flags=frozenset())
    endpoint = Endpoint(engine, Store(tmp_path), "Laptop", "", PLAN)
    # Four silent devices at 4 s each and a two second monitor pause.
    quiet, replies = 4 * 4 + 2, []

    class Channel:
        def receive(self, timeout):
            if timeout < quiet or replies:
                raise TimeoutError
            return {"action": "ping"}

        send = staticmethod(replies.append)

        def close(self):
            pass

    endpoint.channel = Channel()
    endpoint._listen()
    assert len(replies) == 1 and "wall" in replies[0]
    assert endpoint.closed.is_set() and endpoint.status == "Disconnected"
