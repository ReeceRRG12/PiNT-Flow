"""Public standalone PiNT Flow TCP/1 entry points and network.run/1 receiver evidence."""

from __future__ import annotations

import ipaddress
import ssl
import time
from datetime import datetime, timedelta

from . import native_io as io
from . import native_protocol as protocol
from . import network
from .cancellation import finish_measurement
from .model import Plan, new_run, utc
from .native_io import (
    DEFAULT_LIFETIME,
    MAX_LIFETIME,
    MIN_SPEED_LIFETIME,
    NAME,
    PORT,
    NativeServer,
)
from .safety import require_live

__all__ = [
    "DEFAULT_LIFETIME",
    "MAX_LIFETIME",
    "MIN_SPEED_LIFETIME",
    "NAME",
    "PORT",
    "NativeServer",
    "run_ip",
    "speed_plan",
    "validate_plan",
]


def speed_plan(*, bind: str, host: str, port: int = PORT) -> Plan:
    """One LAN speed test. No target rate, ten seconds per direction."""
    return Plan(
        bind=bind,
        host=host,
        port=port,
        direction="sequential",
        duration=protocol.SPEED_SECONDS,
        rate=0,
    )


def _terms(plan):
    bps = 0 if plan.rate == 0 else io.rate_bps(plan.rate)
    return protocol.Terms(plan.direction, plan.duration, bps)


def validate_plan(plan: Plan):
    plan.validate()
    io.validate_address(plan.bind)
    io.validate_address(plan.host)
    io.validate_port(plan.port)
    source = ipaddress.IPv4Address(plan.bind)
    peer = ipaddress.IPv4Address(plan.host)
    if source.is_loopback != peer.is_loopback or (source == peer and not source.is_loopback):
        raise ValueError("Use two different LAN hosts or select loopback on both sides.")
    if (
        plan.protocol != "TCP"
        or plan.streams != 1
        or plan.repetitions != 1
        or plan.interval != 1
        or plan.warmup
        or plan.idle
        or plan.recovery
        or plan.dscp != -1
        or plan.probe
        or plan.probe_port
        or plan.payload != Plan.payload
        or plan.cooldown != Plan.cooldown
        or plan.timeout > 5
    ):
        raise ValueError("Use a single native TCP stream with the standard reporting settings.")
    _terms(plan)


def _append(record, direction, report, terms, start, emit):
    anchor = datetime.fromisoformat(record["started"])
    offset = report.origin - start
    duration = report.micros / 1e6
    total = sum(report.counts)
    if report.late > 0.2:
        record["warnings"].append(
            f"Timing of the {direction} may have started up to {report.late:.1f} s late, so its "
            f"rate could read up to {100 * report.late / duration:.0f}% high."
        )
    if duration > terms.duration + 1:
        record["warnings"].append(
            f"The last of the {direction} arrived {duration - terms.duration:.1f} s after the "
            "test ended. Its rate includes that wait."
        )
    if not terms.speed_test and total < terms.budget:
        record["warnings"].append(
            f"{direction.title()} delivered fewer bytes than the cap. Missed pacing slots "
            "are skipped. The sender or network may have limited this result."
        )
    record["legs"].append(
        dict(
            direction=direction,
            repetition=1,
            start=offset,
            end=offset + duration,
            byte_limit=terms.budget,
            rate_bps=terms.bps,
            receiver_timing={
                direction: dict(
                    origin=offset,
                    method="receiver-window",
                    uncertainty_ms=report.uncertainty * 1000,
                )
            },
            observed=record["observed"],
        )
    )

    def metric(count, seconds):
        return dict(
            direction=direction,
            role="receiver",
            repetition=1,
            seconds=seconds,
            bytes=count,
            mbps=8 * count / seconds / 1e6,
        )

    for index, count in enumerate(report.counts):
        end = duration if index == terms.duration - 1 else index + 1
        point = dict(
            **metric(count, end - index),
            omitted=False,
            start=offset + index,
            end=offset + end,
            start_utc=(anchor + timedelta(seconds=offset + index)).isoformat(),
            end_utc=(anchor + timedelta(seconds=offset + end)).isoformat(),
            timing_source="receiver-window",
            timing_uncertainty_ms=report.uncertainty * 1000,
        )
        record["intervals"].append(point)
        emit("interval", point)
    summary = metric(total, duration)
    record["summaries"].append(summary)
    emit("summary", summary)


