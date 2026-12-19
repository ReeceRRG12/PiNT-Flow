"""Display-free commands for a local operator. No GUI imports."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Event

from .brand import NAME, VERSION
from .engine import discover
from .network import interfaces
from .server import Server


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"{NAME} headless tools")
    parser.add_argument("--json", action="store_true", help="emit one JSON object per event")
    cmd = parser.add_subparsers(dest="command", required=True)
    cmd.add_parser("version", help="print the application version")
    doctor = cmd.add_parser("doctor", help="check a local iPerf3 executable")
    doctor.add_argument("--engine", default="", help="absolute trusted iPerf3 path")
    cmd.add_parser("interfaces", help="list local network adapters")
    server = cmd.add_parser("server", help="run or manage a foreground server")
    sub = server.add_subparsers(dest="action", required=True)
    for action in ("start", "status", "stop"):
        child = sub.add_parser(action)
        child.add_argument("--instance", default="default", help="local name for this instance")
        if action == "start":
            child.add_argument("--engine", default="", help="absolute trusted iPerf3 path")
            child.add_argument(
                "--bind",
                default="127.0.0.1",
                help="local IP. 0.0.0.0 or :: exposes all interfaces in that family",
            )
            child.add_argument("--port", type=int, default=5201)
            child.add_argument(
                "--mode", choices=["once", "timed", "persistent"], default="once"
            )
            child.add_argument(
                "--seconds",
                type=int,
                default=300,
                help="total lifetime for once and timed modes",
            )
            child.add_argument(
                "--max-duration",
                type=int,
                default=0,
                help="per-test seconds including warm-up, 0 disables",
            )
            child.add_argument(
                "--max-rate-mbps",
                type=int,
                default=0,
                help="engine rate abort threshold in Mbps, 0 disables",
            )
    from .host import add_parser

    add_parser(cmd)
    matrix = cmd.add_parser(
        "matrix", help="Print the WLAN-001 worksheet without sending traffic"
    )
    matrix.add_argument("--duration", type=int, default=120)
    matrix.add_argument("--warmup", type=int, default=10)
    matrix.add_argument("--repetitions", type=int, choices=range(1, 11), default=5)
    compare = cmd.add_parser("penalty", help="Compare matched shared and separate group files")
    compare.add_argument("shared", type=Path)
    compare.add_argument("separate", type=Path)
    return parser


def _path(instance: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", instance):
        raise ValueError(
            "Use 1 to 32 letters, digits, hyphens or underscores for the instance name."
        )
    if os.name != "posix":
        raise ValueError(
            "Use the desktop Server on Windows. Local CLI control requires a Unix socket."
        )
    directory = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / f"pint-perf-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    meta = directory.lstat()
    if directory.is_symlink() or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError(f"Expected a private local runtime directory at {directory}.")
    return directory / f"{instance}.sock"


@contextmanager
def _endpoint(path: Path):
    # Never signal a PID from a stale file. Only the live owner can process Stop.
    import fcntl

    with (
        path.with_suffix(".lock").open("a") as lock,
        socket.socket(socket.AF_UNIX) as control,
    ):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("This instance is running. Choose another --instance.") from exc
        path.unlink(missing_ok=True)
        control.bind(str(path))
        try:
            control.listen(4)
            control.settimeout(0.2)
            yield control
        finally:
            path.unlink(missing_ok=True)


def _request(path: Path, action: str) -> dict:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(8)
        try:
            client.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            return {"running": False, "state": "Inactive"}
        client.sendall(b"X" if action == "stop" else b"?")
        with client.makefile("rb") as response:
            return json.loads(response.readline(65536))


def _serve(args: argparse.Namespace, path: Path, emit) -> int:
    server = Server(
        discover(args.engine),
        args.bind,
        args.port,
        args.mode,
        args.seconds,
        max_duration=args.max_duration,
        max_rate_mbps=args.max_rate_mbps,
    )
    done = Event()
    with _endpoint(path) as control:
        original = {
            sig: signal.signal(sig, lambda *_: done.set())
            for sig in (signal.SIGINT, signal.SIGTERM)
        }
        try:
            emit(
                {
                    **server.status(),
                    "exposure": "Any reachable iPerf3 client can connect without pairing. Allow TCP control and UDP for UDP tests.",
                }
            )
            server.start()
            previous = None
            while not done.is_set():
                current = server.status()
                if not current["running"]:
                    break
                if current["state"] != previous:
                    emit(current)
                    previous = current["state"]
                try:
                    peer, _ = control.accept()
                except TimeoutError:
                    continue
                with peer:
                    peer.settimeout(0.5)
                    try:
                        request = peer.recv(1)
                        if request == b"X":
                            done.set()
                            server.stop()
                        if request in (b"X", b"?"):
                            peer.sendall(json.dumps(server.status()).encode() + b"\n")
                    except OSError:
                        continue
        finally:
            server.stop()
            for sig, handler in original.items():
                signal.signal(sig, handler)
    final = server.status()
    emit(final)
    return 1 if final["state"] == "Failed" else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    def emit(data: dict) -> None:
        print(json.dumps(data, indent=None if args.json else 2), flush=True)

    try:
        if args.command == "join":
            from .host import serve

            with _endpoint(_path(args.instance)) as control:
                return serve(args, control, emit)
        if args.command == "penalty":
            from .aggregate import compare_groups

            if any(path.stat().st_size > 2**20 for path in (args.shared, args.separate)):
                raise ValueError("Group evidence too large")
            emit(
                compare_groups(
                    json.loads(args.shared.read_text()), json.loads(args.separate.read_text())
                )
            )
            return 0
        if args.command == "matrix":
            from .aggregate import matrix

            if not 1 <= args.duration <= 600 or not 0 <= args.warmup <= 60:
                raise ValueError("Invalid duration or warm-up")
            emit(
                {
                    "schema": "network.matrix/1",
                    "rows": matrix(args.warmup, args.duration, args.repetitions),
                }
            )
            return 0
        if args.command == "version":
            emit(
                {
                    "name": NAME,
                    "version": VERSION,
                    "contracts": [
                        "network.run/1",
                        "network.server/1",
                        "network.control/1",
                        "network.group/1",
                    ],
                }
            )
        elif args.command == "interfaces":
            emit({"interfaces": interfaces()})
        elif args.command == "doctor":
            engine = discover(args.engine)
            flags = (
                "--one-off",
                "--forceflush",
                "--server-max-duration",
                "--server-bitrate-limit",
                "--json-stream",
                "--bidir",
            )
            emit(
                {
                    "app": VERSION,
                    "schema": "network.capabilities/1",
                    "control": "network.control/1",
                    "max_clients": 4,
                    "flags": sorted(engine.flags),
                    "engine": engine.version,
                    "path": engine.path,
                    "supports": [flag for flag in flags if engine.supports(flag)],
                }
            )
        else:
            path = _path(args.instance)
            if args.action == "start":
                return _serve(args, path, emit)
            result = _request(path, args.action)
            emit({"schema": "network.server/1", **result})
            return 3 if result["state"] == "Inactive" else 0
    except (ValueError, RuntimeError, OSError) as exc:
        if args.json:
            emit({"error": str(exc)})
        else:
            print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
