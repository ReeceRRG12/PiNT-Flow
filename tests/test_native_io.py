"""Model the OS boundary with stand-ins only, including permission and listener races."""

import errno
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
from dataclasses import replace
from unittest.mock import MagicMock, Mock

import pytest

from flow import native, network, safety
from flow import native_io as io
from flow import native_protocol as protocol
from flow.model import Plan

SOURCE, HOST = "192.0.2.50", "192.0.2.51"
PLAN = Plan(host=HOST, bind=SOURCE, port=native.PORT, duration=2, rate=1)
PIN = hashlib.sha256(b"server").hexdigest()


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr(io, "Advertisement", Mock())
    fake = MagicMock()
    fake.__enter__.return_value = fake
    fake.getsockname.return_value = (SOURCE, 54321)
    fake.getpeername.return_value = (HOST, 5202)
    fake.connect_ex.return_value = 0
    fake.getsockopt.return_value = 3
    monkeypatch.setattr(network, "_index", lambda _: 3)
    monkeypatch.setattr(network, "_output", Mock(return_value="interface: en0"))
    context = MagicMock()
    tls = context.wrap_socket.return_value.__enter__.return_value
    tls.getpeercert.return_value = b"server"
    monkeypatch.setattr(socket, "socket", Mock(return_value=fake))
    monkeypatch.setattr(
        socket, "getaddrinfo", Mock(side_effect=AssertionError("Unexpected DNS"))
    )
    monkeypatch.setattr(io, "client_context", lambda: context)
    monkeypatch.setattr(io, "_identity", lambda: (context, PIN))
    monkeypatch.setattr(io.sys, "platform", "darwin")
    monkeypatch.setattr(
        io.select, "select", Mock(side_effect=AssertionError("Unexpected select"))
    )
    monkeypatch.setattr(network, "selected_device", Mock(return_value="en0"))
    monkeypatch.setattr(
        network,
        "native_path",
        Mock(
            return_value={
                "interface": "en0",
                "source": SOURCE,
                "destination": HOST,
                "warnings": [],
            }
        ),
    )
    monkeypatch.setattr(network, "verify_device", Mock())
    monkeypatch.setattr(network, "bind_device", Mock())
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    return fake, context, tls


def check_failure(result):
    assert result["outcome"] == "failed" and not result["summaries"]
    assert result["phases"][0]["name"] == "setup" and len(result["phases"]) == 1
    assert PIN not in json.dumps(result)


@pytest.mark.parametrize(
    "response", [errno.EACCES, errno.EPERM, errno.ENETUNREACH, errno.ETIMEDOUT]
)
def test_mac_permission_or_route_failure_does_not_retry(transport, response):
    sock, context, _ = transport
    sock.connect_ex.return_value = response
    result = native.run_ip(PLAN, threading.Event())
    check_failure(result)
    assert "Local Network" in result["warnings"][-1]
    network.bind_device.assert_called_once_with(sock, "en0", SOURCE)
    sock.bind.assert_called_once_with((SOURCE, 0))
    sock.connect_ex.assert_called_once_with((HOST, 5202))
    sock.__exit__.assert_called_once()
    context.wrap_socket.assert_not_called()
    socket.socket.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)


@pytest.mark.parametrize(
    "route",
    [
        "",
        "interface: en1",
        "interface: en0\nflags: <REJECT>",
        "interface: en0\nflags: <BLACKHOLE>",
    ],
)
def test_mac_native_requires_a_scoped_route_before_opening_tcp(transport, route):
    sock, context, _ = transport
    network._output.return_value = route
    sock.connect_ex.return_value = errno.EHOSTUNREACH
    result = native.run_ip(PLAN, threading.Event())
    check_failure(result)
    socket.socket.assert_not_called()
    network._output.assert_called_once_with(
        "/sbin/route", "-n", "get", "-inet", "-ifscope", "en0", HOST
    )
    assert "route" in result["warnings"][-1]
    context.wrap_socket.assert_not_called()


