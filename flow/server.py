"""One explicitly requested, application-owned stock iPerf3 listener."""

from __future__ import annotations

import re
import socket
import subprocess
from ipaddress import ip_address
from threading import Event, RLock, Thread
from time import monotonic
from typing import TYPE_CHECKING

import psutil

from .network import assigned_device, interfaces, validate_bind, verify_device
from .process import Managed
from .safety import require_live

if TYPE_CHECKING:
    from .engine import Engine


def _integer(value: int, low: int, high: int, name: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}.")


def _addresses(bind: str) -> list[str]:
    ip = ip_address(bind)
    if not ip.is_unspecified:
        return [bind]
    choices = [
        a
        for nic in interfaces()
        if nic["up"]
        for a in nic["addresses"]
        if ip_address(a).version == ip.version
    ]
    return sorted(set(choices), key=lambda addr: ip_address(addr).is_loopback)


class Server:
    """Single use. Call start in a worker, status from any thread and stop on exit."""

    def __init__(
        self,
        engine: Engine,
        bind: str = "127.0.0.1",
        port: int = 5201,
        mode: str = "once",
        seconds: int = 300,
        *,
        json_output: bool = False,
        max_duration: int = 0,
        max_rate_mbps: int = 0,
    ):
        _integer(port, 1, 65535, "Port")
        _integer(seconds, 1, 86400, "Listener lifetime in seconds")
        _integer(max_duration, 0, 86400, "Maximum test duration in seconds")
        _integer(max_rate_mbps, 0, 1000000, "Server rate limit in Mbps")
        if mode not in ("once", "timed", "persistent"):
            raise ValueError("Choose once, timed or persistent.")
        ip = ip_address(validate_bind(bind, allow_any=True))
        engine.require("-s", "-B", "-p", f"--version{ip.version}")
        self.bind, self.port, self.mode, self.seconds = str(ip), port, mode, seconds
        self.addresses = _addresses(self.bind)
        self.version = engine.version
        self.limits: list[str] = []
        self.args = [
            engine.path,
            "-s",
            f"-{ip.version}",
            "-B",
            self.bind,
            "-p",
            str(port),
        ]

        if json_output:
            engine.require("-J")
            self.args.append("-J")
        if mode == "once":
            if not (engine.supports("-1") or engine.supports("--one-off")):
                raise ValueError("This iPerf3 build cannot enforce one-off operation.")
            self.args.append("-1")
            self.limits.append("One client")
        if mode != "persistent":
            self.limits.append(f"{seconds} s lifetime including active tests")
        for value, option, description in [
            (
                max_duration,
                "--server-max-duration",
                f"{max_duration} s per test including warm-up",
            ),
            (
                max_rate_mbps * 1000000,
                "--server-bitrate-limit",
                f"{max_rate_mbps} Mbps engine abort threshold",
            ),
        ]:
            if value:
                if not engine.supports(option):
                    raise ValueError(
                        f"This iPerf3 build lacks {option}. Remove this limit or select a compatible build."
                    )
                self.args.extend([option, str(value)])
                self.limits.append(description)
        if engine.supports("--forceflush"):
            self.args.append("--forceflush")

        self._lock = RLock()
        self._cancelled = Event()
        self._ready = Event()
        self._device = ""
        self._state = "Idle"
        self._error = self._stop_error = self._client = ""
        self._start = self._end = 0.0
        self._process: Managed | None = None
        self._thread: Thread | None = None

    def _observe(self, line: str) -> None:
        # Fallback when the OS denies per-process socket inspection.
        with self._lock:
            if self._cancelled.is_set():
                return
            if f"Server listening on {self.port}" in line:
                self._client = ""
                self._state = "Ready"
                self._ready.set()
            elif match := re.match(r"Accepted connection from ([\w.:%-]+),", line):
                self._client = match[1]
                self._state = "Testing"
                self._ready.set()

    def _sockets(self, process: Managed) -> None:
        try:
            sockets = psutil.Process(process.pid).net_connections(kind="tcp")
        except (psutil.Error, OSError):
            return
        peers = [
            s.raddr.ip
            for s in sockets
            if s.laddr.port == self.port and s.status == psutil.CONN_ESTABLISHED and s.raddr
        ]
        listening = any(
            s.laddr.port == self.port and s.status == psutil.CONN_LISTEN for s in sockets
        )
        with self._lock:
            if (listening or peers) and not self._cancelled.is_set():
                self._client = peers[0] if peers else ""
                self._state = "Testing" if peers else "Ready"
                self._ready.set()

    def _watch(self, process: Managed) -> None:
        final = "Stopped"
        next_check = 0
        failure = ""
        try:
            while not self._cancelled.is_set():
                elapsed = monotonic() - self._start
                if process.poll() is not None:
                    code = process.wait()
                    if code != 0 or self.mode != "once" or not self._ready.is_set():
                        failure = (
                            process.stderr.strip()[-500:]
                            or f"Listener exited unexpectedly ({code})."
                        )
                    else:
                        final = "Completed"
                    break
                if self.mode != "persistent" and elapsed >= self.seconds:
                    final = "Expired"
                    break
                if elapsed >= 3 and not self._ready.is_set():
                    failure = "Could not confirm the iPerf3 listener within 3 seconds."
                    break
                if self._device and elapsed >= next_check:
                    verify_device(self.bind, self._device)
                    next_check = elapsed + 0.5
                self._sockets(process)
                self._cancelled.wait(0.2 if self._ready.is_set() else 0.03)
        except (OSError, RuntimeError, ValueError) as exc:
            failure = str(exc)
        finally:
            self._finish(process, final, failure)

    def _finish(self, process: Managed | None, final: str, failure: str) -> None:
        """Keep ownership after a failed stop, including on expiry or partial startup."""
        self._cancelled.set()
        stop_error = ""
        if process is not None:
            try:
                # Managed.stop is idempotent and skips a child that has since exited.
                process.stop()
                if process.child is not None and process.poll() is None:
                    stop_error = "Could not confirm iPerf3 shutdown."
            except (OSError, RuntimeError, psutil.Error, subprocess.TimeoutExpired) as exc:
                stop_error = f"Could not confirm iPerf3 shutdown. {exc}"
        with self._lock:
            self._end = 0.0 if stop_error else monotonic()
            self._client = ""
            self._error = failure
            self._stop_error = stop_error
            self._state = "Failed" if failure or stop_error else final
            self._ready.set()

    def start(self, *, expected_device: str | None = None) -> None:
        with self._lock:
            if self._state != "Idle":
                raise RuntimeError("This listener has already started or stopped.")
            require_live()
            self._state = "Starting"
            self._start = monotonic()
            try:
                if not ip_address(self.bind).is_unspecified:
                    self._device = assigned_device(self.bind, expected_device=expected_device)
                # No client connection, even for one-off servers. The child still
                # owns the authoritative bind, which can fail after this check.
                info = socket.getaddrinfo(
                    self.bind,
                    self.port,
                    type=socket.SOCK_STREAM,
                    flags=socket.AI_NUMERICHOST,
                )[0]
                with socket.socket(*info[:3]) as check:
                    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                        check.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    else:
                        check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    check.bind(info[4])
                # A server can run for days, and only its newest lines matter.
                self._process = Managed(self.args, on_line=self._observe, limit=16 << 20)
                self._process.start()
                self._thread = Thread(target=self._watch, args=(self._process,), daemon=True)
                self._thread.start()
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                self._thread = None
                failure = f"Cannot start on {self.bind} port {self.port}. {exc}"
                self._finish(self._process, "Failed", failure)
                raise RuntimeError(self.status()["error"]) from exc
        if not self._ready.wait(5):
            self.stop()
            raise RuntimeError("Listener startup timed out.")
        if error := self.status()["error"]:
            raise RuntimeError(error)

    def stop(self) -> None:
        with self._lock:
            if self._state == "Idle":
                self._state = "Stopped"
            if self._state in ("Starting", "Ready", "Testing"):
                self._state = "Stopping"
            self._cancelled.set()
            thread = self._thread
            retry = bool(self._stop_error)
        if thread:
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError("Could not confirm iPerf3 shutdown.")
        # The watcher already made the first attempt. A subsequent request must
        # stop and check the actual child, even if the watcher has finished.
        if retry:
            self._finish(self._process, "Stopped", self._error)
        if self._stop_error:
            raise RuntimeError(self._stop_error)

    def status(self) -> dict:
        with self._lock:
            elapsed = (self._end or monotonic()) - self._start if self._start else 0
            example = (
                f"iperf3 -c {self.addresses[0]} -p {self.port} -t 3 -J"
                if self.addresses
                else ""
            )
            return {
                "schema": "network.server/1",
                "remaining_s": None
                if self.mode == "persistent"
                else max(0, self.seconds - round(elapsed, 2)),
                "state": self._state,
                "bind": self.bind,
                "port": self.port,
                "mode": self.mode,
                "elapsed": round(elapsed, 2),
                "client": self._client,
                "error": " ".join(filter(None, (self._error, self._stop_error))),
                "example": example,
                "addresses": self.addresses.copy(),
                "limits": self.limits.copy(),
                "running": bool(self._stop_error)
                or self._state in {"Starting", "Ready", "Testing", "Stopping"},
                "engine": self.version,
            }
