"""Bounded software validation. No persistent data, discovery or external addresses."""

import argparse
import errno
import json
import secrets
import socket
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .control import Controller
from .endpoint import Endpoint
from .engine import discover
from .model import Plan
from .safety import require_live
from .storage import Store

LOOP = "127.0.0.1"


def wait_for(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("Local test deadline")
        time.sleep(0.025)


def available_port():
    """Choose one loopback port for stock TCP control and UDP data."""
    require_live()
    return _choose_port(socket.socket)


def _choose_port(open_socket):
    # Windows can reserve UDP ports independently of TCP. Check both before
    # starting the server. A transfer is never retried by this check.
    for _ in range(12):
        with open_socket() as tcp, open_socket(type=socket.SOCK_DGRAM) as udp:
            tcp.bind((LOOP, 0))
            port = tcp.getsockname()[1]
            try:
                udp.bind((LOOP, port))
            except OSError as exc:
                if exc.errno not in (errno.EADDRINUSE, errno.EACCES) and getattr(
                    exc, "winerror", None
                ) not in (10013, 10048):
                    raise
                print(f"Skipping unavailable UDP test port {port}: {exc}")
                continue
            print(f"Loopback port {port} passed the TCP and UDP bind checks.")
            return port
    raise RuntimeError("No loopback port available for both TCP and UDP.")


def free_ports(count):
    require_live()
    for _ in range(40):
        opened = []
        # The following TLS connections also need ephemeral client ports.
        # Choose the test pool below the default ephemeral ranges on our targets.
        port = 20000 + secrets.randbelow(10000)
        try:
            for i in range(count):
                s = socket.socket()
                opened.append(s)
                s.bind((LOOP, port + i))
            return port
        except (OSError, OverflowError):
            pass
        finally:
            for s in opened:
                s.close()
    raise RuntimeError("Cannot reserve a local test range")


@contextmanager
def lab(engine, n=2, direction="upload", duration=2):
    require_live()
    with TemporaryDirectory() as root:
        controller = Controller(LOOP, 0, Store(Path(root) / "controller"))
        endpoints = []
        plan = Plan(
            port=free_ports(n), rate=4, duration=duration, interval=0.5, direction=direction
        )
        try:
            for i in range(n + 1):
                endpoint = Endpoint(
                    engine,
                    Store(Path(root) / str(i)),
                    f"Station {i}",
                    "AP-A" if i <= (n // 2) else "AP-B",
                    plan,
                    slots=n,
                    server=i == 0,
                )
                endpoints.append(endpoint)
                endpoint.connect(LOOP, controller.port, controller.invite())
                wait_for(lambda: len(controller.peers()) == i + 1)
                name = endpoint.store.endpoint
                if controller.members[name].info["code"] != endpoint.code:
                    raise RuntimeError("Code mismatch")
                controller.approve(name)
            yield controller, endpoints, plan
        finally:
            controller.close()
            for ep in endpoints:
                ep.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--clients", type=int, choices=(2, 4), default=2)
    parser.add_argument(
        "--direction", choices=("upload", "download", "bidir"), default="upload"
    )
    args = parser.parse_args()
    require_live()
    with lab(discover(args.engine), args.clients, args.direction) as (c, eps, p):
        c.start(p, [e.store.endpoint for e in eps[1:]], 100, "loopback")
        c.job.join(25)
        print(
            json.dumps(
                {
                    "validation": "REAL LOOPBACK ONLY · no physical stations",
                    "state": c.status,
                    **c.report,
                },
                indent=2,
            )
        )
        return int(c.status != "Completed")


if __name__ == "__main__":
    raise SystemExit(main())