@pytest.mark.parametrize("fault", ["scope", "cleared", "read error", "source"])
def test_mac_native_checks_the_bound_socket_before_connect(transport, fault):
    sock, context, _ = transport
    sock.connect_ex.return_value = errno.EHOSTUNREACH
    if fault == "source":
        sock.getsockname.return_value = ("192.0.2.49", 54321)
    elif fault == "read error":
        sock.getsockopt.side_effect = OSError("scope unavailable")
    else:
        sock.getsockopt.return_value = 0 if fault == "cleared" else 5
    result = native.run_ip(PLAN, threading.Event())
    check_failure(result)
    sock.bind.assert_called_once_with((SOURCE, 0))
    sock.connect_ex.assert_not_called()
    sock.__exit__.assert_called_once()
    context.wrap_socket.assert_not_called()


@pytest.mark.parametrize("reason", ["cancel", "delay", "link", "denied", "mismatch"])
def test_pending_connection_never_moves_to_measurement(transport, monkeypatch, reason):
    sock, context, _ = transport
    sock.connect_ex.return_value = errno.EINPROGRESS
    sock.getsockopt.side_effect = [3, errno.EPERM if reason == "denied" else 0]
    sock.getsockname.side_effect = [(SOURCE, 54321), ("192.0.2.49", 54321)]
    cancel = threading.Event()
    now = [1.0]
    clock = Mock()
    clock.time = clock.monotonic = lambda: now[0]
    real_guard = protocol.Guard
    monkeypatch.setattr(protocol, "Guard", lambda *args: real_guard(*args, clock=clock))

    def select(read, write, errors, timeout):
        assert write == [sock] and timeout <= 0.1
        if reason == "cancel":
            cancel.set()
        elif reason == "delay":
            now[0] += 6
        elif reason == "link":
            network.verify_device.side_effect = ValueError("source disappeared")
        return [], [sock], []

    monkeypatch.setattr(io.select, "select", select)
    result = native.run_ip(PLAN, cancel)
    if reason == "cancel":
        assert result["outcome"] == "cancelled"
    else:
        check_failure(result)
        assert (f"No answer from {HOST}" in result["warnings"][-1]) == (reason == "delay")
    context.wrap_socket.assert_not_called()
    sock.connect_ex.assert_called_once()
    sock.__exit__.assert_called_once()


def test_rejected_terms_never_send_payload(transport):
    _, _, tls = transport
    tls.send.side_effect = lambda data: len(data)
    tls.recv.return_value = b"N" + bytes(protocol._TERMS.size)
    result = native.run_ip(PLAN, threading.Event())
    tls.getpeercert.assert_not_called()
    check_failure(result)
    tls.send.assert_called_once()
    assert len(tls.send.call_args.args[0]) == protocol._REQUEST.size


@pytest.mark.parametrize("fault", ["listen", "scope", "bind", "identity"])
def test_new_listener_failure_retires_ticket(monkeypatch, transport, fault):
    sock, _, _ = transport
    server = native.NativeServer(SOURCE)
    if fault == "identity":
        monkeypatch.setattr(io, "_identity", Mock(side_effect=OSError("identity failed")))
    elif fault == "scope":
        network.bind_device.side_effect = OSError("unsupported")
    else:
        getattr(sock, fault).side_effect = OSError("busy")
    with pytest.raises(OSError):
        server.start()
    status = server.status()
    assert status["state"] == "Failed" and not status["running"] and "invite" not in status
    io.Advertisement.return_value.start.assert_not_called()
    if fault != "identity":
        sock.close.assert_called_once()
    server.stop()
    with pytest.raises(RuntimeError):
        server.start()


def test_server_cancellation_during_startup(transport, monkeypatch):
    started, release = threading.Event(), threading.Event()
    server = native.NativeServer(SOURCE)

    def identity():
        started.set()
        assert release.wait(1)
        return Mock(), PIN

    monkeypatch.setattr(io, "_identity", identity)
    launch = threading.Thread(target=server.start)
    launch.start()
    assert started.wait(1) and server.status()["state"] == "Starting"
    stop = threading.Thread(target=server.stop)
    stop.start()
    assert server._cancel.wait(1)
    release.set()
    launch.join(2)
    stop.join(2)
    assert not stop.is_alive() and not launch.is_alive()
    assert server.status()["state"] == "Stopped"
    socket.socket.assert_not_called()


