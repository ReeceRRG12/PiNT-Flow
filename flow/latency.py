"""Independent latency measurements, one authorised destination per probe."""

from __future__ import annotations

import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from ipaddress import ip_address
from pathlib import Path
from statistics import median

from .network import (
    _same,
    _system_dir,
    bind_device,
    inspect_path,
    mac_lan_ipv4,
    validate_bind,
    validate_host,
    verify_device,
    verify_mac_binding,
)
from .safety import require_live

_INTERVAL = 1.0
_TIMEOUT = 0.9
_PHASES = ("idle", "measured", "recovery")


def statistics(samples: list[dict]) -> dict:
    """One method and one endpoint only. Never average pre-computed percentiles."""
    result = {}
    for phase in _PHASES:
        rows = [s for s in samples if s["phase"] == phase]
        times = sorted(s["rtt_ms"] for s in rows if s["rtt_ms"] is not None)
        n = len(times)
        timeouts = sum(
            s.get("status", "timeout") == "timeout" and s["rtt_ms"] is None for s in rows
        )
        result[phase] = {
            "median": median(times) if n else None,
            "p95": times[math.ceil(n * 0.95) - 1] if n else None,
            "p99": times[math.ceil(n * 0.99) - 1] if n else None,
            "attempts": len(rows),
            "count": n,
            "timeouts": timeouts,
            "timeout_rate": 100 * timeouts / len(rows) if rows else None,
            "sparse": n < 100,
        }
    before, during = result["idle"]["median"], result["measured"]["median"]
    result["delta_ms"] = during - before if before is not None and during is not None else None
    return result


def _command(destination: str, bind: str, device: str = "") -> list[str]:
    v6 = ":" in destination
    if device and sys.platform != "darwin":
        raise ValueError(
            "System ping cannot guarantee both source and device here. Use a separate approved TCP endpoint."
        )
    if sys.platform == "win32":
        if bind and not v6:
            raise ValueError(
                "Windows ping source binding requires IPv6. Select automatic routing or a separate approved TCP endpoint."
            )
        args = [
            str(Path(_system_dir()) / "ping.exe"),
            "/6" if v6 else "/4",
            "/n",
            "1",
            "/w",
            "800",
        ]
        return args + (["/S", bind] if bind else []) + [destination]
    if sys.platform == "darwin":
        args = ["/sbin/ping6" if v6 else "/sbin/ping", "-n", "-c", "1"]
        if device:
            args.extend(["-B" if v6 else "-b", device])
        return args + (["-S", bind] if bind else []) + [destination]
    binary = next((p for p in ("/usr/bin/ping", "/bin/ping") if Path(p).is_file()), None)
    if not binary:
        raise FileNotFoundError(
            "System ping unavailable. Check iputils or choose a separate approved TCP endpoint."
        )
    args = [binary, "-6" if v6 else "-4", "-n", "-c", "1"]
    return args + (["-I", bind] if bind else []) + [destination]


def _icmp(args: list[str]) -> tuple[str, float | None]:
    require_live()
    try:
        reply = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return "timeout", None
    text = reply.stdout.lower()
    windows = sys.platform == "win32"
    # Windows translates the words around the time and the loss, but not the figures.
    value = re.search(r"([=<])\s*(\d+(?:[.,]\d+)?)\s*ms\b", text)
    if windows and not value:
        # Some languages translate "ms" as well, and it can arrive garbled. The byte count comes
        # first, but a space follows it.
        value = re.search(r"([=<])(\d+)(?=[^\s\d.,])", text)
    if reply.returncode == 0 and value:
        if value[1] == "<":
            return "below_resolution", None
        return "ok", float(value[2].replace(",", "."))
    # Windows counts "Destination host unreachable" as a reply. It has no figures, and the next
    # attempt may still work, so it is one lost attempt like any other.
    unreachable = windows and reply.returncode == 0 and not re.search(r"[=<]\d", text)
    lost = re.search(r"\b100(?:\.0+)?\s*%|%\s*100\b", text)
    if unreachable or lost or "timed out" in text:
        return "timeout", None
    raise OSError("System ping denied, unsupported or returned an unrecognised reply.")


def _tcp(
    destination: str, port: int, source: str, device: str = ""
) -> tuple[str, float | None]:
    require_live()
    family = socket.AF_INET6 if ":" in destination else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as connection:
        connection.settimeout(_TIMEOUT)
        if device:
            bind_device(connection, device, source)
        connection.bind((source, 0))
        if device and mac_lan_ipv4(source):
            verify_mac_binding(connection, device, source)
        began = time.monotonic()
        try:
            connection.connect((destination, port))
        except TimeoutError:
            return "timeout", None
        return "ok", 1000 * (time.monotonic() - began)


