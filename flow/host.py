"""Headless managed server. Invitation is never an argument or JSON status field."""

import json
import signal
import sys
import threading
import time
from getpass import getpass

from .endpoint import Endpoint
from .engine import discover
from .model import Plan
from .process import stop_signals
from .storage import Store


def add_parser(cmd):
    p = cmd.add_parser("join", help="Join an approved controller as a wired iPerf3 server")
    p.add_argument("--controller", required=True)
    p.add_argument("--control-port", type=int, default=5210)
    p.add_argument("--bind", required=True, help="Specific wired IP")
    p.add_argument("--instance", default="lab")
    p.add_argument("--engine", required=True, help="absolute trusted iPerf3 path")
    p.add_argument("--port", type=int, default=5201)
    p.add_argument("--slots", type=int, default=4)
    p.add_argument("--seconds", type=int, default=3600)
    p.add_argument("--rate", type=float, default=20)
    p.add_argument("--duration", type=int, default=120)
    p.add_argument("--streams", type=int, default=1)
    p.add_argument("--warmup", type=int, default=10)
    p.add_argument("--protocol", choices=("TCP", "UDP"), default="TCP")
    p.add_argument("--direction", choices=("upload", "download", "bidir"), default="upload")
    p.add_argument("--payload", type=int, default=1200)
    p.add_argument("--dscp", type=int, default=-1)
    p.add_argument(
        "--ticket-stdin", action="store_true", help="Read invitation from private input pipe"
    )


def serve(a, control, emit):
    allow = Plan(
        host=a.bind,
        port=a.port,
        rate=a.rate,
        streams=a.streams,
        direction=a.direction,
        protocol=a.protocol,
        duration=a.duration,
        warmup=a.warmup,
        idle=120,
        recovery=120,
        interval=0.25,
        payload=a.payload,
        dscp=a.dscp,
    )
    ep = Endpoint(
        discover(a.engine),
        Store(),
        "Wired host",
        "",
        allow,
        slots=a.slots,
        server=True,
        ttl=a.seconds,
    )
    done = threading.Event()

    def status():
        return {
            "schema": "network.server/1",
            "role": "server",
            "endpoint_id": ep.store.endpoint,
            "state": ep.status,
            "running": not ep.closed.is_set(),
            "engine": ep.engine.version,
            "bind": a.bind,
            "port": a.port,
            "slots": a.slots,
            "remaining_s": max(0, int(ep.expires - time.monotonic())),
            "listeners": [s.status() for s in ep.listeners],
        }

    try:
        ticket = (
            sys.stdin.readline(128).strip()
            if a.ticket_stdin
            else getpass("Private invitation: ").strip()
        )
        ep.connect(a.controller, a.control_port, ticket)
        del ticket
        print("Compare approval code on controller", ep.code, file=sys.stderr, flush=True)
        for sig in stop_signals():
            signal.signal(sig, lambda *_: done.set())
        previous = ""
        while not done.is_set() and not ep.closed.is_set():
            if ep.status != previous:
                previous = ep.status
                emit(status())
            try:
                local, _ = control.accept()
            except TimeoutError:
                continue
            with local:
                local.settimeout(0.5)
                try:
                    action = local.recv(1)
                    if action == b"X":
                        done.set()
                        ep.close()
                        ep.status = "Stopped"
                    if action in (b"?", b"X"):
                        local.sendall(json.dumps(status()).encode() + b"\n")
                except OSError:
                    pass
    finally:
        ep.close()
    emit(status())
    return 1 if ep.listeners else 0
