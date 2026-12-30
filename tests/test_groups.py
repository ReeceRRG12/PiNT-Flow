"""Managed group rules with inert devices. No sockets, engine or real transfer."""

import ctypes
import errno
import json
import os
import queue
import select
import ssl
import sys
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from flow import control, process, transport
from flow import endpoint as device_module
from flow import engine as engine_module
from flow.endpoint import Endpoint
from flow.model import Plan, new_run
from flow.network import ROAMED
from flow.storage import Store

PLAN = Plan(host="192.0.2.10", port=5201, rate=2, duration=10, direction="upload")
CLOCK = dict(method="minimum-rtt", samples=5, offset_ms=0, uncertainty_ms=1)


def test_disconnect_during_preflight_never_attempts_join(monkeypatch):
    ep = Endpoint(object(), Mock(), "Test desk", "", PLAN)
    monkeypatch.setattr(ep, "_info", lambda: ep.close(wait=False))
    dial = Mock(side_effect=AssertionError("Unexpected attempt"))
    monkeypatch.setattr(device_module, "join", dial)
    ep.connect("192.0.2.20", 5210, "placeholder")
    dial.assert_not_called()
    assert ep.closed.is_set() and ep.channel is None


@pytest.mark.parametrize("stage", ["before", "connect", "handshake", "ticket", "reply"])
@pytest.mark.parametrize("target", ["192.0.2.20", "fe80::1%3"])
def test_unbound_join_cancellation_never_sends_a_late_ticket(monkeypatch, stage, target):
    # Exercise the transport state transitions using inert endpoints only.
    import hashlib

    closed = threading.Event()
    sock, context, channel = Mock(), Mock(), Mock()
    fake_socket = Mock(socket=Mock(return_value=sock))
    monkeypatch.setattr(transport, "socket", fake_socket)
    monkeypatch.setattr(transport, "Channel", Mock(return_value=channel))
    context.wrap_socket.return_value = sock
    sock.connect_ex.return_value = 0
    sock.getpeercert.return_value = b"sample"
    pin = hashlib.sha256(b"sample").hexdigest()
    if stage == "before":
        closed.set()
    elif stage == "connect":
        sock.connect_ex.side_effect = lambda address: closed.set() or 0
    elif stage == "handshake":
        sock.do_handshake.side_effect = closed.set
    elif stage == "ticket":
        sock.getpeercert.side_effect = lambda **kw: closed.set() or b"sample"
    else:

        def no_reply(*args, **kwargs):
            closed.set()
            raise TimeoutError

        channel.receive.side_effect = no_reply
    with pytest.raises(ValueError, match="cancelled"):
        transport._pair(context, target, 5210, pin, "placeholder", "", closed)
    sock.bind.assert_not_called()
    fake_socket.create_connection.assert_not_called()
    if stage == "before":
        fake_socket.socket.assert_not_called()
    else:
        address = ("fe80::1", 5210, 0, 3) if ":" in target else (target, 5210)
        sock.connect_ex.assert_called_once_with(address)
        sock.close.assert_called_once()
    assert channel.send.call_count == int(stage == "reply")


@pytest.fixture
def controller(tmp_path, monkeypatch):
    gate = SimpleNamespace(port=5210, close=lambda: None)
    monkeypatch.setattr(control, "Gate", lambda *_: gate)
    # The monitor only contacts devices. These have no connection to lose.
    monkeypatch.setattr(control.Controller, "_monitor", lambda self: None)
    monkeypatch.setattr(control, "LEAD", 0.3)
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


@pytest.mark.parametrize("rejoined", [False, True])
def test_recover_retains_the_only_copy_after_a_disconnect(controller, monkeypatch, rejoined):
    (client,) = join_group(controller, names=("Laptop",))
    add_warning(client, "Local archive unavailable. disk full")
    with monkeypatch.context() as m:
        m.setattr(controller.store, "save", Mock(side_effect=ValueError("disk full")))
        controller.start(PLAN, [client.id], 100, "LAB-1", "Bench")
        controller.job.join(5)
        assert client.id in controller.unsaved
    client.info["state"] = "Missing"
    client.call = Mock(side_effect=ConnectionError("No longer connected"))
    if rejoined:
        # A pending connection cannot supply any details or be approved by Recover.
        replacement = device("client", "Replacement")
        replacement.id, replacement.approved = client.id, False
        replacement.info["state"] = "Pending"
        replacement.call = Mock()
        controller.members[client.id] = replacement
    controller.recover(client.id)
    client.call.assert_not_called()
    assert client.info["state"] == "Missing"
    if rejoined:
        replacement.call.assert_not_called()
        assert replacement.info["state"] == "Pending" and not replacement.approved
        assert controller.report["clients"][client.id]["name"] == "Laptop"
    assert not controller.unsaved and not controller.report["missing"]
    (row,) = controller.store.list_runs()
    assert row["id"] == controller.records[client.id]["id"]
    assert row["beacon_code"] == "LAB-1" and row["notes"] == "Bench"
    assert not any("not saved" in w for w in controller.report["warnings"])


