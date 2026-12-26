"""Normalise iPerf3 JSON without adding endpoints, streams or directions together."""

from __future__ import annotations

import json

_MAX_INTERVALS = 50_000


def _object(value, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"Expected an iPerf3 {name} object.")
    return value


def _number(value, field: str, *, integer: bool = False) -> int | float:
    if (
        type(value) not in (float, int)
        or not 0 <= value <= 2**63 - 1
        or (integer and int(value) != value)
    ):
        raise ValueError(f"Invalid iPerf3 {field}.")
    return int(value) if integer else value


def _below_zero(value) -> bool:
    return type(value) in (float, int) and -(2**63) <= value < 0


def _flag(data: dict, name: str, default: bool = False) -> bool:
    value = data.get(name, default)
    if type(value) not in (bool, int) or value not in (0, 1):
        raise ValueError(f"Invalid iPerf3 {name} flag.")
    return bool(value)


def _sides(direction: str):
    if direction == "bidir":
        return (("upload", ""), ("download", "_bidir_reverse"))
    return ((direction, ""),)


def _metric(raw: dict, direction: str, role: str, protocol: str) -> dict:
    count = _number(raw.get("bytes"), "bytes", integer=True)
    seconds = _number(raw.get("seconds"), "seconds")
    if seconds < 1e-9 or seconds > 31_536_000:
        raise ValueError("Invalid iPerf3 measurement duration.")
    if "bits_per_second" in raw:
        _number(raw["bits_per_second"], "bits per second")
    result = {
        "direction": direction,
        "role": role,
        "seconds": seconds,
        "bytes": count,
        "mbps": count * 8 / seconds / 1_000_000,
    }
    if protocol == "UDP":
        if "packets" in raw:
            result["packets"] = _number(raw["packets"], "packets", integer=True)
        if role == "receiver":
            if "jitter_ms" in raw:
                result["jitter_ms"] = _number(raw["jitter_ms"], "jitter")
            if any(_below_zero(raw.get(k)) for k in ("lost_packets", "lost_percent")):
                # A late or duplicate packet takes back a loss counted earlier. That leaves
                # no loss figure for this window, and never a zero.
                return result
            if "lost_packets" in raw:
                lost = _number(raw["lost_packets"], "lost packets", integer=True)
                result["lost_packets"] = lost
                if "packets" in result and lost > result["packets"]:
                    raise ValueError("Lost packets exceed reported UDP packet count.")
            if "lost_percent" in raw:
                percent = _number(raw["lost_percent"], "loss percentage")
                if percent > 100:
                    raise ValueError("Reported UDP loss exceeds 100%.")
                if result.get("packets") != 0:
                    result["loss_percent"] = percent
            elif result.get("packets") and "lost_packets" in result:
                result["loss_percent"] = 100 * result["lost_packets"] / result["packets"]
    return result


def _retransmits(result: dict, sender: dict) -> None:
    if "retransmits" in sender and sender["retransmits"] != -1:
        result["retransmits"] = _number(sender["retransmits"], "retransmissions", integer=True)


