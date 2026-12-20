"""Display-free commands for a local operator. No GUI imports."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import signal
import socket
import sys
import warnings
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Event

from . import native, safety
from .brand import NAME, VERSION
from .engine import discover
from .model import Plan
from .network import interfaces
from .server import Server


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Avoid echoing a private invitation supplied as an unsupported argument.
        if message.startswith("unrecognized arguments"):
            message = "Unknown arguments. Supply private invitations through stdin only."
        super().error(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description=f"{NAME} headless tools", epilog=safety.OFFLINE_NOTICE)
    parser.add_argument("--json", action="store_true", help="emit one JSON object per event")
    cmd = parser.add_subparsers(dest="command", required=True)
    cmd.add_parser("version", help="print the application version")
    cmd.add_parser("simulate", help="run the offline native simulation without network traffic")
    engine_help = "select stock iPerf3 using its trusted absolute path"
    doctor = cmd.add_parser("doctor", help="show native capabilities or check stock iPerf3")
    doctor.add_argument("--engine", default="", help=engine_help)
    cmd.add_parser("interfaces", help="list local network adapters")
    client = cmd.add_parser(
        "client",
        help="run one native TCP test with a private invitation from stdin",
        description="Supply the one-use invitation on stdin. Keep it out of command history.",
    )
    client.add_argument("--host", required=True, help="server IPv4 address")
    client.add_argument("--bind", required=True, help="local IPv4 address")
    client.add_argument("--port", type=int, default=native.PORT)
    client.add_argument("--duration", type=int, default=2, help="1 to 10 seconds per direction")
    client.add_argument("--rate", type=float, default=1, help="0.1 to 100 Mbps")
    client.add_argument(
        "--direction", choices=("upload", "download", "sequential"), default="sequential"
    )
    server = cmd.add_parser("server", help="run or manage a foreground server")
    sub = server.add_subparsers(dest="action", required=True)
    for action in ("start", "status", "stop"):
        child = sub.add_parser(action)
        child.add_argument("--instance", default="default", help="local name for this instance")
        if action == "start":
            child.add_argument("--engine", default="", help=engine_help)
            child.add_argument(
                "--bind",
                default="127.0.0.1",
                help="local IPv4 address. Only stock iPerf3 allows all interfaces or IPv6",
            )
            child.add_argument(
                "--port", type=int, help=f"TCP port, native {native.PORT} or stock iPerf3 5201"
            )
            child.add_argument(
                "--mode",
                choices=["once", "timed", "persistent"],
                default="once",
                help="native accepts one test. Timed and persistent require --engine",
            )
            child.add_argument(
                "--seconds",
                type=int,
                help="listener lifetime, native 1 to 300 seconds (default 120), iPerf3 300",
            )
            child.add_argument(
                "--max-duration",
                type=int,
                help="native seconds per direction (default 2), iPerf3 per test (0 disables)",
            )
            child.add_argument(
                "--max-rate-mbps",
                type=float,
                help="native limit (default 1 Mbps), iPerf3 integer abort threshold (0 disables)",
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
    safety.require_live()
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


@contextmanager
def _cancellation():
    done = Event()
    original = {
        sig: signal.signal(sig, lambda *_: done.set())
        for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        yield done
    finally:
        for sig, handler in original.items():
            signal.signal(sig, handler)


def _read_invite() -> str:
    if sys.stdin.isatty():
        # getpass would otherwise fall back to echoing the secret.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                value = getpass.getpass("One-use invitation: ")
            except (getpass.GetPassWarning, EOFError) as exc:
                raise ValueError("Provide the invitation on a private input pipe.") from exc
    else:
        value = sys.stdin.readline(513)
    if len(value) > 512:
        raise ValueError("Invitation is too long.")
    invite = value.strip()
    native.validate_invite(invite)
    return invite


def _client(args: argparse.Namespace, emit) -> int:
    plan = Plan(
        host=args.host,
        port=args.port,
        bind=args.bind,
        duration=args.duration,
        rate=args.rate,
        direction=args.direction,
    )
    native.validate_plan(plan)
    invite = _read_invite()
    with _cancellation() as cancel:
        record = native.run_native(plan, invite, cancel, lambda *_: None)
    # A single network.run/1 document can be redirected directly to an evidence file.
    emit({key: value for key, value in record.items() if key != "raw"})
    return 0 if record["outcome"] == "completed" else 1


def _server(args: argparse.Namespace):
    if not args.engine:
        if args.mode != "once":
            raise ValueError("Timed or persistent listening requires explicit stock iPerf3.")
        return native.NativeServer(
            args.bind,
            native.PORT if args.port is None else args.port,
            seconds=120 if args.seconds is None else args.seconds,
            max_duration=2 if args.max_duration is None else args.max_duration,
            max_rate_mbps=1 if args.max_rate_mbps is None else args.max_rate_mbps,
        )
    rate = args.max_rate_mbps
    if rate is not None and not rate.is_integer():
        raise ValueError("The iPerf3 abort threshold must use whole Mbps.")
    return Server(
        discover(args.engine),
        args.bind,
        5201 if args.port is None else args.port,
        args.mode,
        300 if args.seconds is None else args.seconds,
        max_duration=0 if args.max_duration is None else args.max_duration,
        max_rate_mbps=int(rate or 0),
    )


@contextmanager
def _private_display():
    # Never send a bearer invitation to stdout, stderr, a log or a control socket.
    try:
        terminal = open("/dev/tty", "w", encoding="utf-8")
    except OSError as exc:
        raise ValueError("Native server needs a private terminal for its invitation.") from exc
    with terminal:
        if not terminal.isatty():
            raise ValueError("Native server needs a private terminal for its invitation.")
        yield terminal


def _public_status(server) -> dict:
    status = server.status().copy()
    status.pop("invite", None)
    return status


def _serve(args: argparse.Namespace, path: Path, emit) -> int:
    server = _server(args)
    display = nullcontext() if args.engine else _private_display()
    with display as terminal, _endpoint(path) as control, _cancellation() as done:
        try:
            exposure = (
                "Any reachable iPerf3 client can connect without pairing. Allow TCP control and UDP for UDP tests."
                if args.engine
                else "One native TCP test. Share the one-use invitation privately."
            )
            emit({**_public_status(server), "exposure": exposure})
            server.start()
            if terminal is not None:
                invite = server.status().get("invite")
                if not invite:
                    raise RuntimeError("No one-use invitation available. Stopping server.")
                print("One-use invitation", invite, file=terminal, flush=True)
                del invite
            previous = None
            while not done.is_set():
                current = _public_status(server)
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
                            peer.sendall(json.dumps(_public_status(server)).encode() + b"\n")
                    except OSError:
                        continue
        finally:
            server.stop()
    final = _public_status(server)
    emit(final)
    return 1 if final["state"] == "Failed" else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    def emit(data: dict) -> None:
        print(json.dumps(data, indent=None if args.json else 2), flush=True)

    try:
        if (
            args.command in ("join", "client")
            or (args.command == "server" and args.action == "start")
            or (args.command == "doctor" and args.engine)
        ):
            safety.require_live()
        if args.command == "client":
            return _client(args, emit)
        if args.command == "simulate":
            from .simulation import simulate

            result = simulate()
            emit(result)
            return 0 if result.get("outcome") == "simulated" else 1
        if args.command == "join":
            from .host import serve

            if not args.engine:
                raise ValueError("Managed sessions require an explicit iPerf3 path.")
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
            if not args.engine:
                emit(
                    {
                        "app": VERSION,
                        "schema": "network.capabilities/1",
                        "engine": native.NAME,
                        "port": native.PORT,
                        "max_clients": 1,
                        "supports": ["TCP", "upload", "download", "sequential"],
                        "live": not bool(safety.OFFLINE_NOTICE),
                        "notice": safety.OFFLINE_NOTICE,
                    }
                )
                return 0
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
