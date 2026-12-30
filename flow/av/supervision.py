"""Verify one single-stream UDP conversation from two independent NDJSON feeds."""

import json

from ..metrics import Stream
from ..process import StopError
from .evidence import LossGuard, assess, blank
from .plan import CRITERIA, SUPERVISION, TRANSPORT


class Halt(Exception):
    def __init__(self, status, reason):
        self.status = status
        super().__init__(reason)


class Evidence:
    """Each operator checks both starts and independently scores the receiver's stream."""

    def __init__(self, settings, client_link, phase, rate, duration):
        self.direction = settings.iperf_direction
        self.receiver_is_peer = self.direction == "upload"
        self.peer_sum = "sum_received" if self.receiver_is_peer else "sum_sent"
        self.link = client_link
        self.phase, self.rate, self.duration = phase, rate, duration
        self.feeds = {False: Stream(self.direction), True: Stream(self.direction)}
        self.guard = LossGuard()
        self.intervals = []

    def _start(self, data, peer):
        link = self.link.opposite() if peer else self.link
        (connected,) = data["connected"]
        if (
            connected["local_host"] != link.local_ip
            or connected["remote_host"] != link.peer_ip
            or connected["local_port" if peer else "remote_port"] != link.port
            or ("accepted_connection" in data) != peer
            or (peer and data["accepted_connection"]["host"] != link.peer_ip)
        ):
            raise ValueError("iPerf3 did not use the approved endpoints.")
        test = data["test_start"]
        expected = dict(
            protocol="UDP",
            num_streams=1,
            blksize=TRANSPORT["payload_bytes"],
            duration=self.duration,
            target_bitrate=self.rate * 1_000_000,
            omit=0,
            reverse=int(self.direction == "download"),
        )
        if (
            any(test.get(k) != v for k, v in expected.items())
            or any(test.get(k, 0) for k in ("bidir", "bytes", "blocks"))
            or test.get("interval", 1) != 1
        ):
            raise ValueError("iPerf3 started outside the approved AV plan.")
        cookie = data["cookie"]
        other = self.feeds[not peer].start
        port = connected["remote_port" if peer else "local_port"]
        if (
            type(port) is not int
            or not 1 <= port <= 65535
            or (
                other and other["connected"][0]["local_port" if peer else "remote_port"] != port
            )
        ):
            raise ValueError("The peer is supervising a different UDP connection.")
        if (
            not isinstance(cookie, str)
            or not 1 <= len(cookie) <= 128
            or (other and other["cookie"] != cookie)
        ):
            raise ValueError("The peer is supervising a different iPerf3 test.")
        # Never forward host descriptions, system information or arbitrary engine text.
        start = {
            "cookie": cookie,
            "test_start": expected,
            "connected": [
                {
                    k: connected[k]
                    for k in ("local_host", "remote_host", "local_port", "remote_port")
                }
            ],
        }
        if peer:
            start["accepted_connection"] = {"host": link.peer_ip}
        return start

    def feed(self, packet, peer):
        """Return only the evidence needed by the opposite supervisor."""
        name, data = packet["event"], packet["data"]
        stream = self.feeds[peer]
        if name == "start":
            data = self._start(data, peer)
        elif name == "interval":
            if data["sum"].get("sender") is not (peer != self.receiver_is_peer):
                raise ValueError("Unexpected iPerf3 interval role.")
            data = {"sum": data["sum"]}
        elif name == "end":
            if not isinstance(data, dict):
                raise ValueError("Invalid iPerf3 end event.")
            if peer == self.receiver_is_peer and (
                not self.guard.rows or self.guard.rows[-1]["end"] < self.duration - 0.05
            ):
                raise ValueError("Receiver ended without full interval coverage.")
            if peer != self.receiver_is_peer and (
                not stream.intervals or stream.intervals[-1]["end"] < self.duration - 0.05
            ):
                raise ValueError("Sender ended without full pacing evidence.")
            # The server knows only its own side. Compare that local counter
            # with the one transferred to the client during result exchange.
            fields = (self.peer_sum,) if peer else ("sum_sent", "sum_received")
            data = {key: data[key] for key in fields if key in data}
        else:
            raise ValueError("iPerf3 reported an error or an unexpected event.")
        event = {"event": name, "data": data}
        rows = stream.feed(json.dumps(event, allow_nan=False))
        if name == "interval":
            if not rows:
                return None
            if len(stream.intervals) > self.duration + 2:
                raise ValueError("Too many iPerf3 intervals.")
            if peer != self.receiver_is_peer:
                row = rows[0]
                previous = stream.intervals[-2]["end"] if len(stream.intervals) > 1 else 0
                if (
                    row["omitted"]
                    or abs(previous - row["start"]) > 0.001
                    or row["seconds"] > 1.05
                    or (row["seconds"] < 0.95 and row["start"] < self.duration - 0.05)
                ):
                    raise ValueError("Missing or inconsistent sender pacing evidence.")
                # One datagram of rounding plus a small pacing tolerance. The
                # requested and negotiated rate always stays at the exact cap.
                budget = self.rate * 1_000_000 * row["seconds"] / 8
                allowance = budget * SUPERVISION["sender_tolerance_percent"] / 100
                if row["seconds"] >= 0.95 and row["bytes"] > (
                    budget + allowance + TRANSPORT["payload_bytes"]
                ):
                    raise Halt("stopped", "Sender exceeded the approved pacing allowance.")
                return event
            self.intervals.append(data)
            if self.guard.observe(rows[0]):
                raise Halt("stopped", "Sustained receiver loss or no delivery.")
        return event

    def complete(self, peer):
        feed = self.feeds[peer]
        if not feed.start or feed.end is None:
            raise ValueError("iPerf3 exited without a complete report.")

    def result(self):
        self.complete(False)
        self.complete(True)
        client = self.feeds[False]
        raw = dict(start=client.start, end=client.end, intervals=[])
        if self.receiver_is_peer:
            raw["server_output_json"] = dict(
                start=self.feeds[True].start, intervals=self.intervals
            )
        else:
            raw["intervals"] = self.intervals
        trial = assess(raw, self.direction, self.phase, self.rate, self.duration)
        if trial["sender_mbps"] is None or trial["status"] == "inconclusive":
            return trial
        local = self.feeds[True].end.get(self.peer_sum)
        exchanged = client.end[self.peer_sum]
        if not isinstance(local, dict) or any(
            local.get(key) != exchanged[key] for key in ("bytes", "packets", "sender")
        ):
            return trial | dict(
                status="inconclusive", reason="The peer's final counters disagree."
            )

        # In iPerf3 3.22.2 the stats callback reads and then resets interval
        # bytes while the UDP thread can still finish a write. The cumulative
        # byte count is never reset. Keep the receiver coverage checks exact.
        sender = self.feeds[not self.receiver_is_peer]
        sampled = sum(row["bytes"] for row in sender.intervals)
        sent = client.end["sum_sent"]["bytes"]
        if sampled == sent:
            return trial
        size = TRANSPORT["payload_bytes"]
        gap = sent - sampled
        minimum = self.rate * 1_000_000 * self.duration * CRITERIA["min_sender_percent"] / 800
        if (
            sampled < minimum
            or gap < 0
            or gap % size
            or gap > size * len(sender.intervals)
            or any(r["bytes"] % size for r in sender.intervals)
        ):
            return trial | dict(
                status="inconclusive",
                reason=f"Sender totals disagree. Intervals {sampled} B, final {sent} B.",
            )
        trial["reason"] += (
            f" Sender interval samples total {gap} B less than the verified final counter."
        )
        return trial


