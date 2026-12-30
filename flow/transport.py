"""Session-only TLS. The peer must still be approved before any test actions."""

import ctypes
import errno
import hashlib
import json
import math
import os
import re
import secrets
import select
import socket
import ssl
import sys
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .network import validate_bind
from .safety import require_live

_MAX = 8 << 20
# Only for _forget_errors. It never connects.
_SPARE = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _identity():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Local session")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.num_tickets = 0
    with tempfile.TemporaryDirectory() as folder:
        pem = Path(folder) / "identity.pem"
        pem.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            + cert.public_bytes(serialization.Encoding.PEM)
        )
        context.load_cert_chain(pem)
    return context, cert.fingerprint(hashes.SHA256()).hex()


def _object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError
        obj[k] = v
    return obj


def _finite(text):
    n = float(text)
    if not math.isfinite(n):
        raise ValueError
    return n


def _forget_errors():
    """Clear anything that a lost connection left behind on this thread.

    OpenSSL lists errors per thread, and Python leaves some there. The next connection
    would report them as its own, so one lost client could drop all the others.
    """
    try:
        # An empty list is always refused, and Python clears the errors when it refuses.
        _SPARE.set_ciphers("")
    except ssl.SSLError:
        pass


class Channel:
    def __init__(self, sock: ssl.SSLSocket):
        self.address = sock.getpeername()[0]
        self._sock = sock
        self._buf = bytearray()
        self._write = threading.Lock()
        self._io = threading.Lock()
        self._read = threading.Lock()

    def _transfer(self, deadline, send=None):
        while True:
            if monotonic() >= deadline:
                raise TimeoutError("Control channel timed out")
            try:
                with self._io:
                    _forget_errors()
                    return self._sock.recv(65536) if send is None else self._sock.send(send)
            except ssl.SSLWantReadError:
                read = True
            except ssl.SSLWantWriteError:
                read = False
            except OSError:
                raise ConnectionError("Control channel closed") from None
            try:
                select.select(
                    [self._sock] if read else [],
                    [] if read else [self._sock],
                    [],
                    max(0, deadline - monotonic()),
                )
            except (ValueError, OSError):
                raise ConnectionError("Control channel closed") from None

    def send(self, message: dict, *, timeout=15):
        if not isinstance(message, dict):
            raise ValueError("Expected an object")
        try:
            data = json.dumps(
                message, allow_nan=False, ensure_ascii=False, separators=(",", ":")
            ).encode()
        except (TypeError, ValueError, RecursionError):
            raise ValueError("Invalid control message") from None
        if len(data) > _MAX:
            raise ValueError("Control message too large")
        with self._write:
            deadline = monotonic() + timeout
            view = memoryview(len(data).to_bytes(4, "big") + data)
            try:
                while view:
                    size = self._transfer(deadline, view)
                    if not size:
                        raise ConnectionError("Control channel closed")
                    view = view[size:]
            except OSError:
                self.close()
                raise

    def receive(self, timeout=15, *, limit=_MAX) -> dict:
        deadline = monotonic() + timeout
        with self._read:
            try:
                while True:
                    if self._sock.fileno() < 0:
                        raise ConnectionError("Control channel closed")
                    if len(self._buf) >= 4:
                        size = int.from_bytes(self._buf[:4], "big")
                        if size > min(limit, _MAX):
                            raise ValueError
                        if len(self._buf) >= 4 + size:
                            raw = self._buf[4 : 4 + size]
                            del self._buf[: 4 + size]
                            obj = json.loads(
                                raw.decode(),
                                object_pairs_hook=_object,
                                parse_float=_finite,
                                parse_constant=_finite,
                            )
                            if not isinstance(obj, dict):
                                raise ValueError
                            return obj
                    chunk = self._transfer(deadline)
                    if not chunk:
                        raise ConnectionError("Control channel closed")
                    self._buf.extend(chunk)
            except (ValueError, RecursionError):
                self.close()
                raise ConnectionError("Invalid control frame") from None

    def close(self):
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


class Gate:
    def __init__(self, bind: str, port: int, on_peer: Callable[[Channel], None]):
        require_live()
        address = validate_bind(bind)
        self._context, self._pin = _identity()
        self._lock = threading.Lock()
        self._tickets = {}
        self._active = set()
        self._closed = False
        self._callback = on_peer
        self._listener = socket.create_server(
            (address, port),
            family=socket.AF_INET6 if ":" in address else socket.AF_INET,
            backlog=12,
        )
        self.port = self._listener.getsockname()[1]
        self._listener.settimeout(0.25)
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def invite(self, ttl: float = 120) -> str:
        if not 0 < ttl <= 300:
            raise ValueError("Invitation lifetime must be within five minutes")
        with self._lock:
            now = monotonic()
            self._tickets = {k: v for k, v in self._tickets.items() if v > now}
            if self._closed or len(self._tickets) >= 32:
                raise ValueError("No invitations available")
            token = secrets.token_urlsafe(32)
            self._tickets[token] = now + ttl
            return f"{self._pin}.{token}"

    def unused(self, invitation: str) -> bool:
        with self._lock:
            return self._tickets.get(invitation.partition(".")[2], 0) > monotonic()

    def _accept(self):
        while not self._closed:
            try:
                raw, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._closed:
                    break
                # One failed connection or a short lack of resources must not end pairing.
                sleep(0.25)
                continue
            with self._lock:
                self._active = {s for s in self._active if s.fileno() >= 0}
                if self._closed or len(self._active) >= 16:
                    raw.close()
                    continue
                try:
                    sock = self._context.wrap_socket(
                        raw, server_side=True, do_handshake_on_connect=False
                    )
                except OSError:
                    raw.close()
                    continue
                self._active.add(sock)
            threading.Thread(target=self._pair, args=(sock,), daemon=True).start()

    def _pair(self, sock):
        try:
            sock.settimeout(5)
            sock.do_handshake()
            sock.setblocking(False)
            peer = Channel(sock)
            auth = peer.receive(5, limit=256)
            token = auth.get("ticket")
            with self._lock:
                if (
                    not isinstance(token, str)
                    or self._closed
                    or self._tickets.pop(token, 0) <= monotonic()
                ):
                    raise ValueError
            peer.send({"paired": True})
            self._callback(peer)
        except Exception:
            # Never echo registration data to peers or logs.
            sock.close()

    def close(self):
        with self._lock:
            self._closed = True
            self._tickets.clear()
            self._listener.close()
            for sock in self._active:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
            self._active.clear()
        self._thread.join(1)


