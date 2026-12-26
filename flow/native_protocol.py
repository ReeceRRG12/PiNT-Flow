"""PiNT Flow TCP/1. One TLS stream, fixed records, no peer-sized allocations."""

from __future__ import annotations

import ipaddress
import math
import select
import ssl
import struct
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass

# The IP-only format is distinct from the original invitation-based 0.4 header.
MAGIC = b"PNTI\x01"
# A separate version prevents a limited listener or an older peer accepting a speed test.
SPEED_MAGIC = b"PNTI\x02"
SPEED_SECONDS = 10
_REQUEST = struct.Struct("!5s4s4sHBBII")
_TERMS = struct.Struct("!BBII")
_LENGTH = struct.Struct("!I")
SPEED_CHUNK = 16 * 1024 - _LENGTH.size  # One length and payload fit a TLS record.
_DIRECTIONS = ("upload", "download", "sequential")
TICKS = 100
POLL = 0.1
# Seconds after the planned end for data already sent to arrive. This covers a short stall
# and the queue on a slow link.
DRAIN = 3


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Terms:
    direction: str
    duration: int
    bps: int

    def __post_init__(self):
        if (
            self.direction not in _DIRECTIONS
            or type(self.duration) is not int
            or not 1 <= self.duration <= 10
            or type(self.bps) is not int
            or not (self.speed_test or 100_000 <= self.bps <= 100_000_000)
        ):
            raise ValueError("Limited tests require 1 to 10 seconds and 0.1 to 100 Mbps.")

    @property
    def speed_test(self):
        return (
            self.bps == 0 and self.direction == "sequential" and self.duration == SPEED_SECONDS
        )

    @property
    def magic(self):
        return SPEED_MAGIC if self.speed_test else MAGIC

    @property
    def legs(self):
        return ("upload", "download") if self.direction == "sequential" else (self.direction,)

    @property
    def budget(self):
        return self.duration * self.bps // 8

    @property
    def chunk(self):
        if self.speed_test:
            return SPEED_CHUNK
        return (self.bps + 8 * TICKS - 1) // (8 * TICKS)

    def fields(self):
        return _DIRECTIONS.index(self.direction), self.duration, self.bps, self.budget


class Guard:
    """One hard lifetime, including setup, plus shorter deadlines for each operation."""

    def __init__(self, cancel, lifetime, verify=lambda: None, clock=time):
        self.cancel = cancel
        self.verify = verify
        self.now = clock.monotonic
        # A timed condition wait can round a 10 ms frame slot to a much
        # longer OS scheduling interval. Use the clock's short sleep instead.
        self.sleep = getattr(clock, "sleep", cancel.wait)
        self.mac_timer = clock is time and sys.platform == "darwin"
        self.wall = clock.time
        self.start = self.now()
        self.wall_start = self.wall()
        self.expires = self.start + lifetime
        self.next_check = self.start
        self.limit = math.inf  # Deadline of the read or write in progress.

    def check(self, deadline, *, force=False):
        if self.cancel.is_set():
            raise Cancelled
        now = self.now()
        if now >= min(deadline, self.expires):
            raise TimeoutError("Session deadline reached.")
        if abs((self.wall() - self.wall_start) - (now - self.start)) > 1:
            raise ValueError("System sleep or clock change detected. Start a new session.")
        if force or now >= self.next_check:
            self.verify()
            self.next_check = now + 0.25
            if self.cancel.is_set():
                raise Cancelled
            if self.now() >= min(deadline, self.expires):
                raise TimeoutError("Session deadline reached.")

    def overdue(self):
        return self.cancel.is_set() or self.now() >= min(self.limit, self.expires)

    def pause_until(self, target, deadline, sleep):
        while True:
            self.check(deadline)
            remaining = target - self.now()
            if remaining <= 0:
                return
            delay = min(1 / TICKS, remaining, deadline - self.now(), self.expires - self.now())
            if delay > 0:
                sleep(delay)


@contextmanager
def frame_timer(guard):
    """Use one private timer per sending leg. Never spin or change system timer settings."""
    if not guard.mac_timer:
        yield guard.sleep
        return
    # Darwin sys/event.h. NOTE_CRITICAL minimises coalescing for this timer only.
    flags = getattr(select, "KQ_NOTE_NSECONDS", 0x04) | getattr(
        select, "KQ_NOTE_CRITICAL", 0x20
    )
    with closing(select.kqueue()) as timer:

        def wait(delay):
            event = select.kevent(
                1,
                filter=select.KQ_FILTER_TIMER,
                flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                fflags=flags,
                data=max(1, int(delay * 1_000_000_000)),
            )
            result = timer.control([event], 1, POLL)
            if not result or result[0].flags & select.KQ_EV_ERROR:
                raise TimeoutError("The Mac pacing timer did not fire.")

        yield wait


