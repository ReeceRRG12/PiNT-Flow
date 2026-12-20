"""Run the installed native engine on a GitHub-hosted runner's IPv4 loopback only."""

import math
import os
import platform
import socket
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

LOOP = "127.0.0.1"


class CheckFailed(Exception):
    pass


def check(condition, message):
    if not condition:
        raise CheckFailed(message)


class Guard:
    """Restrict Python sockets to one local TCP session and retain handles until checked."""

    def __init__(self):
        self.port = None
        self.handles = []
        self.connected = False
        self.blocked = False

    def audit(self, event, args):
        if event == "socket.__new__":
            sock, family, kind, proto = args
            if (
                family == socket.AF_INET
                and kind == socket.SOCK_STREAM
                and proto in (0, socket.IPPROTO_TCP)
            ):
                self.handles.append(sock)
                return
        elif event == "socket.bind":
            if args[1] in ((LOOP, 0), (LOOP, self.port)):
                return
        elif event == "socket.connect":
            if self.port and not self.connected and args[1] == (LOOP, self.port):
                self.connected = True
                return
        elif event == "socket.gethostname":
            return
        elif not event.startswith("socket.") and event not in {
            "subprocess.Popen",
            "os.system",
            "os.posix_spawn",
            "os.spawn",
            "os.exec",
            "os.fork",
            "os.forkpty",
            "os.startfile",
        }:
            return
        self.blocked = True
        raise CheckFailed("Blocked an unexpected socket, resolver or child process.")

    def clean(self):
        check(not self.blocked, "An operation breached the runner restrictions.")
        check(threading.active_count() == 1, "A worker thread survived shutdown.")
        check(all(sock.fileno() == -1 for sock in self.handles), "A socket remained open.")
        self.handles.clear()
        self.port = None
        self.connected = False


@contextmanager
def session(guard, expected, *, speed=False):
    from flow.model import Plan
    from flow.native import NativeServer, speed_plan

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOP, 0))
        port = sock.getsockname()[1]
    expired = expected == "Expired"
    if speed:
        plan = speed_plan(host=LOOP, bind=LOOP, port=port)
        server = NativeServer(LOOP, port, seconds=35, speed_test=True)
    else:
        plan = Plan(host=LOOP, bind=LOOP, port=port, direction="sequential", duration=2, rate=1)
        server = NativeServer(
            LOOP, port, seconds=1 if expired else 15, max_duration=2, max_rate_mbps=1
        )
    guard.port = port
    try:
        server.start()
        ready = server.status()
        check(ready["state"] == "Ready" and ready["addresses"] == [LOOP], "Listener failed.")
        check("invite" not in ready, "Unexpected invitation in IP server status.")
        yield server, plan
        server._thread.join(timeout=4)
        status = server.status()
        check(status["state"] == expected, f"Expected listener state {expected}.")
        check(not status["running"], "Listener still available.")
        check(guard.connected != expired, "Unexpected connection count.")
        if not expired:
            check(status["client"] == LOOP, "Unexpected client.")
    finally:
        server.stop()
        if expired or expected == "Completed":
            # A user can immediately press Start server on the same address and port.
            restarted = NativeServer(LOOP, port, seconds=3600)
            try:
                restarted.start()
                check(restarted.status()["state"] == "Ready", "Same-port restart failed.")
                check(restarted.status()["remaining_s"] > 3500, "One-hour lifetime lost.")
                print("One-hour same-port restart passed after", expected, flush=True)
            finally:
                restarted.stop()
        guard.clean()


def no_load(guard):
    from flow import native, native_io, native_protocol, network

    def forbidden(*args, **kwargs):
        guard.blocked = True
        raise CheckFailed("Unexpected payload phase before approval.")

    with (
        patch.object(native_protocol, "transmit", forbidden),
        patch.object(native_protocol, "receive", forbidden),
    ):
        print("Checking TLS without a test request", flush=True)
        with session(guard, "Stopped") as (server, plan):
            path = network.native_path(LOOP, plan.port, LOOP)
            timer = native_protocol.Guard(threading.Event(), 5)
            with native_io.connect(plan, path, timer, timer.expires) as wire:
                wire.perform(wire.tls.do_handshake, timer.expires)
                check(wire.tls.version() == "TLSv1.3", "TLS version mismatch.")
                status = server.status()
                check(status["state"] == "Handshake", "Unexpected handshake state.")
                server.stop()

        print("Checking rejection above the server rate limit", flush=True)
        with session(guard, "Failed") as (server, plan):
            result = native.run_ip(replace(plan, rate=2), threading.Event())
            check(result["outcome"] == "failed", "Server rate limit was ignored.")
            check([p["name"] for p in result["phases"]] == ["setup"], "Unexpected phase.")
            for key in ("observed", "legs", "intervals", "summaries"):
                check(not result.get(key), "Unexpected evidence before approval.")
        check("limit" in server.status()["error"].lower(), "Unexpected cause of rejection.")