class Stream:
    """The owning process adapter frames fragmented bytes into UTF-8 lines."""

    def __init__(self, direction: str = ""):
        if direction not in ("", "upload", "download", "bidir"):
            raise ValueError("Unknown iPerf3 direction.")
        self.direction = direction
        self.protocol = ""
        self.intervals: list[dict] = []
        self.warnings: list[str] = []
        self.start: dict = {}
        self.end: dict | None = None
        self._server = False
        self._omit = 0
        self._last: dict[tuple[str, bool], dict] = {}
        self._peer: dict | None = None
        self._error = ""

    def _begin(self, start: dict) -> None:
        test = _object(start.get("test_start"), "test_start")
        protocol = test.get("protocol")
        if protocol not in ("TCP", "UDP"):
            raise ValueError("Expected TCP or UDP in iPerf3 test metadata.")
        self.protocol = protocol
        self._omit = _number(test.get("omit", 0), "warm-up")
        self._server = "accepted_connection" in start
        if _flag(test, "bidir") or self.direction == "bidir" and "bidir" not in test:
            inferred = "bidir"
        elif _flag(test, "reverse") or self.direction == "download" and "reverse" not in test:
            inferred = "download"
        else:
            inferred = "upload"
        if self.direction and inferred != self.direction:
            raise ValueError(
                "The reported test direction differs from the requested direction."
            )
        self.direction = inferred
        self.start = start

    def _interval(self, event: dict) -> list[dict]:
        rows = []
        for side, suffix in _sides(self.direction):
            field = "sum" + suffix
            raw = _object(event.get(field), "interval SUM")
            omitted = _flag(raw, "omitted")
            start = _number(raw.get("start"), "interval start")
            end = _number(raw.get("end"), "interval end")
            seconds = _number(raw.get("seconds"), "interval duration")
            # iPerf3 can reset its elapsed clock part-way through a reporting
            # window after -O. Never attribute that mixed bucket to load.
            if end <= start or abs(end - start - seconds) > 0.001:
                if self._omit and not omitted and (side, False) not in self._last:
                    warning = "Excluded a mixed interval at the end of warm-up."
                    if warning not in self.warnings:
                        self.warnings.append(warning)
                    continue
                raise ValueError("Inconsistent iPerf3 interval boundaries.")
            sender = _flag(raw, "sender", (side == "upload") != self._server)
            row = _metric(raw, side, "sender" if sender else "receiver", self.protocol)
            if sender and self.protocol == "TCP":
                _retransmits(row, raw)
            key = (side, omitted)
            last = self._last.get(key)
            if last:
                previous = last[field]
                if start == previous["start"] and end == previous["end"]:
                    # A stopped iPerf3 server can repeat the entire last interval.
                    if event != last:
                        raise ValueError("Conflicting iPerf3 intervals with the same times.")
                    continue
                if previous["end"] - start > 0.00001:
                    raise ValueError("Overlapping iPerf3 intervals.")
            self._last[key] = event
            offset = self._omit if omitted else 0
            row.update(start=start - offset, end=end - offset, omitted=omitted)
            rows.append(row)
        if len(self.intervals) + len(rows) > _MAX_INTERVALS:
            raise ValueError("Too many iPerf3 intervals.")
        self.intervals.extend(rows)
        return rows

    def feed(self, line: str) -> list[dict]:
        """Consume one complete stock event. Incomplete runs retain measured intervals."""
        if not line.strip():
            return []
        try:
            packet = _object(json.loads(line), "event")
            event, data = packet.get("event"), packet.get("data")
            if event == "error":
                raise ValueError(str(data or "iPerf3 error")[:500])
            if self.end is not None or self._error:
                raise ValueError(self._error or "Unexpected output after final iPerf3 event.")
            if event == "start" and not self.start:
                self._begin(_object(data, "start"))
            elif not self.start:
                raise ValueError("Missing iPerf3 start event.")
            elif event == "interval":
                return self._interval(_object(data, "interval"))
            elif event == "server_output_json":
                self._peer = _object(data, "server output")
            elif event == "end":
                self.end = _object(data, "end")
            elif event != "server_output_text":
                raise ValueError("Unexpected iPerf3 stream event.")
        except (RecursionError, ValueError) as exc:
            self._error = str(exc)[:500]
            raise ValueError(self._error) from exc
        return []

    def _summary(self, side: str, suffix: str) -> dict:
        assert self.end is not None
        received = self.end.get("sum_received" + suffix)
        sent = self.end.get("sum_sent" + suffix)
        if sent is not None:
            sent = _object(sent, "sender SUM")
        # In server JSON a missing remote counter can appear as zero. The
        # server's download direction has local sender data only.
        if self._server and side == "download":
            received = None
        if received is not None:
            row = _metric(_object(received, "receiver SUM"), side, "receiver", self.protocol)
            if (
                self.protocol == "UDP"
                and "lost_packets" in received
                and "lost_packets" not in row
            ):
                self.warnings.append(
                    f"{side.capitalize()} packet loss is unavailable. iPerf3 reported a negative total."
                )
        else:
            # Older UDP 'sum' mixes sent bytes and receiver diagnostics.
            # It is never evidence of receiver goodput.
            fallback = sent if sent is not None else self.end.get("sum" + suffix)
            row = _metric(_object(fallback, "sender SUM"), side, "sender", self.protocol)
            warning = (
                f"{side.capitalize()} has sender data only. Receiver goodput is unavailable."
            )
            if warning not in self.warnings:
                self.warnings.append(warning)
        if self.protocol == "TCP" and sent is not None:
            _retransmits(row, sent)
        return row

    def _with_receiver_intervals(self) -> list[dict]:
        if not self._peer or self.direction == "download":
            return self.intervals
        peer = Stream(self.direction)
        peer._begin(_object(self._peer.get("start"), "server start"))
        if not peer._server or peer.protocol != self.protocol or peer._omit != self._omit:
            raise ValueError("Incompatible server interval metadata.")
        if self.start.get("cookie") != peer.start.get("cookie"):
            raise ValueError("Server output belongs to a different test.")
        peer._read_intervals(self._peer.get("intervals", []))
        receiver = [
            r for r in peer.intervals if r["direction"] == "upload" and r["role"] == "receiver"
        ]
        if not receiver:
            return self.intervals
        self.warnings.extend(w for w in peer.warnings if w not in self.warnings)
        result = [r for r in self.intervals if r["direction"] != "upload"] + receiver
        return sorted(result, key=lambda r: r["start"])

    def _read_intervals(self, raw) -> None:
        if not isinstance(raw, list) or len(raw) > _MAX_INTERVALS:
            raise ValueError("Invalid iPerf3 intervals.")
        for item in raw:
            self._interval(_object(item, "interval"))

    def finish(self) -> dict:
        if self._error:
            raise ValueError(self._error)
        if not self.start or self.end is None:
            raise ValueError("Incomplete iPerf3 output. Missing start or end.")
        connections = self.start.get("connected", [])
        if not isinstance(connections, list):
            raise ValueError("Invalid iPerf3 connection details.")
        first = _object(connections[0], "socket") if connections else {}
        source = first.get("local_host", "")
        destination = first.get("remote_host", "")
        if not all(isinstance(v, str) and len(v) <= 255 for v in (source, destination)):
            raise ValueError("Invalid iPerf3 socket addresses.")
        return {
            "summaries": [self._summary(*pair) for pair in _sides(self.direction)],
            "intervals": self._with_receiver_intervals(),
            "observed": {"source": source, "destination": destination},
            "warnings": list(self.warnings),
            "protocol": self.protocol,
            "direction": self.direction,
        }


def parse(data: dict, direction: str = "") -> dict:
    """Read one final JSON object. No intervals are inferred from summary rates."""
    _object(data, "report")
    if data.get("error"):
        raise ValueError(str(data["error"])[:500])
    end = data.get("end")
    if (
        not direction
        and isinstance(end, dict)
        and any(name.endswith("_bidir_reverse") for name in end)
    ):
        # iPerf3 3.11 and 3.12 name the second direction but don't set the flag.
        direction = "bidir"
    stream = Stream(direction)
    stream._begin(_object(data.get("start"), "start"))
    stream._read_intervals(data.get("intervals", []))
    stream.end = _object(data.get("end"), "end")
    if "server_output_json" in data:
        stream._peer = _object(data["server_output_json"], "server output")
    return stream.finish()
