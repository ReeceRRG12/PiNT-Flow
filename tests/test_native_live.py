"""Native sessions over real loopback sockets. Skipped while this checkout is held offline."""

import hmac
import os
import socket
import struct
import sys
import threading
import time
from contextlib import contextmanager

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from flow import native, native_io
from flow.model import Plan
from flow.transport import _identity

HOST = "127.0.0.1"


@pytest.fixture
def port(live_io):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def expand(secret, label, size):
    label = b"tls13 " + label
    info = struct.pack("!HB", size, len(label)) + label + b"\0\x01"
    return hmac.digest(secret, info, "sha384")[:size]


def key_updates(secret):
    """Valid TLS key changes without end. OpenSSL handles each one and reads on."""
    header, message = b"\x17\x03\x03\x00\x16", b"\x18\x00\x00\x01\x00\x16"
    while True:
        batch = bytearray()
        for _ in range(1000):
            key = AESGCM(expand(secret, b"key", 32))
            batch += header + key.encrypt(expand(secret, b"iv", 12), message, header)
            secret = expand(secret, b"traffic upd", 48)
        yield batch


@contextmanager
def flood(tls, keys):
    """Keep the other end busy from a connection that has finished its TLS handshake."""
    assert tls.cipher()[0] == "TLS_AES_256_GCM_SHA384"
    name = "SERVER" if tls.server_side else "CLIENT"
    (secret,) = [
        bytes.fromhex(line.split()[2])
        for line in keys.read_text().splitlines()
        if line.startswith(name + "_TRAFFIC_SECRET_0 ")
    ]
    ended, busy = threading.Event(), threading.Event()

    def send():
        try:
            for count, batch in enumerate(key_updates(secret)):
                if ended.is_set():
                    return
                # Underneath TLS, which would refuse to send records of its own making.
                socket.socket.sendall(tls, batch)
                if count == 20:
                    busy.set()
        except OSError:
            pass  # The other end closed the connection, as it should.

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    try:
        assert busy.wait(5)
        yield thread
    finally:
        ended.set()
        tls.close()
        thread.join(5)
        assert not thread.is_alive()


@pytest.mark.parametrize("ending", ["stop", "lifetime"])
def test_flood_cannot_hold_a_server(port, tmp_path, ending):
    keys = tmp_path / "keys"
    server = native.NativeServer(
        HOST, port, seconds=60 if ending == "stop" else 3, advertise=False
    )
    began = time.monotonic()
    server.start()
    try:
        context = native_io.client_context()
        context.keylog_filename = str(keys)
        with (
            socket.create_connection((HOST, port), timeout=5) as sock,
            context.wrap_socket(sock) as tls,
            flood(tls, keys),
        ):
            assert server.status()["state"] == "Handshake"
            if ending == "stop":
                server.stop()
            else:
                server._thread.join(max(0, began + 5 - time.monotonic()))
            status = server.status()
        assert not status["running"], status
        assert status["state"] == ("Stopped" if ending == "stop" else "Expired")
        assert status["error"] == ("" if ending == "stop" else "Server lifetime ended.")
    finally:
        server.stop()


def test_flood_cannot_hold_a_client(port, tmp_path):
    keys = tmp_path / "keys"
    context, _ = _identity()
    context.keylog_filename = str(keys)
    cancel, results, times = threading.Event(), [], []
    plan = Plan(bind=HOST, host=HOST, port=port, duration=2, rate=1)

    def client():
        results.append(native.run_ip(plan, cancel))
        times.append(time.monotonic())

    with socket.create_server((HOST, port)) as listener:
        listener.settimeout(5)
        thread = threading.Thread(target=client, daemon=True)
        thread.start()
        connection, _ = listener.accept()
        with (
            connection,
            context.wrap_socket(connection, server_side=True) as tls,
            flood(tls, keys),
        ):
            began = time.monotonic()
            cancel.set()
            thread.join(3)
    assert results and results[0]["outcome"] == "cancelled"
    assert times[0] - began < 2


def test_closed_port_is_explained(port):
    result = native.run_ip(
        Plan(bind=HOST, host=HOST, port=port, duration=2, rate=1), threading.Event()
    )
    assert result["outcome"] == "failed"
    assert f"Nothing is listening at {HOST} on port {port}." in result["warnings"][-1]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows socket errors only")
def test_windows_names_its_own_socket_errors():
    assert "Unknown" in os.strerror(10055)
    assert len(native_io._reason(10055)) > 20 and "Unknown" not in native_io._reason(10055)
