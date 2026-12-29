"""Local iPerf3 owner for a single approved AV step. No peer-supplied argv."""

import json
import queue
import sys

import psutil

from ..network import native_path, verify_device
from ..process import Managed
from ..safety import require_live
from .plan import SEQUENCE, trial_arguments


def command(engine, settings, link, peer, device, rate, duration):
    link.validate()
    engine.require("-B", "--version4", "--json-stream", "--forceflush", "-i", "-p")
    if peer:
        if type(rate) is not int or rate not in settings.rates():
            raise ValueError("Rate outside the approved AV plan.")
        if type(duration) is not int or duration not in (
            SEQUENCE["probe_s"],
            SEQUENCE["confirm_s"],
        ):
            raise ValueError("Duration outside the approved AV plan.")
        engine.require("-s", "--one-off", "--server-max-duration", "--server-bitrate-limit")
        # One owned listener per step. The requested cap is enforced during
        # negotiation. Use a longer rolling window because iPerf3 divides by
        # nominal seconds and trips on whole-packet rounding at exactly -b.
        # Supervision checks actual elapsed time on every sender interval.
        args = [
            engine.path,
            "-s",
            "-4",
            "-1",
            "-p",
            str(link.port),
            "-i",
            "1",
            "--json-stream",
            "--forceflush",
            "--server-max-duration",
            str(duration),
            "--server-bitrate-limit",
            f"{rate * 1_000_000}/{duration + 1}",
        ]
    else:
        engine.require("--connect-timeout")
        args = trial_arguments(
            settings, rate, duration, engine, link.peer_ip, link.port, supervised=True
        )
    args.extend(["-B", link.local_ip])
    # Cygwin lacks pinning and iPerf3 3.22.2 cannot reliably bind an IPv4
    # device on Darwin. Always bind the address and monitor its ownership.
    if sys.platform.startswith("linux"):
        engine.require("--bind-dev")
        args.extend(["--bind-dev", device])
    return args


class Iperf:
    def __init__(self, settings, link, engine, peer, *, expected_device=None):
        require_live()
        path = native_path(
            link.peer_ip, link.port, link.local_ip, expected_device=expected_device
        )
        if path["mtu"] and path["mtu"] < 1228:
            raise ValueError(
                "The selected interface cannot carry the AV payload without fragmentation."
            )
        self.settings, self.link = settings, link
        self.engine, self.peer = engine, peer
        self.device = path["interface"]
        self.process = None
        self.events = queue.Queue(maxsize=96)
        # Refuse an incompatible helper before inviting anyone.
        self._command(settings.rates()[0], SEQUENCE["probe_s"])

    def _command(self, rate, duration):
        return command(
            self.engine, self.settings, self.link, self.peer, self.device, rate, duration
        )

    def check(self):
        verify_device(self.link.local_ip, self.device)

    def _line(self, line):
        # Keep the child reader free of blocking control writes and process teardown.
        if len(line) > 65536:
            raise ValueError("Oversized iPerf3 event.")
        if line.strip():
            try:
                self.events.put_nowait(line)
            except queue.Full:
                raise ValueError("Overflow in the iPerf3 event queue.") from None

    def start(self, rate, duration):
        require_live()
        self.check()
        if self.process is not None or not self.events.empty():
            raise ValueError("The previous iPerf3 step is still active.")
        self.process = Managed(self._command(rate, duration), self._line, limit=1 << 20)
        self.process.start()

    def ready(self):
        # Connecting to check readiness would consume the one-off listener.
        if self.process.poll() is not None:
            raise ValueError("The AV listener exited before it was ready.")
        try:
            sockets = psutil.Process(self.process.pid).net_connections(kind="tcp")
        except (psutil.Error, OSError):
            return False
        return any(
            s.status == psutil.CONN_LISTEN
            and s.laddr.ip == self.link.local_ip
            and s.laddr.port == self.link.port
            for s in sockets
        )

    def poll(self):
        """Return new messages and whether the process finished and both pipes drained."""
        process = self.process
        ended = process.poll() is not None
        if ended:
            if process.wait() != 0:
                raise ValueError(
                    "iPerf3 failed. Check both endpoints, port access and server limits."
                )
        if process.error or process.truncated:
            raise ValueError("Invalid or truncated iPerf3 output.")
        events = []
        while not self.events.empty():
            try:
                events.append(json.loads(self.events.get_nowait()))
            except (ValueError, RecursionError):
                raise ValueError("Invalid iPerf3 stream output.") from None
            if len(events) > 96:
                raise ValueError("Too many iPerf3 events.")
        return events, ended

    def stop(self):
        process, self.process = self.process, None
        if process and process.child is not None and process.poll() is None:
            process.stop()
