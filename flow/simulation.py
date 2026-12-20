"""Exercise both halves of the production TLS protocol using only memory buffers."""

import queue
import secrets
import ssl
import threading
from contextlib import contextmanager

from . import native, native_io
from . import native_protocol as protocol
from .model import Plan
from .transport import _identity


class _MemoryTLS:
    def __init__(self, context, server, incoming, outgoing):
        self.rx, self.tx = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = context.wrap_bio(self.rx, self.tx, server_side=server)
        self.incoming, self.outgoing = incoming, outgoing

    def _call(self, operation, *args):
        try:
            return operation(*args)
        finally:
            if self.tx.pending:
                self.outgoing.put_nowait(self.tx.read())

    def do_handshake(self):
        return self._call(self.tls.do_handshake)

    def getpeercert(self, **kwargs):
        return self.tls.getpeercert(**kwargs)

    def send(self, data):
        return self._call(self.tls.write, data)

    def recv(self, size):
        return self._call(self.tls.read, size)

    def wire(self, guard):
        def wait_io(writing, deadline):
            if writing:
                raise RuntimeError("Unexpected memory backpressure.")
            try:
                data = self.incoming.get(
                    timeout=max(0, min(protocol.POLL, deadline - guard.now()))
                )
            except queue.Empty:
                return
            if data is None:
                self.rx.write_eof()
            else:
                self.rx.write(data)

        return protocol.Wire(self, guard, wait_io)


def simulate(*, cancel=None):
    """Fixed 1 Mbps sequential trial. No target input, real sockets, helpers or history."""
    plan = Plan(port=native.PORT, bind="127.0.0.1", duration=2, rate=1, direction="sequential")
    cancelled = cancel if cancel is not None else threading.Event()
    server_context, pin = _identity()
    token = secrets.token_urlsafe(32)

    @contextmanager
    def pair(plan, path, guard, deadline):
        to_server, to_client = queue.SimpleQueue(), queue.SimpleQueue()
        client = _MemoryTLS(native_io.client_context(), False, to_client, to_server)
        peer = _MemoryTLS(server_context, True, to_server, to_client)
        failures = []
        peer_stop = threading.Event()

        def respond():
            server = peer.wire(protocol.Guard(peer_stop, 15))
            try:
                server.perform(peer.do_handshake, deadline)
                protocol.serve(
                    server,
                    token.encode(),
                    (plan.bind, plan.host, plan.port),
                    1_000_000,
                    2,
                    deadline,
                )
            except protocol.Cancelled:
                pass
            except Exception as exc:
                failures.append(exc)
            finally:
                to_client.put(None)

        thread = threading.Thread(target=respond, name="PiNT Flow simulated peer", daemon=True)
        thread.start()
        finished = False
        try:
            yield client.wire(guard)
            finished = True
        except (ssl.SSLEOFError, ConnectionError) as exc:
            if failures:
                raise RuntimeError(f"Simulation peer stopped. {failures[0]}") from exc
            raise
        finally:
            if not finished:
                peer_stop.set()
            to_server.put(None)
            thread.join(timeout=2)
            if thread.is_alive():
                peer_stop.set()
                raise RuntimeError("Simulation peer did not stop.")
        if failures:
            raise RuntimeError(f"Simulation peer stopped. {failures[0]}")

    result = native._client(
        plan, f"PF1.{pin}.{token}", cancelled, lambda *_: None, simulation=pair
    )
    result.pop("raw", None)
    return result
