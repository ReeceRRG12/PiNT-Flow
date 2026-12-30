import queue
import socket
import threading
import time

import pytest

from flow.transport import Gate, join

HOST = "127.0.0.1"


@pytest.fixture
def pair(live_io):
    peers = queue.Queue()
    gate = Gate(HOST, 0, peers.put)
    try:
        yield gate, peers
    finally:
        gate.close()


def test_approve_once_and_revoke(pair):
    gate, peers = pair
    ticket = gate.invite()
    endpoint = join(HOST, gate.port, ticket)
    try:
        peer = peers.get(timeout=3)
        assert peer.address == HOST and peer._sock.version() == "TLSv1.3"
        with pytest.raises(ValueError) as error:
            join(HOST, gate.port, ticket)
        assert ticket.split(".")[1] not in str(error.value)
        with pytest.raises(TimeoutError):
            peer.receive(0.02)
        endpoint.send({"event": "data", "samples": "x" * 130000})
        endpoint.send({"event": "end"})
        assert len(peer.receive()["samples"]) == 130000
        assert peer.receive() == {"event": "end"}
        peer.send({"ok": True})
        assert endpoint.receive() == {"ok": True}
        gate.close()
        with pytest.raises(ConnectionError):
            endpoint.receive(1)
        with pytest.raises(ValueError):
            gate.invite()
    finally:
        endpoint.close()


def test_wrong_pin_expiry_and_denial(pair):
    gate, peers = pair
    invitation = gate.invite()
    pin, token = invitation.split(".")
    refused = "refused this invitation. Each one works once"
    for invalid, reason in (
        ("f" * 64 + "." + token, f"isn't from the session at {HOST}"),
        (pin + "." + "a" * 43, refused),
        ("junk", "isn't a complete invitation"),
    ):
        with pytest.raises(ValueError, match=reason):
            join(HOST, gate.port, invalid)
    expired = gate.invite(0.01)
    time.sleep(0.04)
    with pytest.raises(ValueError, match=refused):
        join(HOST, gate.port, expired)
    assert peers.empty()
    client = join(HOST, gate.port, invitation)
    peers.get(timeout=1).close()
    with pytest.raises(ConnectionError):
        client.receive(1)
    client.close()


def test_lost_client_leaves_the_next_one_connected(pair):
    """Controller reads every client from one thread, and OpenSSL lists errors per thread."""
    gate, peers = pair
    ends = []
    try:
        for _ in range(2):
            ends.append(join(HOST, gate.port, gate.invite()))
            ends.append(peers.get(timeout=3))
        lost, first, kept, second = ends
        lost.close()
        time.sleep(0.1)
        first.send({"action": "poll"})
        time.sleep(0.1)
        # Take the reset, so the read finds the close first. In use, that depends on timing.
        first._sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        with pytest.raises(ConnectionError):
            first.receive(1)
        threading.Timer(0.2, kept.send, [{"progress": "measured"}]).start()
        assert second.receive(3) == {"progress": "measured"}
    finally:
        for end in ends:
            end.close()


def test_frame_bounds(pair):
    gate, peers = pair
    client = join(HOST, gate.port, gate.invite())
    try:
        peer = peers.get(timeout=1)
        with pytest.raises(ValueError):
            client.send({"x": float("nan")})
        with pytest.raises(ValueError):
            client.send({"x": "x" * (8 << 20)})
        client._sock.send((9 << 20).to_bytes(4, "big"))
        with pytest.raises(ConnectionError):
            peer.receive(1)
    finally:
        client.close()