def sequential(guard):
    from flow import exchange, native, native_protocol, network

    for name, operation in (
        ("condition wait", lambda: threading.Event().wait(0.009)),
        ("clock sleep", lambda: time.sleep(0.009)),
        ("local adapter check", lambda: network.selected_device(LOOP)),
    ):
        samples = []
        for _ in range(12):
            start = time.monotonic()
            operation()
            samples.append(1000 * (time.monotonic() - start))
        print(
            f"{name} in ms, mean {sum(samples) / len(samples):.2f}, max {max(samples):.2f}",
            flush=True,
        )

    with native_protocol.frame_timer(native_protocol.Guard(threading.Event(), 3)) as sleep:
        start = time.monotonic()
        for _ in range(12):
            sleep(0.009)
        print(
            f"Sender timer for 9 ms, mean {(time.monotonic() - start) * 1000 / 12:.2f} ms",
            flush=True,
        )
    print("Checking sequential transfer at 1 Mbps for two seconds per direction", flush=True)
    with session(guard, "Completed") as (_, plan):
        result = native.run_ip(plan, threading.Event())
        check(result["outcome"] == "completed", "Sequential transfer failed.")
        exchange.validate(result)
        check(result["source"] == "live" and result["engine"] == native.NAME, "Wrong engine.")
        observed = {"source": LOOP, "destination": LOOP, "port": plan.port}
        check(result["observed"] == observed, "Unexpected endpoints.")
        check(len(result["intervals"]) == 4, "Expected four receiver windows.")
        for direction, leg, summary in zip(
            ("upload", "download"), result["legs"], result["summaries"], strict=True
        ):
            check(leg["direction"] == summary["direction"] == direction, "Wrong direction.")
            check(leg["observed"] == observed, "Unexpected leg endpoints.")
            check(leg["rate_bps"] == 1_000_000 and leg["byte_limit"] == 250_000, "Wrong cap.")
            timing = leg["receiver_timing"][direction]
            check(timing["method"] == "receiver-window", "Missing receiver timing.")
            rows = [row for row in result["intervals"] if row["direction"] == direction]
            check(len(rows) == 2, "Missing interval.")
            check(0 < summary["bytes"] <= 250_000, "Transfer outside the byte budget.")
            check(1.9 <= summary["seconds"] <= 3, "Unexpected receiver duration.")
            for key in ("bytes", "seconds"):
                check(math.isclose(sum(row[key] for row in rows), summary[key]), "Bad totals.")
            for row in [*rows, summary]:
                check(row["role"] == "receiver", "Wrong metric role.")
                rate = 8 * row["bytes"] / row["seconds"] / 1e6
                check(math.isclose(row["mbps"], rate), "Bad receiver rate.")
            print(f"Verified {direction} received {summary['bytes']} bytes", flush=True)
            check(
                summary["bytes"] >= 225_000,
                "Hosted loopback missed over 10% of the capped load.",
            )


def speed_test(guard):
    from flow import exchange, native

    print("Checking automatic TCP speed in both directions on hosted loopback", flush=True)
    with session(guard, "Completed", speed=True) as (_, plan):
        record = native.run_ip(plan, threading.Event())
        check(record["outcome"] == "completed", f"Speed test failed {record['warnings']}")
        exchange.validate(record)
        for direction, leg, row in zip(
            ("upload", "download"), record["legs"], record["summaries"], strict=True
        ):
            check(
                leg["direction"] == row["direction"] == direction, "Speed direction mismatch."
            )
            check(leg["rate_bps"] == leg["byte_limit"] == 0, "Unexpected speed limit.")
            points = [i for i in record["intervals"] if i["direction"] == direction]
            check(len(points) == 10 and 9.9 <= row["seconds"] <= 11, "Bad speed window.")
            check(row["bytes"] == sum(i["bytes"] for i in points), "Bad receiver total.")
            check(
                row["role"] == "receiver" and row["mbps"] > 100, "Old rate cap still present."
            )
            print(
                f"Verified automatic {direction} {row['mbps']:.2f} Mbps on loopback", flush=True
            )


def cancel_and_expire(guard):
    from flow import native

    print("Checking cancellation during the first transfer", flush=True)
    with session(guard, "Failed", speed=True) as (_, plan):
        cancel = threading.Event()
        timer = threading.Timer(0.2, cancel.set)

        def emit(key, data):
            if key == "phase" and data["name"] == "measured":
                timer.start()

        try:
            result = native.run_ip(plan, cancel, emit)
        finally:
            timer.cancel()
            if timer.ident is not None:
                timer.join(timeout=1)
        check(cancel.is_set() and result["outcome"] == "cancelled", "Cancellation failed.")
        check(not result["summaries"] and not result["legs"], "Transfer survived cancellation.")

    print("Checking idle expiry and port release", flush=True)
    with session(guard, "Expired"):
        pass


if (
    __name__ != "__main__"
    or os.environ.get("GITHUB_ACTIONS") != "true"
    or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    or len(sys.argv) != 1
    or "flow" in sys.modules
    or "pytest" in sys.modules
    or threading.active_count() != 1
):
    raise SystemExit("Run only in a fresh Python process on a GitHub-hosted runner.")

guard = Guard()
sys.addaudithook(guard.audit)
try:
    # platform.platform() may launch a helper to gather metadata.
    with patch.object(platform, "platform", return_value=sys.platform):
        from flow.safety import require_live

        require_live()
        no_load(guard)
        sequential(guard)
        speed_test(guard)
        cancel_and_expire(guard)
except CheckFailed as exc:
    raise SystemExit(str(exc)) from None
except Exception as exc:
    # Never log peer messages, host details or full records.
    raise SystemExit(f"Native check failed with {type(exc).__name__}.") from None

print("Native checks passed. All loopback sockets and worker threads closed.")