@pytest.mark.parametrize("system", ["win32", "linux", "darwin"])
def test_server_lets_client_close_first_without_sharing_windows_port(
    transport, monkeypatch, system
):
    listener, _, tls = transport
    monkeypatch.setattr(io.sys, "platform", system)
    monkeypatch.setattr(io, "_peer", Mock())
    monkeypatch.setattr(io.select, "select", lambda *_: ([listener], [], []))
    listener.accept.return_value = MagicMock(), (HOST, 39000)
    served = Mock()
    monkeypatch.setattr(protocol, "serve", served)

    def peer_closed(size):
        served.assert_called_once()
        assert size == 1
        return b""

    tls.recv.side_effect = peer_closed
    server = native.NativeServer(SOURCE)
    server.start()
    server._thread.join(1)
    assert server.status()["state"] == "Completed"
    tls.recv.assert_called_once_with(1)
    if system == "win32":
        listener.setsockopt.assert_not_called()
    else:
        listener.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def test_listener_consumed_even_for_failed_handshake(transport, monkeypatch):
    listener, context, tls = transport
    server = native.NativeServer(SOURCE)
    mdns = io.Advertisement.return_value
    mdns.status.return_value = {"state": "advertising"}
    connection = MagicMock()
    connection.getsockopt.return_value = 3
    connection.getsockname.return_value = (SOURCE, 5202)
    connection.getpeername.return_value = (HOST, 39000)
    listener.accept.return_value = (connection, (HOST, 39000))
    can_accept = threading.Event()

    def accept(read, write, errors, timeout):
        return ([listener] if can_accept.wait(timeout) else []), [], []

    monkeypatch.setattr(io.select, "select", accept)

    def fail():
        assert "invite" not in server.status() and server.status()["state"] == "Handshake"
        mdns.withdraw.assert_called_once()
        assert server.status()["mdns"] == {"state": "off"}
        listener.__exit__.assert_called_once()
        raise ssl.SSLError("Handshake terminated")

    tls.do_handshake.side_effect = fail
    server.start()
    status = server.status()
    assert status["state"] == "Ready"
    assert status["mdns"] == {"state": "advertising"}
    mdns.withdraw.assert_not_called()
    assert "invite" not in status
    can_accept.set()
    server._thread.join(1)
    status = server.status()
    assert status["state"] == "Failed" and not status["running"] and "invite" not in status
    assert "Handshake terminated" in status["error"]
    listener.accept.assert_called_once()
    tls.send.assert_not_called()
    connection.__exit__.assert_called_once()
    context.wrap_socket.return_value.__exit__.assert_called_once()
    mdns.start.assert_called_once()
    mdns.join.assert_called_once()
    with pytest.raises(RuntimeError):
        server.start()


def test_speed_server_requires_an_explicit_mode():
    assert "1 Mbps" in native.NativeServer(SOURCE).status()["limits"][-1]
    server = native.NativeServer(SOURCE, speed_test=True)
    assert "LAN speed test" in server.status()["limits"][-1]
    for options in (dict(max_duration=2), dict(max_rate_mbps=1)):
        with pytest.raises(ValueError, match="Limited"):
            native.NativeServer(SOURCE, speed_test=True, **options)
    for invalid in ("yes", 1, None):
        with pytest.raises(ValueError, match="mode"):
            native.NativeServer(SOURCE, speed_test=invalid)


def test_listener_lifetime_limits():
    assert native.NativeServer(SOURCE).seconds == 120
    assert native.NativeServer(SOURCE, seconds=3600).status()["remaining_s"] == 3600
    for invalid in (0, 3601, True, 1.5):
        with pytest.raises(ValueError, match="lifetime"):
            native.NativeServer(SOURCE, seconds=invalid)
    # A LAN speed test takes 20 seconds, so it could never finish in less.
    assert native.NativeServer(SOURCE, seconds=20).seconds == 20
    assert native.NativeServer(SOURCE, seconds=21, speed_test=True).seconds == 21
    with pytest.raises(ValueError, match="takes 20 seconds"):
        native.NativeServer(SOURCE, seconds=20, speed_test=True)


