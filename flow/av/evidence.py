"""AV-specific checks over Flow's iPerf3 parser. Never substitute sender for receiver."""

import math

from ..metrics import _metric, parse
from .plan import CRITERIA, SUPERVISION, TRANSPORT


def blank(phase, rate, duration):
    return dict(
        phase=phase,
        requested_mbps=rate,
        duration_s=duration,
        observed_s=0,
        sender_mbps=None,
        receiver_mbps=None,
        loss_percent=None,
        lost_packets=None,
        jitter_ms=None,
        worst_interval=None,
        status="inconclusive",
        reason="",
    )


def _worst(rows):
    if not rows:
        return None
    # An empty receiver interval has no denominator for percentage loss.
    # It must still outrank a delivered interval in a stopped test.
    row = max(
        rows,
        key=lambda r: (
            not r["bytes"],
            r.get("loss_percent", -1),
            r.get("jitter_ms", -1),
            -r["mbps"],
        ),
    )
    return dict(
        start_s=row["start"],
        end_s=row["end"],
        receiver_mbps=row["mbps"],
        lost_packets=row.get("lost_packets"),
        loss_percent=row.get("loss_percent"),
        jitter_ms=row.get("jitter_ms"),
    )


class LossGuard:
    """Feed each receiver interval at the receiver, without waiting for final JSON."""

    def __init__(self):
        self.streak = 0
        self.rows = []

    def observe(self, row):
        if row["role"] != "receiver" or row["omitted"]:
            raise ValueError("Expected an active receiver interval.")
        previous = self.rows[-1]["end"] if self.rows else 0
        if abs(row["start"] - previous) > 0.001 or row["seconds"] > 1.05:
            raise ValueError("A receiver observation arrived out of sequence.")
        if row["bytes"] and not _complete(row):
            raise ValueError("Receiver feedback is missing loss or jitter evidence.")
        self.rows.append(row)
        bad = not row["bytes"] or row["loss_percent"] >= CRITERIA["stop_loss_percent"]
        self.streak = self.streak + 1 if bad else 0
        return self.streak >= CRITERIA["stop_consecutive_intervals"]

    @property
    def worst(self):
        return _worst(self.rows)


def _complete(row, sent=None):
    # iPerf3 3.22.2 uses sender packets as the denominator of the end
    # summary, and the receiver's own count for each receiver interval.
    return (
        row.get("packets", 0) > 0
        and "jitter_ms" in row
        and "lost_packets" in row
        and "loss_percent" in row
        and math.isclose(
            row["loss_percent"],
            100 * row["lost_packets"] / (sent or row["packets"]),
            abs_tol=0.00001,
        )
    )


