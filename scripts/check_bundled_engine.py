"""Check the installed desktop engine through Flow, using loopback traffic only."""

import argparse
import errno
import os
import socket
import sys
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flow.engine import discover  # noqa: E402
from flow.model import Plan  # noqa: E402
from flow.runner import run  # noqa: E402
from flow.safety import require_live  # noqa: E402
from flow.server import Server  # noqa: E402

HOST = "127.0.0.1"


def transfer(engine, port, protocol, direction):
    plan = Plan(
        host=HOST,
        port=port,
        protocol=protocol,
        direction=direction,
        duration=1,
        rate=5,
        interval=0.5,
    )
    record = run(plan, engine, Event(), approved_ip=HOST)
    if record["outcome"] != "completed":
        raise RuntimeError(f"{protocol} {record['outcome']}: {record['warnings']}")
    if tuple(row["direction"] for row in record["summaries"]) != plan.legs:
        raise RuntimeError(f"Missing {protocol} results: {record['summaries']}")
    for leg, row in zip(record["legs"], record["summaries"], strict=True):
        if leg["observed"] != {"source": HOST, "destination": HOST}:
            raise RuntimeError(f"Unexpected endpoints: {leg['observed']}")
        if row["role"] != "receiver" or row["bytes"] <= 0 or row["mbps"] <= 0:
            raise RuntimeError(f"No {protocol} receiver data: {row}")
        if protocol == "UDP" and not row.get("packets"):
            raise RuntimeError(f"No UDP packets: {row}")
        print(f"{protocol} {row['direction']} received {row['bytes']} bytes")


def available_port():
    # Windows can reserve a UDP range independently of TCP. Check both before
    # starting the one server. Never retry a failed transfer.
    for _ in range(12):
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
            tcp.bind((HOST, 0))
            port = tcp.getsockname()[1]
            try:
                udp.bind((HOST, port))
            except OSError as exc:
                if exc.errno not in (errno.EADDRINUSE, errno.EACCES) and getattr(
                    exc, "winerror", None
                ) not in (10013, 10048):
                    raise
                print(f"Skipping unavailable UDP test port {port}: {exc}")
                continue
            return port
    raise RuntimeError("No loopback port available for both TCP and UDP.")


def check(path):
    require_live()
    # Resolve the installed layout as the frozen app does, without a custom path.
    with (
        patch.object(sys, "frozen", True, create=True),
        patch.object(sys, "_MEIPASS", str(path.parent.parent), create=True),
    ):
        engine = discover()
    if not path.samefile(engine.path):
        raise RuntimeError(f"Unexpected executable: {engine.path}")
    print(f"Testing {engine.version} from {engine.path}")
    port = available_port()
    server = Server(engine, bind=HOST, port=port, mode="timed", seconds=40)
    try:
        server.start()
        transfer(engine, port, "TCP", "sequential")
        transfer(engine, port, "UDP", "upload")
    finally:
        server.stop()
    if server.status()["state"] != "Stopped" or psutil.Process().children(recursive=True):
        raise RuntimeError(f"Engine did not shut down cleanly: {server.status()}")
    # A TCP connection can remain in TIME_WAIT after a clean shutdown.
    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        tcp.settimeout(3)
        if tcp.connect_ex((HOST, port)) == 0:
            raise RuntimeError("TCP listener still accepting connections")
        udp.bind((HOST, port))
    print("Verified loopback transfers, process exit and listener cleanup.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path, help="Path to the installed iPerf3 executable")
    binary = parser.parse_args().engine.resolve(strict=True)
    # The build machine's toolchain must not supply missing DLLs or executables.
    if os.name == "nt":
        windows = Path(os.environ["SystemRoot"])
        os.environ["PATH"] = os.pathsep.join(map(str, (windows / "System32", windows)))
    else:
        os.environ["PATH"] = os.defpath
    with TemporaryDirectory() as directory, chdir(directory):
        os.environ["FLOW_HOME"] = directory
        check(binary)
