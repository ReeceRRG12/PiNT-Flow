"""Exercise the actual zeroconf packet encoder, probes and goodbyes without sockets."""

import asyncio
import selectors
import socket
import sys
import threading
import time
from contextlib import nullcontext
from unittest.mock import Mock, patch

import pytest

from flow import discovery, safety
from flow.brand import VERSION
from flow.native import NativeServer
from flow.native_protocol import Terms

# On Linux, ifaddr looks up libc through ldconfig at import time. Use the
# process's own symbols for this test to keep the no-subprocess guard intact.
with (
    patch("ctypes.util.find_library", return_value=None)
    if sys.platform.startswith("linux")
    else nullcontext()
):
    from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, IPVersion, _core
    from zeroconf.const import _CLASS_IN, _FLAGS_QR_QUERY, _TYPE_PTR

BIND = "192.0.2.51"
SPEED = Terms("sequential", 10, 0)
LIMITED = Terms("sequential", 4, 1_234_567)
TYPE = "_pint-flow._tcp.local."


def test_native_service_contract():
    speed = discovery.service_info(BIND, 5202, SPEED)
    assert speed.name == f"PiNT Flow 192-0-2-51 (5202).{TYPE}"
    assert speed.server == "pint-flow-192-0-2-51-5202.local."
    assert speed.parsed_addresses() == [BIND] and speed.port == 5202
    assert speed.decoded_properties == {
        "txtvers": "1",
        "version": VERSION,
        "mode": "speed",
        "wire": "2",
        "seconds": "10",
    }
    limited = discovery.service_info(BIND, 5312, LIMITED)
    assert limited.name != speed.name and limited.server != speed.server
    assert limited.parsed_addresses() == [BIND] and limited.port == 5312
    assert limited.decoded_properties == {
        "txtvers": "1",
        "version": VERSION,
        "mode": "limited",
        "wire": "1",
        "seconds": "4",
        "max_bps": "1234567",
    }


def test_no_publication_offline_on_loopback_or_when_disabled(monkeypatch):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    with pytest.raises(ValueError, match="Offline"):
        discovery.Advertisement(BIND, 5202, SPEED, enabled=True).start()
    for server in [NativeServer("127.0.0.1"), NativeServer(BIND, advertise=False)]:
        server._mdns.start()
        assert server._mdns.status() == {"state": "off"}
        assert server._mdns._thread is None
    with pytest.raises(ValueError, match="mDNS"):
        NativeServer(BIND, advertise="false")


@pytest.fixture
def packets(monkeypatch):
    # asyncio normally uses a socket pair for cross-thread wakeups. Substitute
    # an Event and a selector that never polls any real descriptors.
    wake = threading.Event()
    reader, writer = Mock(), Mock()
    reader.fileno.return_value = 10
    writer.send.side_effect = lambda data: wake.set()
    monkeypatch.setattr(socket, "socketpair", lambda: (reader, writer))
    transport = Mock()
    fake = transport.get_extra_info.return_value
    fake.family = socket.AF_INET
    fake.getsockname.return_value = (BIND, 5353)
    create = Mock(return_value=(None, [fake]))
    monkeypatch.setattr(_core, "create_sockets", create)

    def poll(timeout):
        wake.wait(timeout)
        wake.clear()
        return []

    def loop_factory():
        selector = selectors.SelectSelector()
        selector.select = poll
        loop = asyncio.SelectorEventLoop(selector)

        async def endpoint(factory, *, sock):
            listener = factory()
            listener.connection_made(transport)
            transport.receive = lambda packet: loop.call_soon_threadsafe(
                listener.datagram_received, packet, ("192.0.2.50", 5353)
            )
            return transport, listener

        loop.create_datagram_endpoint = endpoint
        return loop

    def run(coro):
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(coro)

    monkeypatch.setattr(asyncio, "run", run)
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(_core, "_PROBE_RANDOM_DELAY_INTERVAL", (0, 0))
    for name in ("_CHECK_TIME", "_REGISTER_TIME", "_UNREGISTER_TIME"):
        monkeypatch.setattr(_core, name, 5)
    return create, transport