@pytest.mark.parametrize("seconds", [1, 3600])
def test_listener_expiry_releases_resources(transport, monkeypatch, seconds):
    listener, _, _ = transport
    server = native.NativeServer(SOURCE, seconds=seconds)
    now = [0.0]
    clock = Mock()
    clock.time = clock.monotonic = lambda: now[0]
    real_guard = protocol.Guard
    monkeypatch.setattr(protocol, "Guard", lambda *args: real_guard(*args, clock=clock))

    def idle(read, write, errors, timeout):
        if not now[0] and seconds == 3600:
            now[0] = 3599
        now[0] += timeout
        return [], [], []

    monkeypatch.setattr(io.select, "select", idle)
    server.start()
    server._thread.join(1)
    listener.accept.assert_not_called()
    listener.__exit__.assert_called_once()
    assert server.status()["state"] == "Expired" and "invite" not in server.status()
    io.Advertisement.return_value.withdraw.assert_called_once()
    io.Advertisement.return_value.join.assert_called_once()


def test_stop_ready_is_idempotent(transport, monkeypatch):
    listener, _, _ = transport
    server = native.NativeServer(SOURCE)
    waiting = threading.Event()

    def idle(read, write, errors, timeout):
        waiting.set()
        server._cancel.wait(timeout)
        return [], [], []

    monkeypatch.setattr(io.select, "select", idle)
    server.start()
    assert waiting.wait(1) and server.status()["state"] == "Ready"
    server.stop()
    server.stop()
    listener.accept.assert_not_called()
    listener.__exit__.assert_called_once()
    assert server.status()["state"] == "Stopped" and "invite" not in server.status()
    io.Advertisement.return_value.withdraw.assert_called_once()
    io.Advertisement.return_value.join.assert_called_once()


def test_listener_stays_usable_without_multicast(transport, monkeypatch):
    listener, _, tls = transport
    mdns = io.Advertisement.return_value
    mdns.status.return_value = {"state": "unavailable"}
    server = native.NativeServer(SOURCE, 5312, speed_test=True)
    io.Advertisement.assert_called_once_with(
        SOURCE, 5312, protocol.Terms("sequential", 10, 0), enabled=True
    )

    def ready(*args):
        listener.listen.assert_called_once()
        mdns.start.assert_called_once()
        status = server.status()
        assert status["state"] == "Ready" and status["mdns"]["state"] == "unavailable"
        return [listener], [], []

    monkeypatch.setattr(io.select, "select", ready)
    monkeypatch.setattr(io, "_peer", Mock())
    monkeypatch.setattr(protocol, "serve", Mock())
    listener.accept.return_value = MagicMock(), (HOST, 39000)
    tls.recv.return_value = b""
    server.start()
    server._thread.join(1)
    assert server.status()["state"] == "Completed"
    protocol.serve.assert_called_once()


def test_lost_interface_withdraws_listener(transport, monkeypatch):
    listener, _, _ = transport
    server = native.NativeServer(SOURCE)
    monkeypatch.setattr(io, "_ready", Mock(side_effect=ValueError("Interface changed")))
    server.start()
    server._thread.join(1)
    assert server.status()["state"] == "Failed"
    io.Advertisement.return_value.withdraw.assert_called_once()
    io.Advertisement.return_value.join.assert_called_once()
    listener.accept.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        dict(host="localhost"),
        dict(host="224.0.0.1"),
        dict(host="255.255.255.255"),
        dict(bind=""),
        dict(bind="0.0.0.0"),
        dict(bind="::1"),
        dict(host=SOURCE),
        dict(bind="127.0.0.1"),
        dict(port=5201),
        dict(port=0),
        dict(protocol="UDP"),
        dict(streams=2),
        dict(direction="bidir"),
        dict(warmup=1),
        dict(probe=HOST),
        dict(duration=11),
        dict(duration=0),
        dict(rate=float("nan")),
        dict(rate=0),
        dict(rate=100.001),
        dict(repetitions=2),
        dict(timeout=30),
        dict(dscp=8),
    ],
)
def test_no_socket_for_invalid_plans(transport, change):
    with pytest.raises(ValueError):
        native.run_ip(replace(PLAN, **change), threading.Event())
    socket.socket.assert_not_called()