def _verdict(rate, duration, sender, receiver, rows):
    if sender["mbps"] < rate * CRITERIA["min_sender_percent"] / 100:
        return "inconclusive", "Sender did not achieve 99% of the requested rate."
    if any(abs(r["seconds"] - duration) > 0.05 for r in (sender, receiver)):
        return "inconclusive", "Incomplete or mistimed measurement."
    if not rows or not _complete(receiver, sender.get("packets")):
        return "inconclusive", "Missing receiver intervals or diagnostics."
    cursor = 0
    for row in rows:
        if (
            not _complete(row)
            or abs(row["start"] - cursor) > 0.001
            or row["seconds"] > 1.05
            or (row is not rows[-1] and row["seconds"] < 0.95)
        ):
            return "inconclusive", "Missing or inconsistent one-second receiver data."
        cursor = row["end"]
    if abs(cursor - duration) > 0.05:
        return "inconclusive", "Receiver intervals do not cover the test."
    sampled = sum(row["bytes"] for row in rows)
    packets = sum(row["packets"] for row in rows)
    if sampled != receiver["bytes"]:
        return "inconclusive", (
            f"Receiver byte totals disagree. Intervals {sampled} B, final {receiver['bytes']} B. "
            f"Receiver packets {packets} in intervals, {receiver['packets']} final."
        )
    if (
        not sender.get("packets")
        or sender["bytes"] != sender["packets"] * TRANSPORT["payload_bytes"]
        or receiver["packets"] > sender["packets"]
        or receiver["bytes"] > sender["bytes"]
    ):
        return "inconclusive", "Inconsistent sender and receiver totals."
    points = [receiver, *rows]
    loss = max(r["loss_percent"] for r in points)
    jitter = max(r["jitter_ms"] for r in points)
    if receiver["mbps"] < rate * CRITERIA["min_receiver_percent"] / 100:
        return "failed", "Receiver below 99% of the requested rate."
    # A server can emit one last sub-50 ms fragment while TEST_END is in
    # flight. Check the full second both with and without the fragment. Its
    # loss and jitter remain independent observations, even for one packet.
    minimum = rate * CRITERIA["min_interval_percent"] / 100
    tail = (
        rows[-1]
        if rows[-1]["start"] >= duration - 0.05 and rows[-1]["seconds"] < 0.05
        else None
    )
    if any(r["mbps"] < minimum for r in rows if r is not tail):
        return "failed", "A receiver interval fell below 95% of the requested rate."
    if tail:
        last = rows[-2]
        combined = (
            (last["bytes"] + tail["bytes"])
            * 8
            / (last["seconds"] + tail["seconds"])
            / 1_000_000
        )
        if combined < minimum:
            return "failed", "Final receiver interval including its tail fell below 95%."
    if loss > CRITERIA["repeat_below_or_equal_loss_percent"]:
        return "failed", "Receiver loss exceeded 0.1%."
    if jitter > CRITERIA["repeat_up_to_jitter_ms"]:
        return "failed", "Receiver jitter exceeded 2 ms."
    if any(r["lost_packets"] > CRITERIA["max_lost_packets"] for r in points):
        return "borderline", "Packet loss in the receiver evidence."
    if jitter > CRITERIA["max_jitter_ms"]:
        return "borderline", "Receiver jitter exceeded 1 ms."
    size = TRANSPORT["payload_bytes"]
    if receiver["bytes"] != receiver["packets"] * size or packets != receiver["packets"]:
        return "inconclusive", "Inconsistent receiver counters despite zero reported loss."
    extra = sender["packets"] - receiver["packets"]
    if extra:
        # With -R the remote sender can run until it receives TEST_END.
        # Score only a full receiver window. Never credit unobserved packets.
        delta = sender["seconds"] - receiver["seconds"]
        if (
            sender["direction"] == "download"
            and min(cursor, receiver["seconds"]) >= duration
            and 0 < delta * 1000 <= SUPERVISION["max_download_tail_ms"]
            and extra <= math.ceil(delta * rate * 1_000_000 / (8 * size))
        ):
            return "clean", (
                f"Zero loss in the full receiver window. Sender ran {delta * 1000:.3f} ms longer. "
                f"{extra} extra sender packets have no receiver evidence."
            )
        return "inconclusive", "Unexplained delivery discrepancy despite zero reported loss."
    return "clean", "All receiver checks passed."


def assess(data, direction, phase, rate, duration):
    """Score a client report only. A mixed legacy UDP sum cannot establish goodput."""
    result = blank(phase, rate, duration)
    result["observed_s"] = duration
    try:
        start, end = data["start"], data["end"]
        test = start["test_start"]
        expected = dict(
            protocol="UDP",
            num_streams=1,
            blksize=TRANSPORT["payload_bytes"],
            duration=duration,
            target_bitrate=rate * 1_000_000,
            omit=0,
            reverse=int(direction == "download"),
        )
        if (
            "accepted_connection" in start
            or test.get("bidir")
            or any(test.get(k) != v for k, v in expected.items())
        ):
            raise ValueError("Client metadata differs from the approved UDP plan.")
        if end["sum_sent"].get("sender") is not True:
            raise ValueError("Expected an explicit sender summary.")
        sender = _metric(end["sum_sent"], direction, "sender", "UDP")
        result["sender_mbps"] = sender["mbps"]
        if direction == "upload":
            peer = data.get("server_output_json")
            if not start.get("cookie") or not peer or not peer.get("intervals"):
                raise ValueError("Missing matched remote receiver data.")
            peer_test = peer["start"]["test_start"]
            if peer.get("error") or any(peer_test.get(k) != v for k, v in expected.items()):
                raise ValueError("Remote receiver metadata differs from the approved UDP plan.")
            if any(r["sum"].get("sender") is not False for r in peer["intervals"]):
                raise ValueError("Expected remote receiver intervals.")
        elif any(r["sum"].get("sender") is not False for r in data["intervals"]):
            raise ValueError("Expected local receiver intervals.")
        parsed = parse(data, direction)
        rows = [r for r in parsed["intervals"] if r["role"] == "receiver" and not r["omitted"]]
        result["worst_interval"] = _worst(rows)
        (receiver,) = parsed["summaries"]
        if receiver["role"] != "receiver" or end["sum_received"].get("sender") is not False:
            raise ValueError("Receiver summary unavailable.")
        result["receiver_mbps"] = receiver["mbps"]
        for field in ("loss_percent", "lost_packets", "jitter_ms"):
            result[field] = receiver.get(field)
        result["status"], result["reason"] = _verdict(rate, duration, sender, receiver, rows)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        result["reason"] = f"Unusable UDP evidence. {exc}"
    return result