def test_publishes_only_selected_interface_then_withdraws(packets):
    create, transport = packets
    ad = discovery.Advertisement(BIND, 5312, LIMITED, enabled=True)
    ad.start()
    try:
        deadline = time.monotonic() + 2
        while ad.status()["state"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.005)
        assert ad.status() == {
            "state": "advertising",
            "type": TYPE,
            "instance": "PiNT Flow 192-0-2-51 (5312)",
            "host": "pint-flow-192-0-2-51-5312.local.",
        }
        # A browser starting after all unsolicited announcements still needs
        # the complete endpoint, without connecting to the single-use port.
        reply = threading.Event()
        transport.sendto.side_effect = lambda *_: reply.set()
        query = DNSOutgoing(_FLAGS_QR_QUERY)
        query.add_question(DNSQuestion(TYPE, _TYPE_PTR, _CLASS_IN))
        transport.receive(query.packets()[0])
        assert reply.wait(2)
        response = DNSIncoming(transport.sendto.call_args.args[0])
        assert response.is_response()
    finally:
        ad.withdraw()
        ad.join()
    create.assert_called_once_with([BIND], False, IPVersion.V4Only, apple_p2p=False)
    assert ad.status() == {"state": "off"} and not ad._thread.is_alive()
    assert transport.close.called
    info = discovery.service_info(BIND, 5312, LIMITED)
    answers = []
    for call in transport.sendto.call_args_list:
        packet, destination = call.args
        assert destination == ("224.0.0.251", 5353)
        decoded = DNSIncoming(packet)
        assert decoded.valid
        if decoded.is_response():
            answers.append(decoded.answers())
    assert len(answers) >= 2
    for records in (answers[0], response.answers(), answers[-1]):
        assert info.dns_pointer() in records
        assert info.dns_service() in records
        assert info.dns_text() in records
        assert [rr.address for rr in records if rr.type == 1] == [socket.inet_aton(BIND)]
    assert {r.ttl for r in answers[0]} == {30}
    assert {r.ttl for r in response.answers()} == {30}
    assert {r.ttl for r in answers[-1]} == {0}


@pytest.mark.parametrize("missing", [True, False])
def test_registration_failure_falls_back_to_ip(packets, missing):
    create, transport = packets
    if missing:
        create.return_value = (None, [])
    else:
        create.side_effect = PermissionError("Blocked multicast")
    ad = discovery.Advertisement(BIND, 5202, SPEED, enabled=True)
    ad.start()
    ad._thread.join(timeout=2)
    assert ad.status() == {"state": "unavailable"}
    ad.withdraw()
    ad.join()
    transport.sendto.assert_not_called()


def test_withdraw_during_probing_cancels_registration(packets, monkeypatch):
    _, transport = packets
    first_probe = threading.Event()
    transport.sendto.side_effect = lambda *_: first_probe.set()
    monkeypatch.setattr(_core, "_CHECK_TIME", 1000)
    ad = discovery.Advertisement(BIND, 5202, SPEED, enabled=True)
    ad.start()
    try:
        assert first_probe.wait(1)
    finally:
        ad.withdraw()
        ad.join()
    assert transport.close.called
    assert all(DNSIncoming(c.args[0]).is_query() for c in transport.sendto.call_args_list)


def test_withdraw_during_announcement_cancels_repeats(packets, monkeypatch):
    _, transport = packets
    responses = []
    announced = threading.Event()

    def capture(packet, destination):
        message = DNSIncoming(packet)
        if message.is_response():
            responses.append(message.answers()[0].ttl)
            announced.set()

    transport.sendto.side_effect = capture
    monkeypatch.setattr(_core, "_REGISTER_TIME", 1000)
    ad = discovery.Advertisement(BIND, 5202, SPEED, enabled=True)
    ad.start()
    try:
        assert announced.wait(1)
    finally:
        ad.withdraw()
        ad.join()
    assert responses[0] == 30 and set(responses[1:]) == {0}
    assert transport.close.called
