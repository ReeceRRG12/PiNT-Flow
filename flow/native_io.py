"""Single-use native listener and path-bound TLS connection to numeric IPv4 peers."""

from __future__ import annotations

import ctypes
import errno
import ipaddress
import os
import select
import socket
import ssl
import sys
import threading
import time
from contextlib import contextmanager
from decimal import Decimal

from . import native_protocol as protocol
from . import network
from .discovery import Advertisement
from .safety import require_live
from .transport import _identity

PORT = 5202
NAME = "PiNT Flow TCP/1"
DEFAULT_LIFETIME = 120
MAX_LIFETIME = 3600
# A shorter one ends before the two directions of a LAN speed test can.
MIN_SPEED_LIFETIME = 2 * protocol.SPEED_SECONDS + 1


def validate_address(address):
    if not isinstance(address, str) or ":" in address:
        raise ValueError("Select a numeric IPv4 address.")
    network.validate_bind(address)
    ip = ipaddress.IPv4Address(address)
    if ip.packed[0] == 0 or ip.is_reserved:
        raise ValueError("Use a unicast IPv4 address.")


def validate_port(port):
    if type(port) is not int or not 1 <= port <= 65535 or port == 5201:
        raise ValueError("Choose a native TCP port from 1 to 65535, separate from iPerf3 5201.")


def rate_bps(rate):
    if type(rate) not in (float, int) or not 0.1 <= rate <= 100:
        raise ValueError("Native rate must be between 0.1 and 100 Mbps.")
    return int(Decimal(str(rate)) * 1_000_000)


def client_context():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    # IP tests encrypt the stream but do not authenticate the peer.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _ready(sock, writing, guard, deadline):
    guard.check(deadline)
    timeout = max(0, min(protocol.POLL, min(deadline, guard.expires) - guard.now()))
    reads, writes, errors = select.select(
        [] if writing else [sock], [sock] if writing else [], [sock], timeout
    )
    guard.check(deadline)
    return bool(reads or writes or errors)


def _reason(error):
    # Windows uses its own socket codes, which os.strerror calls "Unknown error".
    return ctypes.FormatError(error) if sys.platform == "win32" else os.strerror(error)


def _explain(exc, host, port):
    """Say what to check. A Windows PC usually ignores a closed port, so silence is common."""
    place = f"{host} on port {port}"
    mac_lan = sys.platform == "darwin" and not ipaddress.ip_address(host).is_loopback
    if isinstance(exc, ConnectionRefusedError):
        return (
            f"Nothing is listening at {place}. A Flow server closes after each test, so "
            "start it again."
        )
    if isinstance(exc, TimeoutError):
        text = (
            f"No answer from {place}. Check that the server is running, its address and "
            "port, and its firewall."
        )
    elif exc.errno in (
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
        errno.EHOSTDOWN,
        errno.ENETDOWN,
    ):
        text = (
            f"Cannot reach {host}. Check that it is switched on, its address and the "
            "selected interface."
        )
    elif mac_lan and isinstance(exc, PermissionError):
        text = f"macOS blocked the connection to {host}."
    else:
        return ""
    if mac_lan:
        text += " Also check Flow's Local Network permission in System Settings."
    return text


def _connect(sock, target, guard, deadline):
    guard.check(deadline, force=True)
    error = sock.connect_ex(target)
    if error in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, errno.EINTR):
        while not _ready(sock, True, guard, deadline):
            pass
        error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if error:
        raise OSError(error, _reason(error))
    guard.check(deadline, force=True)


def _peer(sock, source, destination, device, port, *, server=False):
    local, peer = sock.getsockname(), sock.getpeername()
    if local[0] != source or peer[0] != destination or (local if server else peer)[1] != port:
        raise ValueError("The connected endpoints differ from the approved path.")
    network.verify_native_scope(sock, device, source)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