def test_connected_socket_loses_device_scope(transport):
    sock, context, _ = transport
    sock.getsockopt.side_effect = [3, 5]
    result = native.run_ip(PLAN, threading.Event())
    check_failure(result)
    sock.connect_ex.assert_called_once_with((HOST, 5202))
    context.wrap_socket.assert_not_called()
    assert "did not retain" in result["warnings"][-1]


def test_refusal_is_not_reported_as_permission_failure(transport):
    sock, context, _ = transport
    sock.connect_ex.return_value = errno.ECONNREFUSED
    result = native.run_ip(PLAN, threading.Event())
    check_failure(result)
    assert "Local Network" not in result["warnings"][-1]
    assert f"Nothing is listening at {HOST} on port 5202." in result["warnings"][-1]
    context.wrap_socket.assert_not_called()


@pytest.mark.parametrize("system", ["darwin", "linux", "win32"])
def test_failed_connections_say_what_to_check(transport, monkeypatch, system):
    sock, _, _ = transport
    monkeypatch.setattr(io.sys, "platform", system)
    monkeypatch.setattr(io.ctypes, "FormatError", lambda n: f"System {n}", raising=False)

    def said(error):
        sock.connect_ex.return_value = error
        return native.run_ip(PLAN, threading.Event())["warnings"][-1]

    silent, unreachable = said(errno.ETIMEDOUT), said(errno.EHOSTUNREACH)
    assert f"No answer from {HOST} on port 5202. Check that the server is running" in silent
    assert f"Cannot reach {HOST}. Check that it is switched on" in unreachable
    # A Mac says this once it knows that nothing has the address.
    assert said(errno.EHOSTDOWN) == unreachable
    assert (
        ("Local Network" in silent) == ("Local Network" in unreachable) == (system == "darwin")
    )
    # os.strerror doesn't know Windows socket errors and says "Unknown error".
    other = errno.ENOBUFS
    assert (f"System {other}" if system == "win32" else os.strerror(other)) in said(other)


@pytest.fixture
def stuck(transport):
    """A peer that keeps one TLS read busy, so nothing between reads can end the session."""
    _, _, tls = transport
    reading, closed = threading.Event(), threading.Event()

    def read():
        reading.set()
        assert closed.wait(4), "The connection was left open."
        raise ssl.SSLError("Connection closed")

    def shutdown(sock, how):
        assert sock is tls and how == socket.SHUT_RDWR
        closed.set()

    tls.do_handshake.side_effect = read
    socket.socket.shutdown.side_effect = shutdown
    yield reading
    assert not any(t.name == "PiNT Flow time limit" for t in threading.enumerate())


@pytest.mark.parametrize("ending", ["cancel", "deadline"])
def test_server_cannot_hold_a_client(stuck, ending):
    cancel = threading.Event()
    if ending == "cancel":
        threading.Thread(target=lambda: stuck.wait(2) and cancel.set(), daemon=True).start()
    result = native.run_ip(replace(PLAN, timeout=1), cancel)
    if ending == "cancel":
        assert result["outcome"] == "cancelled"
    else:
        check_failure(result)
        assert result["warnings"][-1] == "Session deadline reached."
    assert result["elapsed"] < 3