def test_failed_preparation_drops_the_previous_groups_progress(controller):
    (client,) = join_group(controller, names=("Laptop",))
    controller.start(PLAN, [client.id], 100)
    controller.job.join(5)
    assert client.info["state"] == "Completed" and client.info["progress"]
    assert controller.report["server_clock"] == CLOCK
    controller.server.sync = Mock(side_effect=ConnectionError("No answer"))
    controller.start(PLAN, [client.id], 100)
    controller.job.join(5)
    assert controller.status == "Failed"
    assert controller.report["missing"] == [client.id]
    current = controller.report["clients"][client.id]
    assert current["run_id"] is None and current["state"] == "Ready"
    assert not client.info["progress"] and controller.report["server_clock"] is None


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


@pytest.mark.parametrize("server", [False, True])
def test_old_iperf3_cannot_join_a_two_way_group(tmp_path, server):
    old = engine_module.Engine("/usr/bin/iperf3", "iperf 3.9", frozenset(["--bidir"]))
    Endpoint(old, Store(tmp_path), "Wired host", "", PLAN, server=server)
    # Otherwise the whole group runs and every result is refused at the end.
    with pytest.raises(ValueError, match="iPerf3 3.11 or later"):
        plan = replace(PLAN, direction="bidir")
        Endpoint(old, Store(tmp_path), "Wired host", "", plan, server=server)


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


class Link:
    """One end of a control channel that never leaves this process."""

    address = "192.0.2.30"

    def __init__(self, inbox, outbox):
        self.inbox, self.outbox = inbox, outbox

    def send(self, message):
        self.outbox.put(json.dumps(message))

    def receive(self, timeout=15, *, limit=0):
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None
        if message is None:
            self.inbox.put(None)
            raise ConnectionError("Control channel closed")
        return json.loads(message)

    def close(self):
        self.inbox.put(None)
        self.outbox.put(None)


class Listener:
    def __init__(self, engine, host, port, *args, **kw):
        self.port, self.stops, self.stuck = port, 0, False

    def start(self):
        pass

    def stop(self):
        self.stops += 1
        if self.stuck:
            raise RuntimeError("Could not confirm iPerf3 shutdown.")


ENGINE = SimpleNamespace(
    path="/fixture/iperf3",
    version="iperf 3.22.2",
    flags=frozenset(),
    require=lambda *_: None,
    supports=lambda *_: False,
)


def measured(plan, *_, endpoint_id, outcome="completed", **kw):
    """Stand in for one finished iPerf3 run with the approved settings."""
    example = Path(__file__).parents[1] / "docs/integration/examples/simulated-client-a.json"
    fresh = new_run(plan, ENGINE)
    record = json.loads(example.read_text())
    record.update(id=fresh["id"], source="live", endpoint_id=endpoint_id, config=asdict(plan))
    return {**record, "outcome": outcome}


@pytest.fixture
def joined(controller, tmp_path, monkeypatch):
    """Join real devices to a real controller. Only the network and iPerf3 are stand-ins."""
    monkeypatch.setattr(
        device_module,
        "inspect_path",
        lambda host, *_, **kw: dict(interface="en0", kind="Wi-Fi", destination=host),
    )
    monkeypatch.setattr(device_module, "Server", Listener)
    monkeypatch.setattr(device_module, "run", measured)
    devices = []

    def join(name, plan=PLAN, store=None, **kw):
        host = {"name": "eth0", "kind": "Ethernet", "addresses": ["192.0.2.10", "2001:db8::10"]}
        monkeypatch.setattr(device_module, "interfaces", lambda: [host])

        def dial(*_, cancel):
            assert not cancel.is_set()
            here, there = queue.Queue(), queue.Queue()
            threading.Thread(
                target=controller._register, args=(Link(there, here),), daemon=True
            ).start()
            return Link(here, there)

        monkeypatch.setattr(device_module, "join", dial)
        found = Endpoint(ENGINE, store or Store(tmp_path / name), name, "", plan, **kw)
        devices.append(found)
        found.connect("192.0.2.20", 5210, "invitation")
        deadline = time.monotonic() + 5
        while found.store.endpoint not in controller.members and time.monotonic() < deadline:
            time.sleep(0.005)
        controller.approve(found.store.endpoint, found.code)
        return found

    yield join
    for found in devices:
        found.close()