def _reason(error):
    # Windows uses its own socket codes, which os.strerror calls "Unknown error".
    return ctypes.FormatError(error) if sys.platform == "win32" else os.strerror(error)


def _check_pairing(cancel, deadline):
    if cancel.is_set():
        raise ValueError("Pairing cancelled.")
    if monotonic() >= deadline:
        raise TimeoutError("Pairing timed out.")


def _wait_socket(sock, writing, cancel, deadline):
    while True:
        _check_pairing(cancel, deadline)
        read, write, errors = select.select(
            [] if writing else [sock], [sock] if writing else [], [sock], 0.025
        )
        if read or write or errors:
            return


def _bound_connect(sock, source, address, cancel, deadline):
    """One non-blocking attempt. AV requires an explicit source, Controller does not."""
    _check_pairing(cancel, deadline)
    sock.setblocking(False)
    if source:
        sock.bind((validate_bind(source), 0))
    code = sock.connect_ex(address)
    if code in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY):
        _wait_socket(sock, True, cancel, deadline)
        code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if code:
        raise OSError(code, _reason(code))
    if source and sock.getsockname()[0] != source:
        raise ValueError("The control connection left the approved address.")


def _handshake(sock, cancel, deadline):
    while True:
        _check_pairing(cancel, deadline)
        try:
            sock.do_handshake()
            return
        except ssl.SSLWantReadError:
            _wait_socket(sock, False, cancel, deadline)
        except ssl.SSLWantWriteError:
            _wait_socket(sock, True, cancel, deadline)


def join(host: str, port: int, invite: str, *, source: str = "", cancel=None) -> Channel:
    require_live()
    target = validate_bind(host)
    if not isinstance(invite, str) or not re.fullmatch(
        r"[a-f0-9]{64}\.[A-Za-z0-9_-]{43}", invite
    ):
        raise ValueError(
            "This isn't a complete invitation. Copy the whole line from Controller."
        )
    pin, token = invite.split(".")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    # Offline endpoint identity comes exclusively from the trusted invitation.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return _pair(context, target, port, pin, token, source, cancel)


def _pair(context, target, port, pin, token, source, cancel):
    place = f"{target} on port {port}"
    cancellable = bool(source) or cancel is not None
    try:
        if cancellable:
            cancel = cancel if cancel is not None else threading.Event()
            deadline = monotonic() + 5
            _check_pairing(cancel, deadline)
            if ":" in target:
                host, _, scope = target.partition("%")
                address = (host, port, 0, int(scope or 0))
                family = socket.AF_INET6
            else:
                address = (target, port)
                family = socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                _bound_connect(sock, source, address, cancel, deadline)
            except BaseException:
                sock.close()
                raise
        else:
            sock = socket.create_connection((target, port), timeout=5)
    except TimeoutError:
        raise ConnectionError(
            f"No answer from {place}. Check the controller's address and firewall."
        ) from None
    except ConnectionRefusedError:
        raise ConnectionError(
            f"Nothing is listening at {place}. Check that the session is open in Controller."
        ) from None
    except OSError as exc:
        raise ConnectionError(f"Cannot reach {place}. {exc.strerror or exc}") from None
    reason = (
        "The secure connection failed. Check that both computers run the same version of Flow."
    )
    try:
        if cancellable:
            sock = context.wrap_socket(sock, do_handshake_on_connect=False)
            _handshake(sock, cancel, deadline)
        else:
            sock = context.wrap_socket(sock)
        digest = hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest()
        if not secrets.compare_digest(pin, digest):
            reason = (
                f"This invitation isn't from the session at {place}. "
                "Check the address, or ask for a new invitation."
            )
            raise ValueError
        reason = (
            "The controller refused this invitation. Each one works once, for two minutes. "
            "Ask for a new one."
        )
        sock.setblocking(False)
        channel = Channel(sock)
        if cancellable:
            _check_pairing(cancel, deadline)
            channel.send({"ticket": token}, timeout=0.25)
            while True:
                _check_pairing(cancel, deadline)
                try:
                    reply = channel.receive(0.025, limit=256)
                    break
                except TimeoutError:
                    continue
        else:
            channel.send({"ticket": token})
            reply = channel.receive(5, limit=256)
        if reply != {"paired": True}:
            raise ValueError
        return channel
    except (OSError, ValueError):
        sock.close()
        if cancellable and cancel.is_set():
            raise ValueError("Pairing cancelled.") from None
        raise ValueError(reason) from None
