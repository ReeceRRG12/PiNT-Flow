"""Deterministic virtual time, bounded in-memory frames and deliberately interrupted peers."""

import ssl
import struct
from unittest.mock import Mock

import pytest

from flow import native_protocol as p


class Clock:
    def __init__(self):
        self.now = self.drift = 0
        self.stopped = False

    def time(self):
        return self.now + self.drift

    def monotonic(self):
        return self.now

    def wait(self, seconds):
        assert 0 <= seconds <= p.POLL
        self.now += seconds

    def is_set(self):
        return self.stopped


class Frames:
    def __init__(self, incoming=b"", lifetime=30):
        self.input = bytearray(incoming)
        self.output = bytearray()
        self.clock = Clock()
        self.guard = p.Guard(self.clock, lifetime, clock=self.clock)
        self.wire = p.Wire(self, self.guard, self.wait_io)

    def wait_io(self, writing, deadline):
        self.clock.wait(0.05)

    def send(self, data):
        self.output.extend(data)
        return len(data)

    def recv(self, size):
        part = self.input[:size]
        del self.input[:size]
        return bytes(part)


ENDPOINTS = ("192.0.2.50", "192.0.2.51", 5202)
TERMS = p.Terms("sequential", 2, 1_000_000)
SPEED = p.Terms("sequential", 10, 0)


def hello(**changes):
    fields = dict(
        version=p.MAGIC,
        client=b"\xc0\x00\x02\x32",
        server=b"\xc0\x00\x02\x33",
        port=5202,
        mode=2,
        duration=2,
        bps=1_000_000,
        budget=250_000,
    )
    fields.update(changes)
    return p._REQUEST.pack(*fields.values())


@pytest.mark.parametrize(
    "changes",
    [
        dict(version=b"PNTF\x02"),
        dict(version=b"PNTF\x01"),
        dict(client=bytes(4)),
        dict(server=bytes(4)),
        dict(port=5201),
        dict(mode=3),
        dict(duration=3, budget=375_000),
        dict(bps=2_000_000, budget=500_000),
        dict(bps=0, budget=0),
        dict(budget=250_001),
        dict(duration=0, budget=0),
    ],
)
def test_no_load_or_approval_on_wrong_terms(changes):
    f = Frames(hello(**changes))
    with pytest.raises(ValueError):
        p.serve(f.wire, ENDPOINTS, 1_000_000, 2, 5)
    assert not f.output


def test_exact_terms_both_sides_and_fresh_approval():
    approval = b"Y" + p._TERMS.pack(*TERMS.fields())
    client = Frames(approval)
    p.request(client.wire, ENDPOINTS, TERMS, 5)
    assert client.output == hello() + b"G"
    server = Frames(client.output)
    assert p.approve(server.wire, ENDPOINTS, 1_000_000, 2, 5) == TERMS
    assert server.output == approval
    for bad in (b"", b"N" + approval[1:], approval[:-1] + b"\x00"):
        client = Frames(bad)
        with pytest.raises((ValueError, ConnectionError)):
            p.request(client.wire, ENDPOINTS, TERMS, 5)
        assert client.output == hello()
    closed = Frames(hello())
    with pytest.raises(ConnectionError):
        p.serve(closed.wire, ENDPOINTS, 1_000_000, 2, 5)
    assert closed.output == approval


def test_insufficient_server_lifetime_before_or_after_approval():
    f = Frames(hello(), lifetime=4)
    with pytest.raises(TimeoutError):
        p.serve(f.wire, ENDPOINTS, 1_000_000, 2, 5)
    assert not f.output
    f = Frames(hello() + b"G", lifetime=5)
    receive = f.recv

    def slow(size):
        if size == 1:
            f.clock.now = 2
        return receive(size)

    f.recv = slow
    with pytest.raises(TimeoutError):
        p.serve(f.wire, ENDPOINTS, 1_000_000, 2, 5)
    assert f.output == b"Y" + p._TERMS.pack(*TERMS.fields())