@contextmanager
def _on_time(sock, guard):
    """End a session on time even if its peer never lets TLS stop reading.

    OpenSSL handles some records without handing back control. A peer that keeps sending them
    would otherwise outlast Stop, Cancel and every limit that is checked between reads.
    """
    done = threading.Event()

    def watch():
        late = 0
        while not done.wait(0.25):
            late = late + 1 if guard.overdue() else 0
            # The session normally ends itself well before this.
            if late == 3:
                try:
                    # SSLSocket's own shutdown would also drop the TLS state while it is in use.
                    socket.socket.shutdown(sock, socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    thread = threading.Thread(target=watch, name="PiNT Flow time limit", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def _wire(sock, guard):
    sock.setblocking(False)
    return protocol.Wire(sock, guard, lambda writing, end: _ready(sock, writing, guard, end))


@contextmanager
def connect(plan, path, guard, deadline):
    require_live()
    mac_lan = network.mac_lan_ipv4(plan.host)
    if mac_lan:
        network.mac_route(plan.host, path["interface"])
        guard.check(deadline, force=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        network.bind_device(sock, path["interface"], plan.bind)
        sock.bind((plan.bind, 0))
        if mac_lan:
            network.verify_mac_binding(sock, path["interface"], plan.bind)
        sock.setblocking(False)
        try:
            _connect(sock, (plan.host, plan.port), guard, deadline)
        except OSError as exc:
            if text := _explain(exc, plan.host, plan.port):
                raise ConnectionError(text) from exc
            raise
        _peer(sock, plan.bind, plan.host, path["interface"], plan.port)
        with (
            client_context().wrap_socket(sock, do_handshake_on_connect=False) as tls,
            _on_time(tls, guard),
        ):
            yield _wire(tls, guard)


class NativeServer:
    """One IP test on a selected interface. The first connection consumes the listener."""

    def __init__(
        self,
        bind,
        port=PORT,
        *,
        seconds=DEFAULT_LIFETIME,
        max_rate_mbps=None,
        max_duration=None,
        speed_test=False,
        advertise=True,
    ):
        validate_address(bind)
        validate_port(port)
        if type(seconds) is not int or not 1 <= seconds <= MAX_LIFETIME:
            raise ValueError(f"Server lifetime must be 1 to {MAX_LIFETIME} seconds.")
        if type(speed_test) is not bool:
            raise ValueError("Choose a valid test mode.")
        if type(advertise) is not bool:
            raise ValueError("Choose whether to advertise via mDNS.")
        if speed_test:
            if max_duration is not None or max_rate_mbps is not None:
                raise ValueError("Use Limited test to set a duration or rate.")
            self._limits = protocol.Terms("sequential", protocol.SPEED_SECONDS, 0)
            if seconds < MIN_SPEED_LIFETIME:
                raise ValueError(
                    f"A LAN speed test takes {MIN_SPEED_LIFETIME - 1} seconds. "
                    "Choose a longer server lifetime."
                )
        else:
            self._limits = protocol.Terms(
                "sequential",
                2 if max_duration is None else max_duration,
                rate_bps(1 if max_rate_mbps is None else max_rate_mbps),
            )
        self.bind, self.port, self.seconds = bind, port, seconds
        self._mdns = Advertisement(bind, port, self._limits, enabled=advertise)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._started = threading.Event()
        self._thread = self._start = self._end = None
        self._state = "Idle"
        self._error = self._client = ""

    def start(self, *, expected_device=None):
        require_live()
        with self._lock:
            if self._state != "Idle":
                raise RuntimeError("Start a new server for each test.")
            guard = protocol.Guard(self._cancel, self.seconds)
            self._start = guard.start
            self._state = "Starting"
        listener = None
        try:
            device = network.selected_device(self.bind, expected_device=expected_device)
            guard.verify = lambda: network.verify_device(self.bind, device)
            guard.check(guard.expires)
            context, _ = _identity()
            guard.check(guard.expires)
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            network.bind_device(listener, device, self.bind)
            # Reuse a completed connection's port on Unix. Windows has different
            # reuse semantics that can allow two listeners to share an address.
            if sys.platform != "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            guard.check(guard.expires)
            listener.bind((self.bind, self.port))
            listener.setblocking(False)
            with self._lock:
                guard.check(guard.expires)
                listener.listen(1)
                guard.check(guard.expires)
                self._state = "Ready"
                self._thread = threading.Thread(
                    target=self._serve,
                    args=(listener, guard, context, device),
                    name="PiNT Flow one-use server",
                    daemon=True,
                )
                self._thread.start()
        except BaseException as exc:
            if listener is not None:
                listener.close()
            with self._lock:
                self._state = "Stopped" if self._cancel.is_set() else "Failed"
                self._thread = None
                self._end = time.monotonic()
            if not isinstance(exc, protocol.Cancelled):
                raise
        finally:
            self._started.set()

    def _serve(self, listener, guard, context, device):
        final, error = "Completed", ""
        try:
            with listener:
                guard.check(guard.expires)
                self._mdns.start()
                try:
                    while not _ready(listener, False, guard, guard.expires):
                        pass
                    connection, (client, _) = listener.accept()
                finally:
                    self._mdns.withdraw()
            with connection:
                with self._lock:
                    self._client = client
                    self._state = "Handshake"
                deadline = guard.now() + 5
                guard.check(deadline, force=True)
                network.native_path(client, self.port, self.bind)
                _peer(connection, self.bind, client, device, self.port, server=True)
                with (
                    context.wrap_socket(
                        connection, server_side=True, do_handshake_on_connect=False
                    ) as tls,
                    _on_time(tls, guard),
                ):
                    wire = _wire(tls, guard)
                    wire.perform(tls.do_handshake, deadline)
                    protocol.serve(
                        wire,
                        (client, self.bind, self.port),
                        self._limits.bps,
                        self._limits.duration,
                        deadline,
                        on_approved=self._approved,
                    )
                    # The client closes after its final acknowledgement. Let its
                    # ephemeral port take TIME_WAIT so the server can restart.
                    if wire.perform(lambda: tls.recv(1), guard.now() + 1):
                        raise ValueError("Unexpected data after the final acknowledgement.")
        except protocol.Cancelled:
            final = "Stopped"
        except TimeoutError as exc:
            final = "Expired" if guard.now() >= guard.expires else "Failed"
            error = (
                "Server lifetime ended."
                if final == "Expired"
                else str(exc) or "Peer timed out."
            )
        except (OSError, ValueError) as exc:
            final, error = "Failed", str(exc) or "Session failed."
        except Exception:
            final, error = "Failed", "Unexpected native server error."
        finally:
            self._mdns.join()
            with self._lock:
                self._state = "Stopped" if self._cancel.is_set() else final
                self._error = "" if self._cancel.is_set() else error
                self._end = time.monotonic()

    def _approved(self):
        with self._lock:
            if self._cancel.is_set():
                raise protocol.Cancelled
            self._state = "Testing"

    def stop(self):
        self._cancel.set()
        with self._lock:
            if self._state == "Idle":
                self._state = "Stopped"
                self._started.set()
            elif self._state in ("Starting", "Ready", "Handshake", "Testing"):
                self._state = "Stopping"
        if not self._started.wait(timeout=2):
            raise RuntimeError("Native server startup has not stopped.")
        with self._lock:
            thread = self._thread
        if thread:
            thread.join(timeout=2)
            if thread.is_alive():
                raise RuntimeError("Native server shutdown has not been confirmed.")

    def status(self):
        with self._lock:
            elapsed = (
                (self._end or time.monotonic()) - self._start if self._start is not None else 0
            )
            remaining = max(0, self.seconds - elapsed)
            return dict(
                schema="network.server/1",
                engine=NAME,
                state=self._state,
                bind=self.bind,
                port=self.port,
                mode="once",
                mdns=self._mdns.status() if self._state == "Ready" else {"state": "off"},
                addresses=[self.bind],
                remaining_s=round(remaining, 2),
                elapsed=round(elapsed, 2),
                client=self._client,
                error=self._error,
                example="",
                running=self._state
                in ("Starting", "Ready", "Handshake", "Testing", "Stopping"),
                limits=[
                    "One client",
                    f"{self.seconds} s lifetime",
                    f"LAN speed test, {self._limits.duration} s per direction"
                    if self._limits.speed_test
                    else f"{self._limits.bps / 1e6:g} Mbps for up to {self._limits.duration} s per direction",
                ],
            )