@pytest.mark.parametrize("ending", ["stop", "lifetime"])
def test_client_cannot_hold_a_server(transport, stuck, monkeypatch, ending):
    listener, _, _ = transport
    monkeypatch.setattr(io, "_peer", Mock())
    monkeypatch.setattr(io.select, "select", lambda *_: ([listener], [], []))
    listener.accept.return_value = MagicMock(), (HOST, 39000)
    server = native.NativeServer(SOURCE, seconds=60 if ending == "stop" else 1)
    server.start()
    assert stuck.wait(1)
    if ending == "stop":
        server.stop()
    else:
        server._thread.join(3)
    status = server.status()
    if ending == "stop":
        assert status["state"] == "Stopped" and not status["error"]
    else:
        assert status["state"] == "Expired" and status["error"] == "Server lifetime ended."


def test_finished_run_names_its_adapter(transport, monkeypatch):
    """A Mac has to ask the system what en0 is, which is too slow to do before a test."""
    _, _, tls = transport
    network.native_path.return_value["kind"] = "Unknown"
    report = protocol.Report(2_000_000, (125_000, 125_000), 0, 0)
    monkeypatch.setattr(protocol, "request", Mock())
    monkeypatch.setattr(protocol, "transmit", lambda *_, **__: report)
    tls.recv.return_value = b"F"
    tls.send.side_effect = len
    rows = [dict(name="en0", kind="Ethernet", speed_mbps=1000), dict(name="en1", kind="Wi-Fi")]
    monkeypatch.setattr(network, "interfaces", Mock(return_value=rows))
    result = native.run_ip(PLAN, threading.Event())
    assert result["outcome"] == "completed", result["warnings"]
    assert result["path"]["kind"] == "Ethernet" and result["path"]["speed_mbps"] == 1000
    assert not any(t.name == "PiNT Flow time limit" for t in threading.enumerate())
    network.native_path.return_value.update(kind="Unknown")
    network.interfaces.side_effect = RuntimeError("Not available")
    result = native.run_ip(PLAN, threading.Event())
    assert result["outcome"] == "completed" and result["path"]["kind"] == "Unknown"


def test_missing_ready_does_not_claim_measurement(transport):
    _, _, tls = transport
    terms = protocol.Terms("upload", 2, 1_000_000)
    tls.send.side_effect = lambda data: len(data)
    tls.recv.side_effect = [b"Y" + protocol._TERMS.pack(*terms.fields()), b""]
    result = native.run_ip(PLAN, threading.Event())
    check_failure(result)
    assert tls.send.call_count == 2


@pytest.mark.parametrize(
    "system,option", [("darwin", 3), ("win32", struct.pack("=I", 3)), ("linux", b"en0\0")]
)
def test_scope_must_match_on_actual_socket(monkeypatch, system, option):
    monkeypatch.setattr(network.sys, "platform", system)
    monkeypatch.setattr(network, "_index", lambda name: 3)
    monkeypatch.setattr(network, "verify_device", Mock())
    sock = Mock()
    sock.getsockopt.return_value = option
    network.verify_native_scope(sock, "en0", SOURCE)
    sock.getsockopt.return_value = 0 if system == "darwin" else bytes(4)
    with pytest.raises(ValueError, match="interface"):
        network.verify_native_scope(sock, "en0", SOURCE)


def test_windows_ipv4_interface_round_trip(monkeypatch):
    monkeypatch.setattr(network.sys, "platform", "win32")
    monkeypatch.setattr(network, "_index", lambda name: 14)
    monkeypatch.setattr(network, "verify_device", Mock())
    sock = Mock()
    option = getattr(socket, "IP_UNICAST_IF", 31)
    network.bind_device(sock, "Ethernet", SOURCE)
    sock.setsockopt.assert_called_once_with(socket.IPPROTO_IP, option, b"\x00\x00\x00\x0e")
    sock.getsockopt.return_value = struct.pack("=I", 14)
    network.verify_native_scope(sock, "Ethernet", SOURCE)
    sock.getsockopt.assert_called_once_with(socket.IPPROTO_IP, option, 4)
    for wrong in (15, 0x0E000000):
        sock.getsockopt.return_value = struct.pack("=I", wrong)
        with pytest.raises(ValueError, match="interface"):
            network.verify_native_scope(sock, "Ethernet", SOURCE)