def _request(wire, endpoints, terms, deadline):
    try:
        protocol.request(wire, endpoints, terms, deadline)
    except (ssl.SSLEOFError, ConnectionError) as exc:
        # The protocol closes on a refusal without sending the client a reason.
        raise ConnectionError(
            "The server closed the connection before the test started. Select the same test "
            "mode at both ends, then check the server's limits and remaining time."
        ) from exc


def _client(plan, cancel, emit, *, endpoint_id=None, simulation=None, expected_device=None):
    validate_plan(plan)
    simulated = simulation is not None
    record = new_run(plan, NAME, simulated=simulated)
    record["profile"] = NAME
    if endpoint_id:
        record["endpoint_id"] = endpoint_id
    terms = _terms(plan)
    start = time.monotonic()

    def phase(name):
        row = dict(name=name, at=time.monotonic() - start, utc=utc())
        record["phases"].append(row)
        emit("phase", row)
        if cancel.is_set():
            raise protocol.Cancelled

    try:
        phase("setup")
        if simulated:
            path = dict(
                source=plan.bind,
                destination=plan.host,
                interface="Memory",
                family="IPv4",
                kind="Simulation",
                warnings=[],
            )
            record["warnings"].append("In-memory simulation. No network path was measured.")
        else:
            require_live()
            path = network.native_path(
                plan.host, plan.port, plan.bind, expected_device=expected_device
            )
        record["path"] = path
        emit("path", path)
        if not terms.speed_test:
            record["warnings"].append(
                "Capped application payload. Maximum link capacity is unknown."
            )
        if not simulated and ipaddress.IPv4Address(plan.host).is_loopback:
            record["warnings"].append("Loopback bypasses the physical network.")
        if not simulated:
            record["warnings"].append("IP test. Peer identity was not verified.")
        endpoints = (plan.bind, plan.host, plan.port)

        def verify():
            if not simulated:
                network.verify_device(plan.bind, path["interface"])

        guard = protocol.Guard(
            cancel, plan.timeout + plan.estimate + 6 * len(terms.legs), verify
        )
        deadline = guard.start + plan.timeout
        guard.check(deadline)
        connection = (simulation if simulated else io.connect)(plan, path, guard, deadline)
        with connection as wire:
            wire.perform(wire.tls.do_handshake, deadline)
            _request(wire, endpoints, terms, deadline)
            record["observed"] = dict(
                source=plan.bind,
                destination=plan.host,
                port=plan.port,
            )
            for direction in terms.legs:
                transfer = protocol.transmit if direction == "upload" else protocol.receive
                report = transfer(wire, terms, on_start=lambda: phase("measured"))
                _append(record, direction, report, terms, start, emit)
            phase("finalising")
            wire.expect(b"F", guard.now() + 1)
            guard.check(guard.expires, force=True)
            wire.send(b"A", guard.now() + 1)
        record["outcome"] = "simulated" if simulated else "completed"
    except protocol.Cancelled:
        record["outcome"] = "cancelled"
    except (ValueError, OSError, RuntimeError) as exc:
        record["outcome"] = "partial" if record["summaries"] else "failed"
        record["warnings"].append(str(exc) or "Native session stopped.")
    finally:
        ended = utc()
        record.update(
            ended=ended if ended >= record["started"] else None,
            elapsed=time.monotonic() - start,
        )
        if finish_measurement(cancel):
            record["outcome"] = "cancelled"
        if record["summaries"] and record["path"].get("kind") == "Unknown":
            _name_adapter(record["path"])
    return record


def _name_adapter(path):
    """Fill in the adapter's type once the test is over. A Mac runs a system command for it."""
    try:
        rows = network.interfaces()
    except Exception:  # noqa: BLE001 - A finished result matters more than this label.
        return
    for row in rows:
        if row["name"] == path["interface"]:
            path.update(kind=row["kind"], speed_mbps=row["speed_mbps"])


def run_ip(plan, cancel, emit=lambda *_: None, *, endpoint_id=None, expected_device=None):
    """Run one capped test against an explicitly selected, unverified IP peer."""
    require_live()
    return _client(plan, cancel, emit, endpoint_id=endpoint_id, expected_device=expected_device)