class Supervisor:
    """One side of a single authenticated run. No remote settings or commands."""

    def __init__(self, channel, owner, settings, link, peer, cancel, progress, clock):
        self.channel, self.owner, self.settings = channel, owner, settings
        self.link = link.opposite() if peer else link
        self.peer, self.cancel, self.progress, self.clock = peer, cancel, progress, clock
        self.step = 0

    def _check(self, deadline):
        if self.cancel.is_set():
            raise Halt("cancelled", "Stopped by operator.")
        if self.clock() >= deadline:
            raise Halt("stopped", "AV safety deadline reached.")

    def _send(self, name, data=None):
        self.channel.send({"step": self.step, "type": name, "data": data}, timeout=0.25)

    def _receive(self):
        try:
            frame = self.channel.receive(0.025, limit=16384)
        except TimeoutError:
            return None
        if type(frame.get("step")) is not int or frame["step"] != self.step:
            raise ValueError("Stale AV control message.")
        if frame["type"] == "halt":
            status = frame["data"]
            if status not in ("cancelled", "inconclusive", "stopped"):
                raise ValueError("Invalid AV stop message.")
            raise Halt(status, "The other operator or supervisor stopped this test.")
        return frame["type"], frame["data"]

    def expect(self, name, data, deadline):
        while True:
            self._check(deadline)
            packet = self._receive()
            if packet is None:
                continue
            if packet[0] != name or json.dumps(
                packet[1], sort_keys=True, allow_nan=False
            ) != json.dumps(data, sort_keys=True, allow_nan=False):
                raise ValueError(
                    "AV plans differ. Check both addresses, ports, locations and settings."
                )
            return

    def _arm(self, phase, rate, duration, deadline):
        self._check(deadline)
        step = [phase, rate, duration]
        self.owner.check()
        if self.peer:
            self.expect("arm", step, min(deadline, self.clock() + 5))
            self._check(deadline)
            self.owner.start(rate, duration)
            ready_by = min(deadline, self.clock() + 3)
            while not self.owner.ready():
                self._check(ready_by)
                if self._receive() is not None:
                    raise ValueError("Unexpected message before the listener was ready.")
            self._check(ready_by)
            self._send("ready", step)
        else:
            self._send("arm", step)
            self.expect("ready", step, min(deadline, self.clock() + 5))
            self._check(deadline)
            self.owner.start(rate, duration)

    def _watch(self, evidence, deadline):
        # No blocking reads from iPerf3 here. Neither the peer heartbeat nor
        # sender activity can reset the independent receiver feedback watchdog.
        now = self.clock()
        start_by = now + 3
        finish_by = start_by + evidence.duration + 2
        heartbeat = check_path = now
        peer_seen = now
        last_count = sender_count = 0
        sender = evidence.feeds[not evidence.receiver_is_peer]
        last_receiver = last_sender = None
        local_done = remote_done = False
        while not (local_done and remote_done):
            self._check(deadline)
            now = self.clock()
            if now >= finish_by:
                raise Halt("stopped", "iPerf3 exceeded its deadline.")
            if not remote_done and now - peer_seen >= SUPERVISION["heartbeat_timeout_s"]:
                raise Halt("inconclusive", "The supervision channel stopped responding.")
            if now >= check_path:
                self.owner.check()
                check_path = now + 0.5

            if not local_done:
                events, ended = self.owner.poll()
                for packet in events:
                    self._check(deadline)
                    try:
                        event = evidence.feed(packet, self.peer)
                    except Halt:
                        # Only relay a triggering observation for a receiver stop.
                        if self.peer == evidence.receiver_is_peer:
                            self._send(
                                "event", {"event": "interval", "data": evidence.intervals[-1]}
                            )
                        raise
                    if event is not None:
                        self._send("event", event)
                if ended:
                    evidence.complete(self.peer)
                    self._send("done")
                    local_done = True
                elif now >= heartbeat:
                    self._send("pulse")
                    heartbeat = now + SUPERVISION["heartbeat_s"]

            if not remote_done:
                # Drain the small ordered batches before considering the next step.
                frame = self._receive()
                if frame:
                    peer_seen = self.clock()
                    name, data = frame
                    if name == "event":
                        evidence.feed(data, not self.peer)
                    elif name == "done":
                        evidence.complete(not self.peer)
                        remote_done = True
                    elif name != "pulse":
                        raise ValueError("Unexpected AV control message.")
            elif not local_done:
                self.cancel.wait(0.025)

            if last_receiver is None and any(s.start for s in evidence.feeds.values()):
                last_receiver = last_sender = now
                finish_by = min(finish_by, now + evidence.duration + 2)
            if now >= start_by and not all(s.start for s in evidence.feeds.values()):
                raise Halt("inconclusive", "Both iPerf3 starts were not confirmed.")
            if len(sender.intervals) > sender_count:
                sender_count, last_sender = len(sender.intervals), now
            if (
                last_sender is not None
                and now - last_sender >= CRITERIA["feedback_timeout_s"]
                and sender.end is None
            ):
                raise Halt("inconclusive", "Sender pacing feedback missing for two seconds.")
            if len(evidence.intervals) > last_count:
                last_count = len(evidence.intervals)
                last_receiver = now
                self.progress(
                    f"{evidence.phase.title()} · {evidence.rate} Mbps · "
                    f"{evidence.guard.rows[-1]['end']:.1f}/{evidence.duration} s received"
                )
            if (
                last_receiver is not None
                and now - last_receiver >= CRITERIA["feedback_timeout_s"]
                and evidence.feeds[evidence.receiver_is_peer].end is None
            ):
                raise Halt("inconclusive", "Receiver feedback missing for two seconds.")
        self._check(deadline)
        self.owner.check()
        trial = evidence.result()
        # Both operators must finish checking the evidence before either side
        # can arm another listener or report a confirmed working budget.
        self._send("verdict", trial["status"])
        self.expect("verdict", trial["status"], min(deadline, self.clock() + 2))
        self._check(deadline)
        return trial

    def measure(self, phase, rate, duration, deadline):
        self.step += 1
        evidence = Evidence(self.settings, self.link, phase, rate, duration)
        self.progress(f"{phase.title()} · preparing {rate} Mbps for {duration} s")
        unstopped = ""
        try:
            try:
                self._arm(phase, rate, duration, deadline)
                trial = self._watch(evidence, deadline)
            finally:
                try:
                    self.owner.stop()
                except StopError as exc:
                    # Keep the reason that ended this step, and still tell the peer.
                    unstopped = str(exc)
            if not unstopped:
                return trial
            status, reason = "inconclusive", ""
        except Halt as exc:
            status, reason = exc.status, str(exc)
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
        ) as exc:
            # Keep external process, channel and peer text out of portable reports.
            status = "inconclusive"
            reason = str(exc) if type(exc) is ValueError else "AV supervision or iPerf3 failed."
        if self.cancel.is_set():
            status, reason = "cancelled", "Stopped by operator."
        try:
            self._send("halt", status)
        except (OSError, ValueError):
            pass
        rows = evidence.guard.rows
        return blank(phase, rate, duration) | dict(
            status=status,
            reason=" ".join(filter(None, (reason, unstopped))),
            worst_interval=evidence.guard.worst,
            observed_s=min(duration, rows[-1]["end"]) if rows else 0,
        )
