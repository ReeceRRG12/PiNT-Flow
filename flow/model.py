"""Immutable settings shared by local and managed clients. SI units throughout."""

import json
import math
import platform
import socket
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from .brand import VERSION


def utc():
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class Plan:
    host: str = "127.0.0.1"
    port: int = 5201
    bind: str = ""
    duration: int = 3
    rate: float = 20
    direction: str = "upload"
    protocol: str = "TCP"
    warmup: int = 0
    idle: int = 0
    recovery: int = 0
    interval: float = 1
    streams: int = 1
    repetitions: int = 1
    cooldown: int = 1
    payload: int = 1200
    dscp: int = -1
    timeout: int = 5
    probe: str = ""
    probe_port: int = 0

    @property
    def legs(self):
        return ("upload", "download") if self.direction == "sequential" else (self.direction,)

    @property
    def per_stream(self):
        return int(self.rate * 1e6 / self.streams)

    @property
    def load(self):
        return self.per_stream * self.streams * (2 if self.direction == "bidir" else 1) / 1e6

    @property
    def estimate(self):
        return (
            self.idle + self.recovery + (self.warmup + self.duration) * len(self.legs)
        ) * self.repetitions + self.cooldown * (self.repetitions - 1)

    def validate(self, *, ceiling=False):
        """Check one test, or the most that a managed device will accept."""
        from .network import validate_bind, validate_host

        validate_host(self.host)
        if not isinstance(self.bind, str) or not isinstance(self.probe, str):
            raise ValueError("Invalid address")
        if self.bind:
            validate_bind(self.bind)
        if self.probe:
            validate_host(self.probe)
        if self.direction not in (
            "upload",
            "download",
            "sequential",
            "bidir",
        ) or self.protocol not in ("TCP", "UDP"):
            raise ValueError("Unknown direction or protocol")
        for name, low, high in (
            ("port", 1, 65535),
            ("duration", 1, 600),
            ("warmup", 0, 60),
            ("idle", 0, 120),
            ("recovery", 0, 120),
            ("streams", 1, 16),
            ("repetitions", 1, 10),
            ("cooldown", 0, 120),
            ("payload", 16, 65507),
            ("dscp", -1, 63),
            ("timeout", 1, 30),
            ("probe_port", 0, 65535),
            ("interval", 0.25, 10),
            ("rate", 0, 10000),
        ):
            value = getattr(self, name)
            allowed = (float, int) if name in ("rate", "interval") else (int,)
            if (
                type(value) not in allowed
                or not low <= value <= high
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name.title()} must be in the range {low} to {high}")
        if self.interval > self.duration:
            raise ValueError("The reporting interval exceeds the test duration.")
        if self.protocol == "UDP" and not self.rate:
            raise ValueError("UDP requires a finite offered rate.")
        if self.rate and self.per_stream < 1:
            raise ValueError("Requested rate below one bit/s per stream")
        if self.probe_port and (not self.probe or self.probe_port == self.port):
            raise ValueError(
                "Use a separate authorised TCP service on a different port for latency."
            )
        if self.estimate > 3600 or (
            not ceiling and self.estimate * self.streams / self.interval > 40000
        ):
            raise ValueError(
                "Reduce duration, streams or repetitions, or increase the reporting interval to bound data collection."
            )


def revision(plan):
    return str(
        uuid5(NAMESPACE_URL, "network.profile/1/" + json.dumps(asdict(plan), sort_keys=True))
    )


def new_run(plan: Plan, engine, *, simulated=False):
    group = str(uuid4())
    return dict(
        schema="network.run/1",
        id=str(uuid4()),
        source="simulated" if simulated else "live",
        experiment_id=group,
        group_id=group,
        endpoint_id=str(uuid4()),
        profile_revision=revision(plan),
        profile="Custom",
        label="",
        notes="",
        beacon_code="",
        clock={"method": "local", "offset_ms": None, "uncertainty_ms": None, "samples": 0},
        app=VERSION,
        os="In memory" if simulated else platform.platform(),
        host="Simulation" if simulated else socket.gethostname(),
        role="client",
        started=utc(),
        engine=engine if isinstance(engine, str) else engine.version,
        config=asdict(plan),
        warnings=[],
        intervals=[],
        summaries=[],
        phases=[],
        legs=[],
        raw=[],
        units={"rate": "Mbps", "time": "s", "rtt": "ms", "transfer": "bytes"},
        outcome="invalid",
    )