class Probe:
    """Start once per test. Resolve independently, then pin numeric addresses."""

    def __init__(
        self,
        host: str,
        bind: str = "",
        port: int = 0,
        *,
        listener: tuple[str, int] | None = None,
        group_ports: range = range(0),
        expected_device: str | None = None,
    ):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Use 0 for ICMP or an authorised TCP port from 1 to 65535.")
        self.host = validate_host(host)
        self.bind = validate_bind(bind) if bind else ""
        self.port = port
        self.listener = listener
        self.group_ports = group_ports
        self.expected_device = expected_device
        if self.port and (not listener or not validate_bind(listener[0])):
            raise ValueError(
                "TCP probing requires the pinned iPerf3 listener to check for a collision."
            )
        self._stop = threading.Event()
        self._thread = None
        self.samples = []
        self.warnings = []
        self.path = {}

    def start(
        self, origin: float, phase: Callable[[], str], emit: Callable[[dict], None]
    ) -> None:
        if self._thread or self._stop.is_set():
            raise RuntimeError("Use a fresh latency probe for each test.")
        require_live()
        self._thread = threading.Thread(
            target=self._work, args=(origin, phase, emit), name="latency", daemon=True
        )
        self._thread.start()

    def _work(
        self, origin: float, phase: Callable[[], str], emit: Callable[[dict], None]
    ) -> None:
        try:
            require_live()
            # The routing query opens no TCP connection and sends no probe payload.
            path = inspect_path(
                self.host, self.port or 1, self.bind, expected_device=self.expected_device
            )
            if self._stop.is_set():
                return
            self.path = path
            dest, source = path["destination"], path["source"]
            pin = self.bind or mac_lan_ipv4(source)
            device = path["interface"] if pin and not ip_address(source).is_loopback else ""
            if self.bind and not _same(source, self.bind):
                raise ValueError("Latency source differs from the selected address.")
            if self.port:
                # Only the pinned address tells us whether a hostname points at the server.
                reserved = self.port == self.listener[1] or self.port in self.group_ports
                if reserved and _same(dest, self.listener[0]):
                    raise ValueError(
                        "Choose a separate TCP endpoint. An iPerf3 listener cannot be used for latency."
                    )
            else:
                bind = self.bind if sys.platform == "win32" and ":" not in dest else source
                args = _command(dest, bind, device)
            previous = None
            while not self._stop.is_set():
                require_live()
                if device:
                    verify_device(source, device)
                if self._stop.is_set():
                    break
                label = phase()
                now = time.monotonic()
                try:
                    status, rtt = (
                        _tcp(dest, self.port, source, device) if self.port else _icmp(args)
                    )
                except OSError as exc:
                    self.warnings.append(f"Latency probe unavailable. {exc}")
                    status, rtt = "error", None
                sample = {
                    "time": now - origin,
                    "phase": label,
                    "rtt_ms": rtt,
                    "status": status,
                    "interval_s": now - previous if previous is not None else None,
                }
                self.samples.append(sample)
                emit(sample.copy())
                if status == "error":
                    break
                previous = now
                self._stop.wait(max(0, _INTERVAL - (time.monotonic() - now)))
        except (OSError, ValueError) as exc:
            self.warnings.append(f"Latency probe unavailable. {exc}")

    def stop(self) -> dict:
        self._stop.set()
        if self._thread:
            self._thread.join(_TIMEOUT + 0.4)
        samples = list(self.samples)
        stats = statistics(samples)
        warnings = list(self.warnings)
        if not samples and not warnings:
            warnings.append("Latency probe stopped before the first sample.")
        if any(s["status"] == "below_resolution" for s in samples):
            warnings.append(
                "Some replies were below timer resolution and excluded from numeric RTT statistics."
            )
        if any(stats[key]["sparse"] and stats[key]["attempts"] for key in _PHASES):
            warnings.append(
                "Sparse RTT samples. Treat tail percentiles cautiously below 100 replies per phase."
            )
        if samples and all(s["status"] == "timeout" for s in samples):
            warnings.append(
                "No latency probe was answered. Check the target's address and route. "
                "It may also filter this method."
            )
        return {
            "samples": samples,
            "stats": stats,
            "warnings": warnings,
            "available": any(
                s["status"] in ("ok", "timeout", "below_resolution") for s in samples
            ),
            "method": "TCP connect" if self.port else "ICMP",
            "host": self.host,
            "port": self.port,
            "destination": self.path.get("destination"),
            "source": self.path.get("source"),
            "interface": self.path.get("interface"),
            "bind": self.bind,
            "interval_s": _INTERVAL,
            "deadline_s": _TIMEOUT,
        }