class Wire:
    """Adapt a non-blocking TLS stream to bounded exact reads and writes."""

    def __init__(self, tls, guard, wait_io):
        self.tls = tls
        self.guard = guard
        self.wait_io = wait_io

    def perform(self, operation, deadline):
        while True:
            self.guard.check(deadline)
            self.guard.limit = deadline
            try:
                result = operation()
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError) as exc:
                writing = isinstance(exc, ssl.SSLWantWriteError)
            except OSError:
                # A session that ran out of time says so, not that its socket closed.
                self.guard.check(deadline)
                raise
            else:
                self.guard.check(deadline)
                return result
            finally:
                self.guard.limit = math.inf
            self.wait_io(writing, deadline)

    def send(self, data, deadline, *, start_before=None):
        """Return False only if the frame missed its first write opportunity."""
        remaining = memoryview(data)

        def write():
            nonlocal start_before
            # perform() checks the adapter first. That check can take us past the cutoff.
            if start_before is not None and self.guard.now() >= start_before:
                return None
            # Once TLS has seen the frame, partial writes and WANT_* must finish it.
            start_before = None
            return self.tls.send(remaining)

        while remaining:
            count = self.perform(write, deadline)
            if count is None and start_before is not None:
                return False
            if not count:
                raise ConnectionError("Peer closed during send.")
            remaining = remaining[count:]
        return True

    def read(self, size, deadline):
        result = bytearray()
        while len(result) < size:
            part = self.perform(lambda: self.tls.recv(size - len(result)), deadline)
            if not part:
                raise ConnectionError("Peer closed during receive.")
            result.extend(part)
        return bytes(result)

    def expect(self, expected, deadline):
        if self.read(len(expected), deadline) != expected:
            raise ValueError("Unexpected PiNT Flow protocol message.")


def _addresses(client, server, port):
    return ipaddress.IPv4Address(client).packed, ipaddress.IPv4Address(server).packed, port


def request(wire, endpoints, terms, deadline):
    wire.guard.check(deadline, force=True)
    wire.send(_REQUEST.pack(terms.magic, *_addresses(*endpoints), *terms.fields()), deadline)
    wire.expect(b"Y" + _TERMS.pack(*terms.fields()), deadline)
    wire.guard.check(deadline, force=True)
    wire.send(b"G", deadline)


def approve(wire, endpoints, max_bps, max_duration, deadline):
    version, source, dest, port, mode, duration, bps, budget = _REQUEST.unpack(
        wire.read(_REQUEST.size, deadline)
    )
    if version not in (MAGIC, SPEED_MAGIC):
        raise ValueError("Unrecognised PiNT Flow IP test version.")
    if (source, dest, port) != _addresses(*endpoints) or mode >= len(_DIRECTIONS):
        raise ValueError("Unrecognised endpoint or direction.")
    terms = Terms(_DIRECTIONS[mode], duration, bps)
    if version != terms.magic or terms.speed_test != (max_bps == 0):
        raise ValueError("Choose the same test mode on the server and client.")
    if bps > max_bps or duration > max_duration or budget != terms.budget:
        raise ValueError(
            "Request exceeds the approved test limits or has an invalid byte budget."
        )
    if wire.guard.now() + len(terms.legs) * duration >= wire.guard.expires:
        raise TimeoutError("Insufficient listener lifetime for the requested test.")
    wire.guard.check(deadline, force=True)
    wire.send(b"Y" + _TERMS.pack(*terms.fields()), deadline)
    wire.expect(b"G", deadline)
    return terms


@dataclass(frozen=True)
class Report:
    # Receiver-observed elapsed microseconds and application bytes per one-second window.
    micros: int
    counts: tuple[int, ...]
    origin: float
    uncertainty: float
    # Most that the receiver's clock could have started after the sender's, unseen.
    late: float = 0


def _report_format(terms):
    counter = "Q" if terms.speed_test else "I"
    return struct.Struct("!I" + counter * terms.duration)


def window_fits(seconds, duration):
    """Whether a receiver's measured time is plausible for the planned duration."""
    return duration - 0.1 <= seconds <= duration + DRAIN


def _check_report(terms, micros, counts, sent):
    if (
        sent <= 0
        or (not terms.speed_test and sent > terms.budget)
        or sum(counts) != sent
        or not window_fits(micros / 1e6, terms.duration)
    ):
        raise ValueError("Invalid receiver totals or timing.")
    if terms.speed_test:
        if any(count % SPEED_CHUNK for count in counts):
            raise ValueError("Invalid speed test frame totals.")
        return
    total = 0
    for second, count in enumerate(counts, 1):
        total += count
        if total > terms.bps * second // 8 + 5 * terms.chunk:
            raise ValueError("Receiver counts exceed the permitted pacing window.")