def settled(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert condition()


def slow_to_stop(monkeypatch, seconds):
    """Every run now waits for a stop and then takes this long to end. Returns its start."""
    started = threading.Event()

    def interrupted(plan, engine, cancel, *_, **kw):
        started.set()
        cancel.wait(5)
        time.sleep(seconds)
        return measured(plan, outcome="cancelled", **kw)

    monkeypatch.setattr(device_module, "run", interrupted)
    return started


def run_group(controller, devices, plan=PLAN, **kw):
    controller.start(plan, [d.store.endpoint for d in devices], 100, **kw)
    controller.job.join(8)
    assert not controller.job.is_alive()


def test_stopping_a_group_keeps_what_each_client_measured(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    started, finishing = threading.Event(), threading.Event()

    def interrupted(plan, engine, cancel, *_, **kw):
        started.set()
        cancel.wait(5)
        # iPerf3 has to exit and the record has to be put together.
        finishing.set()
        time.sleep(0.6)
        return measured(plan, outcome="cancelled", **kw)

    monkeypatch.setattr(device_module, "run", interrupted)
    controller.start(PLAN, [client.store.endpoint], 100)
    assert started.wait(5)
    controller.cancel()
    assert finishing.wait(5) and client.status == "Stopping" and client.busy
    controller.job.join(8)
    held = controller.records[client.store.endpoint]
    assert (
        controller.status == "Stopped" and held["summaries"] and held["outcome"] == "cancelled"
    )
    assert controller.report["clients"][client.store.endpoint]["state"] == "Stopped"
    assert client.status == "Stopped" and not client.busy


def test_client_pressing_stop_still_hands_over_its_result(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    started = threading.Event()

    def interrupted(plan, engine, cancel, *_, **kw):
        started.set()
        cancel.wait(5)
        time.sleep(0.6)
        return measured(plan, outcome="cancelled", **kw)

    monkeypatch.setattr(device_module, "run", interrupted)
    controller.start(PLAN, [client.store.endpoint], 100)
    assert started.wait(5)
    client.cancel()
    controller.job.join(8)
    assert controller.status == "Partial" and len(controller.records) == 1


def test_stop_waits_as_long_as_a_client_can_need(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    # A route command, iPerf3 and a latency probe can take over 3 s to end between them.
    started = slow_to_stop(monkeypatch, 3.4)
    controller.start(PLAN, [client.store.endpoint], 100)
    assert started.wait(5)
    controller.cancel()
    controller.job.join(8)
    assert controller.status == "Stopped" and controller.records[client.store.endpoint]
    assert not controller.report["missing"] and not controller.unsaved


def test_client_that_is_slow_to_stop_stays_in_the_session(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    rid = client.store.endpoint
    monkeypatch.setattr(control, "STOPPING", 0.2)
    started = slow_to_stop(monkeypatch, 1)
    controller.start(PLAN, [rid], 100)
    assert started.wait(5)
    controller.cancel()
    controller.job.join(8)
    assert controller.status == "Stopped" and controller.report["missing"] == [rid]
    # It still answers, so it isn't Missing, and the page offers Recover for it.
    assert controller.members[rid].info["state"] == "Stopped" and rid in controller.unsaved
    assert "Laptop was still stopping" in controller.report["warnings"][-1]
    settled(lambda: not client.busy)
    controller.recover(rid)
    assert controller.records[rid]["summaries"] and not controller.report["missing"]
    assert not [w for w in controller.report["warnings"] if "still stopping" in w]
    assert len(controller.store.list_runs()) == 1 and not controller.unsaved
    monkeypatch.setattr(device_module, "run", measured)
    run_group(controller, [client])
    assert controller.status == "Completed", controller.warnings


def secure_pair():
    """Both ends of one established TLS connection, held in memory."""
    server, _ = transport._identity()
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.check_hostname, client.verify_mode = False, ssl.CERT_NONE
    up, down = ssl.MemoryBIO(), ssl.MemoryBIO()
    ends = (client.wrap_bio(down, up), server.wrap_bio(up, down, server_side=True))
    waiting = list(ends)
    while waiting:
        for end in waiting[:]:
            try:
                end.do_handshake()
                waiting.remove(end)
            except ssl.SSLWantReadError:
                pass
    return ends


def leave_error(code):
    """Do what Python does when it reports a lost connection. OpenSSL's copy stays behind."""
    try:
        name = "libcrypto-3.dll" if sys.platform == "win32" else ssl._ssl.__file__
        library = ctypes.CDLL(name)
        library.ERR_new()
        library.ERR_set_error(2, code, None)
    except (AttributeError, OSError):
        pytest.skip("This Python doesn't give access to OpenSSL's error list")


def test_lost_client_leaves_the_next_one_connected(monkeypatch):
    """Controller reads every client from one thread, and OpenSSL lists errors per thread."""
    near, far = secure_pair()

    def broken(_):
        leave_error(errno.EPIPE)
        raise BrokenPipeError(errno.EPIPE, "Broken pipe")

    def channel(recv):
        return transport.Channel(
            SimpleNamespace(
                getpeername=lambda: ("192.0.2.20", 5210),
                fileno=lambda: 3,
                recv=recv,
                shutdown=lambda how: None,
                close=lambda: None,
            )
        )

    body = b'{"progress":"measured"}'
    # The answer arrives while the channel is waiting for it.
    monkeypatch.setattr(
        select, "select", lambda *_: far.write(len(body).to_bytes(4, "big") + body)
    )
    lost, kept = channel(broken), channel(near.read)
    with pytest.raises(ConnectionError):
        lost.receive(1)
    assert kept.receive(1) == {"progress": "measured"}


def test_silent_client_is_still_missing_after_a_stop(controller):
    clients = join_group(controller)
    started, answer = threading.Event(), clients[1].call

    def silent(action, **kw):
        if action == "poll":
            started.set()
            assert controller.stop.wait(5)
            clients[1].info["state"] = "Missing"
            raise ConnectionError("Laptop B disconnected")
        return answer(action, **kw)

    clients[1].call = silent
    controller.start(PLAN, [c.id for c in clients], 100)
    assert started.wait(5)
    controller.cancel()
    controller.job.join(5)
    assert controller.report["missing"] == [clients[1].id] and not controller.unsaved
    assert clients[1].info["state"] == "Missing"


def test_managed_run_counts_as_busy_until_it_has_ended(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    started = slow_to_stop(monkeypatch, 0.6)
    controller.start(PLAN, [client.store.endpoint], 100)
    assert started.wait(5)
    controller.revoke(client.store.endpoint)
    settled(lambda: client.status == "Disconnected")
    # Client checks this before it starts a test of its own.
    assert client.busy
    settled(lambda: not client.busy)
    assert len(client.store.list_runs()) == 1


def test_disconnect_while_the_client_is_saving(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    saving, release = threading.Event(), threading.Event()
    save = client.store.save

    def delayed(record):
        saving.set()
        assert release.wait(5)
        return save(record)

    monkeypatch.setattr(client.store, "save", delayed)
    controller.start(PLAN, [client.store.endpoint], 100)
    try:
        assert saving.wait(5)
        client.close(wait=False)
        client.worker.join(2)
        assert not client.worker.is_alive() and client.closed.is_set()
        assert client.busy and client.result is None
    finally:
        release.set()
    settled(lambda: not client.busy)
    assert client.store.read(client.result["id"])["group_id"] == controller.group


def test_stop_before_the_test_begins_ends_at_once(controller, joined):
    client = joined("Laptop")
    client.status = "Armed"
    client.cancel()
    assert client.status == "Stopped"


@pytest.mark.parametrize(
    "typed, listed",
    [("2001:DB8::10", "2001:db8::10"), ("2001:db8:0:0:0:0:0:10", "2001:DB8:0::10")],
)
def test_group_accepts_any_way_of_writing_one_address(controller, joined, typed, listed):
    joined("Wired host", replace(PLAN, host=typed), server=True)
    client = joined("Laptop", replace(PLAN, host=listed))
    run_group(controller, [client], replace(PLAN, host="2001:db8::0010"))
    assert controller.status == "Completed", controller.warnings


def test_payload_size_only_matters_for_udp(controller, joined):
    joined("Wired host", replace(PLAN, payload=256), server=True)
    client = joined("Laptop", replace(PLAN, payload=200))
    run_group(controller, [client])
    assert controller.status == "Completed", controller.warnings
    udp = replace(PLAN, protocol="UDP", payload=256)
    other = Endpoint(ENGINE, controller.store, "Tablet", "", udp)
    other.status = "Ready"
    request = {k: getattr(replace(udp, payload=1200), k) for k in device_module.FIELDS}
    with pytest.raises(ValueError, match="exceeds local approval"):
        other._prepare({"group": str(uuid4()), "plan": request})


def test_group_results_keep_the_experiment_code(controller, joined):
    joined("Wired host", server=True)
    client = joined("Laptop")
    run_group(controller, [client], experiment=" LAB-1 ", notes="Bench")
    (row,) = controller.store.list_runs()
    saved = controller.store.read(row["id"])
    assert saved["beacon_code"] == "LAB-1" and saved["notes"] == "Bench"
    # The Client page builds the same identifier from the same code.
    assert saved["experiment_id"] == str(uuid5(NAMESPACE_URL, "network.experiment/1/LAB-1"))
    run_group(controller, [client], experiment="   ")
    assert controller.experiment == controller.group and not controller.code


def test_code_and_notes_reach_the_controllers_own_result(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("This computer", store=controller.store)
    run_group(controller, [client], experiment="LAB-1", notes="Bench")
    (row,) = controller.store.list_runs("lab-1")
    assert row["endpoint_id"] == controller.store.endpoint and row["notes"] == "Bench"
    # A busy archive is reported, and Recover adds them later.
    annotate = controller.store.annotate
    busy = Mock(side_effect=ValueError("Local archive error. database is locked"))
    monkeypatch.setattr(controller.store, "annotate", busy)
    run_group(controller, [client], experiment="LAB-2")
    assert controller.status == "Completed" and not controller.store.list_runs("lab-2")
    (note,) = controller.unsaved.values()
    assert "code and notes were not added" in note and note in controller.report["warnings"]
    monkeypatch.setattr(controller.store, "annotate", annotate)
    controller.recover(client.store.endpoint)
    assert len(controller.store.list_runs("lab-2")) == 1 and not controller.unsaved
    assert note not in controller.report["warnings"]


def test_result_is_handed_over_after_the_attempt_to_save_it(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("This computer", store=controller.store)
    save, saving = controller.store.save, []

    def locked(record):
        if not saving:
            saving.append(client.result)
            time.sleep(0.5)  # The controller asks about seven times a second.
            raise ValueError("Local archive error. database is locked")
        return save(record)

    monkeypatch.setattr(controller.store, "save", locked)
    run_group(controller, [client])
    # The controller then knows that this result isn't in History yet, and saves it.
    assert saving == [None] and len(controller.store.list_runs()) == 1
    held = controller.records[client.store.endpoint]
    assert "Local archive unavailable" in held["warnings"][-1]


def test_recovered_group_is_complete_after_a_finished_client_leaves(controller):
    clients = join_group(controller)
    answer = clients[1].call

    def lost(action, **kw):
        if action == "poll":
            raise ConnectionError("Laptop B disconnected")
        return answer(action, **kw)

    clients[1].call = lost
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    assert controller.status == "Partial" and len(controller.records) == 1
    clients[0].info["state"] = "Missing"
    controller.revoke(clients[1].id)
    with pytest.raises(ValueError, match="Approve the new connection"):
        controller.recover(clients[1].id)
    controller.members[clients[1].id] = clients[1]
    clients[1].info["state"] = "Ready"
    clients[1].approved = False
    with pytest.raises(ValueError, match="Approve the new connection"):
        controller.recover(clients[1].id)
    clients[1].approved = True
    controller.recover(clients[1].id)
    assert controller.status == "Completed" and not controller.report["missing"]
    assert {c["state"] for c in controller.report["clients"].values()} == {"Completed"}


def test_one_stuck_listener_does_not_leave_the_others_open(tmp_path):
    endpoint = Endpoint(ENGINE, Store(tmp_path), "Wired host", "", PLAN, server=True)
    first, second = endpoint.listeners = [Listener(ENGINE, "", p) for p in (5201, 5202)]
    first.stuck = True
    endpoint.status = "Prepared"
    endpoint.close()
    assert endpoint.closed.is_set() and endpoint.status == "Stopped"
    assert second.stops == 1 and endpoint.listeners == [first]
    first.stuck = False
    endpoint.cancel()
    assert first.stops == 2 and not endpoint.listeners


def test_managed_test_waits_for_this_computers_own_test(controller, joined):
    running = [True]
    joined("Wired host", server=True)
    client = joined("Laptop", other_test=lambda: running[0])
    run_group(controller, [client])
    assert controller.status == "Failed"
    assert "Laptop declined. This computer is running its own test" in controller.warnings[-1]
    assert not client.group  # Refused before anything was set up for it.
    # A test started between the two checks is still caught before any load.
    client.status, client.group, client.start_at = "Armed", "g", time.monotonic() + 9
    client.plan = PLAN
    with pytest.raises(ValueError, match="its own test"):
        client._dispatch({"action": "go", "group": "g"})
    running[0] = False
    client.status = "Ready"
    run_group(controller, [client])
    assert controller.status == "Completed", controller.warnings


def test_managed_test_waits_until_iperf3_has_stopped(controller, joined, lingering):
    joined("Wired host", server=True)
    client = joined("Laptop")
    with pytest.raises(process.StopError):
        process.stop(lingering)
    run_group(controller, [client])
    assert controller.status == "Failed" and not client.group
    assert f"declined. {process.STILL_RUNNING}" in controller.warnings[-1]
    assert "Retry" not in controller.warnings[-1]  # A headless client has no button.
    lingering.poll.return_value = -9
    run_group(controller, [client])
    assert controller.status == "Completed", controller.warnings


def test_long_approval_is_allowed_but_each_test_is_still_bounded(tmp_path):
    most = replace(
        PLAN, duration=600, warmup=10, idle=120, recovery=120, interval=0.25, streams=16
    )
    endpoint = Endpoint(ENGINE, Store(tmp_path), "Wired host", "", most, server=True)
    assert endpoint.allowed == most
    with pytest.raises(ValueError, match="Reduce duration, streams"):
        most.validate()
    with pytest.raises(ValueError, match="Reduce duration, streams"):
        device_module.limits(most, 1)


def test_latency_probe_cannot_use_up_another_clients_port():
    probe = replace(PLAN, probe=PLAN.host, probe_port=5203)
    with pytest.raises(ValueError, match="belongs to this group"):
        device_module.limits(probe, 3)
    assert device_module.limits(probe, 2) == probe
    assert device_module.limits(replace(probe, probe="192.0.2.99"), 3)


def test_client_probe_is_checked_against_the_whole_group(controller, joined):
    joined("Wired host", server=True)
    # This one was set up for a single port, so its own settings look fine.
    probe = replace(PLAN, probe=PLAN.host, probe_port=5202)
    first = joined("Laptop A", probe, slots=1)
    second = joined("Laptop B")
    run_group(controller, [first, second])
    assert controller.status == "Failed"
    assert "Laptop A declined. The latency probe's port" in controller.warnings[-1]
    run_group(controller, [first])
    assert controller.status == "Completed", controller.warnings


def test_each_client_protects_the_current_groups_ports(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    probe = replace(PLAN, probe="probe.example", probe_port=5203)
    # The first client only needs one local slot. The second accepts up to four.
    first = joined("Laptop A", probe, slots=1)
    second = joined("Laptop B", probe, slots=4)
    ports = {}

    def capture(plan, *args, **kwargs):
        ports[plan.port] = tuple(kwargs["group_ports"])
        return measured(plan, *args, **kwargs)

    monkeypatch.setattr(device_module, "run", capture)
    run_group(controller, [first, second])
    assert ports == {5201: (5201, 5202), 5202: (5201, 5202)}
    ports.clear()
    run_group(controller, [second])
    assert ports == {5201: (5201,)}


def test_client_refuses_a_different_group_base_even_when_its_slot_fits(controller, joined):
    server = joined("Wired host", server=True)
    first = joined("Laptop A")
    # 5202 is the right assignment for B, but its local pool would leave A unprotected.
    wrong = replace(PLAN, port=5202, probe=PLAN.host, probe_port=5201)
    second = joined("Laptop B", wrong)
    run_group(controller, [first, second])
    assert controller.status == "Failed"
    assert "Laptop B declined" in controller.warnings[-1]
    assert "base port" in controller.warnings[-1]
    assert not server.listeners and not first.result and not second.result


def test_old_controller_leaves_the_exact_group_base_unknown(controller, joined):
    client = joined("Laptop", replace(PLAN, port=5202, probe="probe.example", probe_port=5201))
    settings = {k: getattr(client.allowed, k) for k in device_module.FIELDS}
    request = {
        "plan": settings,
        "clock": CLOCK,
        "count": 2,
        "experiment": str(uuid4()),
        "group": str(uuid4()),
    }
    assert client._prepare(request)["ready"]
    # Either port beside the assigned one could be the other listener.
    assert tuple(client.group_ports) == (5201, 5202, 5203)
    client.cancel()
    by_ip = joined("Laptop B", replace(client.allowed, probe=PLAN.host))
    with pytest.raises(ValueError, match="belongs to this group"):
        by_ip._prepare(request)
    # Even a port within local approval must be a slot in this group.
    settings["port"] = 5204
    with pytest.raises(ValueError, match="group"):
        client._prepare({**request, "base_port": 5202, "group": str(uuid4())})


def test_mac_automatic_client_needs_binding_support_before_ready(joined, monkeypatch):
    client = joined("Laptop")
    monkeypatch.setattr("sys.platform", "darwin")
    flags = frozenset("-c -p -t -i -b -J -B".split())
    client.engine = engine_module.Engine("fake", "fixture", flags)
    request = {
        "plan": {k: getattr(client.allowed, k) for k in device_module.FIELDS},
        "clock": CLOCK,
        "count": 1,
        "experiment": str(uuid4()),
        "group": str(uuid4()),
    }
    with pytest.raises(ValueError, match="--bind-dev"):
        client._prepare(request)
    assert client.status != "Prepared"


def test_managed_client_keeps_its_selected_adapter(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    paths, runs = [], []

    def inspect(host, _, bind, *, expected_device):
        paths.append((bind, expected_device))
        return dict(interface=expected_device, kind="Wi-Fi", destination=host)

    def capture(plan, *args, **kwargs):
        runs.append(kwargs["expected_device"])
        return measured(plan, *args, **kwargs)

    monkeypatch.setattr(device_module, "inspect_path", inspect)
    monkeypatch.setattr(device_module, "run", capture)
    stock = Mock(return_value="")
    monkeypatch.setattr("flow.runner.stock_device", stock)
    client = joined("Laptop", replace(PLAN, bind="192.0.2.34"), expected_device="en1")
    run_group(controller, [client])
    assert controller.status == "Completed", controller.warnings
    assert paths == [("192.0.2.34", "en1")] * 2
    stock.assert_called_once_with("192.0.2.34", expected_device="en1")
    assert runs == ["en1"]


def test_controllers_own_probe_never_stops_a_group(controller, joined):
    joined("Wired host", server=True)
    clients = [joined("Laptop A"), joined("Laptop B")]
    # Its Client page may probe the server, but no device is ever sent that.
    run_group(controller, clients, replace(PLAN, probe=PLAN.host, probe_port=5202))
    assert controller.status == "Completed", controller.warnings


def test_approval_needs_the_code_that_was_checked(controller):
    peer = device("client", "Laptop")
    peer.info.update(state="Pending", code="222222")
    peer.expires, peer.approved = time.monotonic() + 60, False
    peer.call = Mock()
    controller.members[peer.id] = peer
    with pytest.raises(ValueError, match="joined again"):
        controller.approve(peer.id, "111111")
    assert not peer.approved and not peer.call.called
    controller.approve(peer.id, "222222")
    assert peer.approved


def test_expired_session_keeps_saying_so(controller):
    clients = join_group(controller)
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.closed.set()
    controller.status = "Expired"
    controller.stop.set()
    controller.job.join(5)
    assert controller.status == "Expired" and controller.report


def test_controller_load_is_measured_now(controller, monkeypatch):
    # Without an interval, psutil gives the average since it was last asked.
    monkeypatch.setattr(
        control.psutil, "cpu_percent", lambda interval=None: 99 if interval else 3
    )
    clients = join_group(controller)
    controller.start(PLAN, [c.id for c in clients], 100)
    controller.job.join(5)
    assert "Controller resources under pressure." in controller.report["warnings"]


def test_clock_a_day_out_is_explained(controller, joined, monkeypatch):
    joined("Wired host", server=True)
    client = joined("Laptop")
    now = time.time
    monkeypatch.setattr(
        device_module,
        "time",
        SimpleNamespace(time=lambda: now() - 90000, monotonic=time.monotonic),
    )
    run_group(controller, [client])
    assert controller.status == "Failed"
    # Either clock can be the wrong one, so this doesn't pick one.
    assert (
        "clocks on Wired host and this computer are more than a day" in controller.warnings[-1]
    )


@pytest.fixture
def gate(monkeypatch):
    """Pairing with a stand-in for its socket."""
    waits = queue.Queue()

    def accept():
        time.sleep(0.01)
        raise waits.get_nowait() if waits.qsize() else TimeoutError

    listener = SimpleNamespace(
        accept=accept,
        close=lambda: None,
        settimeout=lambda _: None,
        getsockname=lambda: ("192.0.2.20", 5210),
    )
    monkeypatch.setattr(transport, "require_live", lambda: None)
    monkeypatch.setattr(transport.socket, "create_server", lambda *_, **kw: listener)
    found = transport.Gate("192.0.2.20", 5210, lambda _: None)
    found.fail = waits.put
    yield found
    found.close()


def test_one_failed_connection_does_not_end_pairing(gate):
    for code in (errno.ECONNABORTED, errno.EMFILE):
        gate.fail(OSError(code, "fixture"))
    time.sleep(0.7)
    assert gate._thread.is_alive()
    gate._closed = True
    gate.fail(OSError(errno.EBADF, "closed"))
    gate._thread.join(1)
    assert not gate._thread.is_alive()


def test_used_invitation_is_recognised(gate):
    invitation = gate.invite()
    assert gate.unused(invitation) and not gate.unused("") and not gate.unused("x.y")
    # Pairing takes the ticket out, whichever device presents it.
    gate._tickets.pop(invitation.partition(".")[2])
    assert not gate.unused(invitation)
    assert not gate.unused(gate.invite(1e-9))


@pytest.mark.parametrize("system", ["darwin", "linux", "win32"])
@pytest.mark.parametrize("name", ["EHOSTUNREACH", "ENETUNREACH", "EACCES", "EADDRNOTAVAIL"])
def test_failed_cancellable_join_gives_the_systems_reason(monkeypatch, system, name):
    code, sock = getattr(errno, name), Mock()
    sock.connect_ex.return_value = code
    monkeypatch.setattr(transport, "socket", Mock(socket=Mock(return_value=sock)))
    monkeypatch.setattr("sys.platform", system)
    monkeypatch.setattr("ctypes.FormatError", lambda n: f"System {n}", raising=False)
    with pytest.raises(ConnectionError) as shown:
        transport._pair(
            Mock(), "192.0.2.20", 5210, "a" * 64, "placeholder", "", threading.Event()
        )
    # os.strerror doesn't know Windows socket errors.
    reason = f"System {code}" if system == "win32" else os.strerror(code)
    assert str(shown.value) == f"Cannot reach 192.0.2.20 on port 5210. {reason}"
    sock.close.assert_called_once()


@pytest.mark.parametrize(
    "error, reason",
    [
        (TimeoutError("timed out"), "No answer from 192.0.2.20 on port 5210."),
        (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "Nothing is listening at"),
        (OSError(errno.EHOSTUNREACH, "No route to host"), "Cannot reach .* No route to host"),
    ],
)
def test_failed_join_says_what_to_check(monkeypatch, error, reason):
    monkeypatch.setattr(transport, "require_live", lambda: None)
    monkeypatch.setattr(transport.socket, "create_connection", Mock(side_effect=error))
    invitation = "a" * 64 + "." + "b" * 43
    with pytest.raises(ConnectionError, match=reason) as shown:
        transport.join("192.0.2.20", 5210, invitation)
    assert "b" * 43 not in str(shown.value)
    with pytest.raises(ValueError, match="Copy the whole line"):
        transport.join("192.0.2.20", 5210, invitation[:-1])