@pytest.mark.parametrize("bps", [100_000, 100_011, 999_999, 1_000_000, 52_428_800, 100_000_000])
@pytest.mark.parametrize("duration", [1, 2, 10])
def test_exact_budget_and_measurement_across_range(bps, duration):
    terms = p.Terms("upload", duration, bps)
    counts = tuple((i + 1) * bps // 8 - i * bps // 8 for i in range(duration))
    f = Frames(b"R" + p._report_format(terms).pack(duration * 1_000_000, *counts))
    times, sizes = [], []

    def send(data):
        if len(data) > 4:
            (size,) = p._LENGTH.unpack(data[:4])
            assert len(data) - 4 == size <= terms.chunk
            times.append(f.clock.now)
            sizes.append(size)
        return len(data)

    f.send = send
    report = p.transmit(f.wire, terms)
    assert times == pytest.approx([i / 100 for i in range(duration * 100)])
    assert sum(sizes) == terms.budget == sum(report.counts)
    assert f.clock.now == duration and report.micros == duration * 1_000_000
    # Synthesize receiver arrival times independently, without storing the full payload.
    receiver = Frames()

    def data():
        yield b"S"
        for when, size in zip(times, sizes, strict=True):
            receiver.clock.now = when
            yield p._LENGTH.pack(size)
            yield bytes(size)
        receiver.clock.now = duration
        yield p._LENGTH.pack(0)

    parts = data()
    receiver.recv = lambda size: next(parts)
    received = p.receive(receiver.wire, terms)
    assert received.counts == counts
    assert receiver.output == b"R" + p._report_format(terms).pack(duration * 1_000_000, *counts)


@pytest.mark.parametrize("delay", [0.011, 0.05])
def test_last_frame_can_finish_after_measurement_cutoff(delay):
    f = Frames(b"R")
    starts = []
    write = f.send

    def send(data):
        if len(data) > 4:
            starts.append(f.clock.now)
            if len(starts) == 200:
                f.clock.now += delay
        elif len(data) == 4:
            assert data == bytes(4)
            f.input += p._report_format(TERMS).pack(round(f.clock.now * 1e6), 125_000, 125_000)
        return write(data)

    f.send = send
    report = p.transmit(f.wire, TERMS)
    assert len(starts) == 200 and max(starts) < TERMS.duration
    assert sum(report.counts) == TERMS.budget
    assert report.micros == round((1.99 + delay) * 1e6)
    assert f.output.endswith(bytes(4))


def test_scope_check_that_crosses_cutoff_skips_unsent_frame():
    f = Frames()
    f.clock.now = 1.99
    f.guard.verify = lambda: f.clock.wait(0.01)
    assert not f.wire.send(b"frame", 2.09, start_before=2)
    assert not f.output


def test_in_flight_frame_retries_only_its_remaining_bytes():
    f = Frames()
    f.clock.now = 1.99
    f.send = Mock(side_effect=[ssl.SSLWantWriteError(), 2, 3])
    assert f.wire.send(b"frame", 2.09, start_before=2)
    assert f.clock.now > 2
    assert [bytes(c.args[0]) for c in f.send.call_args_list] == [b"frame", b"frame", b"ame"]


@pytest.mark.parametrize(
    "reason,error", [("expiry", TimeoutError), ("stall", TimeoutError), ("cancel", p.Cancelled)]
)
def test_last_write_still_obeys_limits(reason, error):
    f = Frames(b"R", lifetime=2.005 if reason == "expiry" else 30)

    def send(data):
        if len(data) > 4 and f.clock.now >= 1.99:
            f.clock.now = 2.11 if reason == "stall" else 2.01
            f.clock.stopped = reason == "cancel"
        return len(data)

    f.send = send
    with pytest.raises(error):
        p.transmit(f.wire, TERMS)


def test_delayed_sender_drops_credit_and_reports_receiver_time():
    terms = p.Terms("upload", 1, 1_000_000)
    f = Frames(b"R")
    times = []

    def send(data):
        if len(data) > 4:
            times.append(f.clock.now)
            if len(times) == 1:
                f.clock.now = 0.501
        elif len(data) == 4:
            f.clock.now += 0.08
            f.input += struct.pack("!II", 1_020_000, len(times) * terms.chunk)
        return len(data)

    f.send = send
    report = p.transmit(f.wire, terms)
    assert len(times) == 51 and times[:3] == [0, 0.501, 0.51]
    assert report.micros == 1_020_000
    assert report.uncertainty == pytest.approx(0.03)


@pytest.mark.parametrize(
    "micros,one,two",
    [
        (0, 125000, 125000),
        (1_000_000, 125000, 125000),
        (4_000_000, 125000, 125000),
        (2_000_000, 250000, 0),
        (2_000_000, 125000, 124999),
        (2_000_000, 125000, 125001),
    ],
)
def test_reject_false_receiver_evidence(micros, one, two):
    f = Frames(b"R" + struct.pack("!III", micros, one, two))
    with pytest.raises(ValueError):
        p.transmit(f.wire, TERMS)


def test_burst_after_idle_and_oversize_frames():
    chunk = p._LENGTH.pack(TERMS.chunk) + bytes(TERMS.chunk)
    f = Frames(b"S" + chunk * 6)
    read = f.recv

    def delayed(size):
        if size > 1:
            f.clock.now = 1.5
        return read(size)

    f.recv = delayed
    with pytest.raises(ValueError, match="pacing"):
        p.receive(f.wire, TERMS)
    for size in [TERMS.chunk + 1, 2**32 - 1]:
        f = Frames(b"S" + p._LENGTH.pack(size))
        with pytest.raises(ValueError, match="frame"):
            p.receive(f.wire, TERMS)
        assert f.output == b"R"


def test_fragmentation_stalls_eof_and_cancellation():
    f = Frames()
    f.send = Mock(side_effect=[ssl.SSLWantWriteError(), 1, 2])
    f.recv = Mock(side_effect=[ssl.SSLWantReadError(), b"a", b"bc", b""])
    f.wire.send(b"abc", 1)
    assert f.wire.read(3, 1) == b"abc"
    with pytest.raises(ConnectionError):
        f.wire.read(1, 1)
    f.recv = Mock(side_effect=ssl.SSLWantReadError)
    with pytest.raises(TimeoutError):
        f.wire.read(1, 0.3)
    f.clock.stopped = True
    with pytest.raises(p.Cancelled):
        f.wire.send(b"test", 1)
    assert f.send.call_count == 3


@pytest.mark.parametrize(
    "reason,error",
    [
        ("cancel", p.Cancelled),
        ("sleep", ValueError),
        ("adapter", ValueError),
        ("late", TimeoutError),
    ],
)
def test_stop_during_payload(reason, error):
    f = Frames(b"R")

    def send(data):
        if len(data) > 4:
            if reason == "cancel":
                f.clock.stopped = True
            elif reason == "sleep":
                f.clock.drift = 3
            elif reason == "adapter":
                f.guard.verify = Mock(side_effect=ValueError("address lost"))
                f.clock.now = 0.26
            else:
                f.clock.now = TERMS.duration
        return len(data)

    f.send = Mock(side_effect=send)
    with pytest.raises(error):
        p.transmit(f.wire, TERMS)
    assert f.send.call_count == 2


@pytest.mark.parametrize("failure", [False, True])
def test_mac_frame_timer_is_one_shot_and_closed(monkeypatch, failure):
    from types import SimpleNamespace

    timer = Mock()
    timer.control.return_value = [SimpleNamespace(flags=4 if failure else 0)]
    apple = SimpleNamespace(
        kqueue=Mock(return_value=timer),
        kevent=Mock(return_value="tick"),
        KQ_EV_ADD=1,
        KQ_EV_ONESHOT=2,
        KQ_EV_ERROR=4,
        KQ_FILTER_TIMER=-7,
    )
    monkeypatch.setattr(p, "select", apple)
    guard = SimpleNamespace(mac_timer=True)
    with p.frame_timer(guard) as wait:
        if failure:
            with pytest.raises(TimeoutError):
                wait(0.005)
        else:
            wait(0.005)
    apple.kevent.assert_called_once_with(1, filter=-7, flags=3, fflags=0x24, data=5_000_000)
    timer.control.assert_called_once_with(["tick"], 1, p.POLL)
    timer.close.assert_called_once()


def test_speed_handshake_requires_matching_modes_and_adequate_lifetime():
    ack = b"Y" + p._TERMS.pack(*SPEED.fields())
    client = Frames(ack)
    p.request(client.wire, ENDPOINTS, SPEED, 5)
    request = hello(version=p.SPEED_MAGIC, duration=10, bps=0, budget=0)
    assert client.output == request + b"G"
    server = Frames(client.output)
    assert p.approve(server.wire, ENDPOINTS, 0, 10, 5) == SPEED
    assert server.output == ack
    for body, limit in (
        (request, 100_000_000),
        (hello(), 0),
        (hello(duration=10, bps=0, budget=0), 0),
        (hello(version=p.SPEED_MAGIC, duration=2, bps=0, budget=0), 0),
        (hello(version=p.SPEED_MAGIC, duration=10, bps=0, budget=1), 0),
    ):
        server = Frames(body)
        with pytest.raises(ValueError):
            p.approve(server.wire, ENDPOINTS, limit, 10, 5)
        assert not server.output
    server = Frames(request, lifetime=20)
    with pytest.raises(TimeoutError):
        p.approve(server.wire, ENDPOINTS, 0, 10, 5)
    assert not server.output


def test_speed_test_uses_elapsed_time_and_only_complete_receiver_frames():
    f = Frames(b"R")
    times = []
    frame = p._LENGTH.pack(p.SPEED_CHUNK) + bytes(p.SPEED_CHUNK)

    def write(data):
        if len(data) > 4:
            assert data == frame
            times.append(f.clock.now)
            # Deterministic TCP backpressure, without a real clock, queue or socket.
            f.clock.now += 0.125
        elif len(data) == 4:
            assert data == bytes(4)
            f.input += p._report_format(SPEED).pack(10_000_000, *([8 * p.SPEED_CHUNK] * 10))
        return len(data)

    f.send = write
    sent = p.transmit(f.wire, SPEED)
    assert len(times) == 80 and max(times) < 10 and f.clock.now == 10
    receiver = Frames()

    def parts():
        yield b"S"
        for when in times:
            receiver.clock.now = when
            yield frame[:4]
            yield frame[4:]
        receiver.clock.now = 10
        yield bytes(4)

    data = parts()
    receiver.recv = lambda size: next(data)
    received = p.receive(receiver.wire, SPEED)
    assert sent.counts == received.counts == (8 * p.SPEED_CHUNK,) * 10
    assert sent.micros == received.micros == 10_000_000


def test_speed_report_supports_large_counts_but_rejects_false_totals():
    counts = (300_000 * p.SPEED_CHUNK,) * 10
    assert counts[0] > 2**32
    report = p._report_format(SPEED)
    assert report.unpack(report.pack(10_000_000, *counts)) == (10_000_000, *counts)
    p._check_report(SPEED, 10_000_000, counts, sum(counts))
    with pytest.raises(ValueError):
        p._check_report(SPEED, 10_000_000, counts, sum(counts) + 1)
    with pytest.raises(ValueError):
        p._check_report(SPEED, 10_000_000, (1,) * 10, 10)
    with pytest.raises(ValueError):
        p._check_report(SPEED, 5_000_000, counts, sum(counts))


@pytest.mark.parametrize("size", [1, p.SPEED_CHUNK - 1, p.SPEED_CHUNK + 1, 2**32 - 1])
def test_speed_rejects_invalid_lengths_before_payload(size):
    f = Frames(b"S" + p._LENGTH.pack(size))
    with pytest.raises(ValueError, match="frame length"):
        p.receive(f.wire, SPEED)


def test_speed_cancellation_during_write_never_sends_another_frame():
    f = Frames(b"R")

    def stop(data):
        if len(data) > 4:
            f.clock.stopped = True
        return len(data)

    f.send = Mock(side_effect=stop)
    with pytest.raises(p.Cancelled):
        p.transmit(f.wire, SPEED)
    assert f.send.call_count == 2
