"""Explicit, paired AV tests. The two operators approve the same plan locally."""

import queue
import re
import time
from dataclasses import asdict, dataclass, replace
from ipaddress import IPv4Address

from ..model import utc
from ..safety import require_live
from ..transport import Gate, join
from .iperf import Iperf
from .plan import CATALOGUE, SEQUENCE, SUPERVISION, preview
from .session import sequence
from .supervision import Halt, Supervisor

PAIR_SECONDS = SUPERVISION["invitation_s"]


@dataclass(frozen=True)
class Link:
    local_ip: str
    peer_ip: str
    port: int = 5201
    control_port: int = SUPERVISION["control_port"]

    def validate(self):
        for text in (self.local_ip, self.peer_ip):
            try:
                ip = IPv4Address(text)
            except ValueError:
                raise ValueError("Enter the local and peer IPv4 addresses.") from None
            if (
                str(ip) != text
                or ip.is_loopback
                or ip.is_multicast
                or ip.is_reserved
                or ip.packed[0] == 0
            ):
                raise ValueError("Use two unicast IPv4 addresses on separate computers.")
        if self.local_ip == self.peer_ip:
            raise ValueError("Choose a different computer for the AV peer.")
        if any(
            type(port) is not int or not 1 <= port <= 65535
            for port in (self.port, self.control_port)
        ):
            raise ValueError("Choose ports between 1 and 65535.")
        if self.port == self.control_port:
            raise ValueError("Choose different data and control ports.")

    def opposite(self):
        return Link(self.peer_ip, self.local_ip, self.port, self.control_port)


def valid_invitation(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[a-f0-9]{64}\.[A-Za-z0-9_-]{43}", value) is not None
    )


def _client_settings(settings, peer):
    settings.rates()
    return (
        replace(settings, local="decoder" if settings.local == "encoder" else "encoder")
        if peer
        else settings
    )


def preview_live(settings, link, *, peer):
    link.validate()
    plan = _client_settings(settings, peer)
    path = link.opposite() if peer else link
    if plan.iperf_direction == "download":
        path = path.opposite()
    return (
        f"{path.local_ip} → {path.peer_ip} · iPerf3 TCP/UDP {link.port} · control TCP {link.control_port}\n"
        f"{preview(plan, live=True)}\n"
        f"One invitation · {PAIR_SECONDS} s to pair before the test · supervised at {path.peer_ip}"
    )


def _paired(settings, link, channel, owner, peer, cancel, progress):
    """Called only for an authenticated channel, or with in-memory test doubles."""
    if cancel.is_set():
        raise ValueError("AV pairing cancelled.")
    if channel.address != link.peer_ip:
        raise ValueError("The AV connection is from a different address.")
    client_link = link.opposite() if peer else link
    supervisor = Supervisor(
        channel, owner, settings, link, peer, cancel, progress, time.monotonic
    )
    hello = {
        "protocol": SUPERVISION["protocol"],
        "settings": asdict(settings),
        "link": asdict(client_link),
        "rates": settings.rates(),
        "sequence": SEQUENCE["schema"],
        "catalogue": CATALOGUE["schema"],
        "target_mbps": settings.target,
    }
    supervisor._send("plan", hello)
    try:
        supervisor.expect("plan", hello, time.monotonic() + 5)
    except Halt as exc:
        raise ValueError(str(exc)) from None
    metadata = dict(
        client_ip=client_link.local_ip,
        peer_ip=client_link.peer_ip,
        port=link.port,
        control_port=link.control_port,
        started_utc=utc(),
        supervised_by="peer" if settings.iperf_direction == "upload" else "client",
    )
    return sequence(
        settings,
        dict(source="live", scenario=None, measurement=metadata),
        cancel,
        supervisor.measure,
    )


def _prepare(settings, link, engine, peer, approved, cancel, *, expected_device=None):
    if approved is not True or cancel.is_set():
        raise ValueError("Confirm an isolated network or a maintenance window for this test.")
    require_live()
    link.validate()
    plan = _client_settings(settings, peer)
    # Adapter approval is local to each operator. It never enters the shared Link.
    return plan, Iperf(plan, link, engine, peer, expected_device=expected_device)


def run_client(
    settings, link, engine, invitation, *, approved, cancel, progress, expected_device=None
):
    if not valid_invitation(invitation):
        raise ValueError("Enter the complete private AV invitation.")
    plan, owner = _prepare(
        settings, link, engine, False, approved, cancel, expected_device=expected_device
    )
    progress("Joining the approved AV peer…")
    channel = join(
        link.peer_ip, link.control_port, invitation, source=link.local_ip, cancel=cancel
    )
    try:
        return _paired(plan, link, channel, owner, False, cancel, progress)
    finally:
        channel.close()


def run_peer(
    settings, link, engine, *, approved, cancel, progress, invite, expected_device=None
):
    plan, owner = _prepare(
        settings, link, engine, True, approved, cancel, expected_device=expected_device
    )
    if cancel.is_set():
        raise ValueError("AV pairing cancelled.")
    incoming = queue.Queue(maxsize=1)
    gate = Gate(link.local_ip, link.control_port, incoming.put_nowait)
    try:
        if cancel.is_set():
            raise ValueError("AV pairing cancelled.")
        expires = time.monotonic() + PAIR_SECONDS
        invite(gate.invite(PAIR_SECONDS))
        progress("Waiting for the approved AV client…")
        check_at = 0
        while not cancel.is_set():
            now = time.monotonic()
            if now >= expires:
                raise ValueError("The AV invitation expired.")
            if now >= check_at:
                owner.check()
                check_at = now + 0.5
            try:
                channel = incoming.get(timeout=0.05)
            except queue.Empty:
                continue
            invite("")
            return _paired(plan, link, channel, owner, True, cancel, progress)
        raise ValueError("AV pairing cancelled.")
    finally:
        gate.close()
        invite("")