def transmit(wire, terms, *, on_start=None):
    guard = wire.guard
    setup = guard.now() + 2
    wire.expect(b"R", setup)
    guard.check(setup, force=True)
    start = guard.now()
    end = start + terms.duration
    if end >= guard.expires:
        raise TimeoutError("Insufficient time to send the requested transfer.")
    wire.send(b"S", end)
    if on_start:
        on_start()
    if terms.speed_test:
        # TCP backpressure sets the rate. Reuse a single frame and check the clock
        # before every new write. Only the current frame can finish after the cutoff.
        frame = _LENGTH.pack(SPEED_CHUNK) + bytes(SPEED_CHUNK)
        sent = 0
        while wire.send(frame, end + DRAIN, start_before=end):
            sent += SPEED_CHUNK
    else:
        sent = _send_limited(wire, terms, start, end)
    wire.send(_LENGTH.pack(0), end + DRAIN)
    fmt = _report_format(terms)
    micros, *counts = fmt.unpack(wire.read(fmt.size, end + DRAIN + 1))
    _check_report(terms, micros, counts, sent)
    # Receiver start lies between sending S and receiving the report less its duration.
    slack = guard.now() - start - micros / 1e6
    if slack < -0.005:
        raise ValueError("Receiver time exceeds the local measurement window.")
    slack = max(slack, 0)
    return Report(micros, tuple(counts), start + slack / 2, slack / 2, slack)


def _send_limited(wire, terms, start, end):
    # Keep no credit for missed slots. At most one 10 ms quantum in each slot.
    guard = wire.guard
    payload = bytes(terms.chunk)
    sent = slot = 0
    limit = end + DRAIN
    with frame_timer(guard) as sleep:
        while slot < terms.duration * TICKS:
            guard.pause_until(start + slot / TICKS, limit, sleep)
            now = guard.now()
            slot = max(slot, int((now - start) * TICKS))
            if slot >= terms.duration * TICKS:
                break
            amount = ((slot + 1) * terms.bps // (8 * TICKS)) - (slot * terms.bps // (8 * TICKS))
            frame = _LENGTH.pack(amount) + payload[:amount]
            if not wire.send(frame, limit, start_before=end):
                break
            sent += amount
            slot += 1
        guard.pause_until(end, limit, sleep)
    return sent


def receive(wire, terms, *, on_start=None):
    guard = wire.guard
    setup = guard.now() + 2
    guard.check(setup, force=True)
    ready = guard.now()  # The sender waits for R, so it cannot start before this.
    wire.send(b"R", setup)
    wire.expect(b"S", setup)
    start = guard.now()
    deadline = start + terms.duration + DRAIN
    if on_start:
        on_start()
    ticks = [0] * (terms.duration * TICKS)
    received = 0
    # Start with 50 ms of credit and any wait for S. After that or a later pause, up to half
    # a second of data can catch up.
    allowance, last = 5 * terms.chunk, ready
    ceiling = TICKS // 2 * terms.chunk
    frame_count = 0
    held = 0
    while True:
        (size,) = _LENGTH.unpack(wire.read(_LENGTH.size, deadline))
        if not size:
            break
        frame_count += 1
        if terms.speed_test:
            if size != SPEED_CHUNK:
                raise ValueError("Invalid speed test frame length.")
        elif frame_count > terms.duration * TICKS:
            raise ValueError("Too many payload frames.")
        elif size > terms.chunk or received + size > terms.budget:
            raise ValueError("Peer exceeded the frame or transfer limit.")
        wire.read(size, deadline)
        now = guard.now()
        if not terms.speed_test:
            allowance = min(ceiling, allowance + (now - last) * terms.bps / 8) - size
            if allowance < 0:
                raise ValueError(
                    "Receiver observed a burst beyond the pacing limit. Check queueing and host scheduling."
                )
            last = now
            # Even if a slow finish hides a delay in S, the sender starts at most
            # one frame per slot. Frame n proves at least n - 1 slots have elapsed.
            held = max(held, (frame_count - 1) / TICKS - (now - start))
        received += size
        ticks[min(int((now - start) * TICKS), len(ticks) - 1)] += size
    elapsed = guard.now() - start
    # The sender runs for the full duration, so a shorter time here means that S was held up.
    # Count that wait like any other. Data that queued behind S would read high without it.
    held = min(max(terms.duration - elapsed, held), start - ready)
    micros = round((elapsed + held) * 1e6)
    counts = [0] * terms.duration
    for tick, size in enumerate(ticks):
        counts[min(int(tick / TICKS + held), terms.duration - 1)] += size
    _check_report(terms, micros, counts, received)
    wire.send(_report_format(terms).pack(micros, *counts), deadline)
    return Report(micros, tuple(counts), start - held, 0, start - ready - held)


def serve(wire, endpoints, max_bps, max_duration, deadline, *, on_approved=None):
    terms = approve(wire, endpoints, max_bps, max_duration, deadline)
    for index, direction in enumerate(terms.legs):
        if wire.guard.now() + (len(terms.legs) - index) * terms.duration >= wire.guard.expires:
            raise TimeoutError("Insufficient lifetime remaining for the requested transfer.")
        if index == 0 and on_approved:
            on_approved()
        (receive if direction == "upload" else transmit)(wire, terms)
    wire.send(b"F", wire.guard.now() + 1)
    wire.expect(b"A", wire.guard.now() + 1)
