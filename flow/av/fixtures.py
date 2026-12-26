"""Portable synthetic iPerf3 client JSON, plus matching receiver-side evidence."""

from ..engine import Engine
from .plan import trial_arguments

# Capabilities only. No executable lookup or child process.
ENGINE = Engine(
    "iperf3",
    "iperf 3.22.2 (simulated)",
    frozenset(
        "-c -p -t -i -u -l -b -R --version4 --pacing-timer --connect-timeout "
        "--json-stream --forceflush --get-server-output".split()
    ),
)


def capture(settings, rate, duration, case):
    """Drive the fixture from Flow's planned single-stream UDP arguments."""
    args = trial_arguments(settings, rate, duration, ENGINE, "192.0.2.2")

    def option(flag):
        return int(args[args.index(flag) + 1])

    size = option("-l")
    bps = option("-b")
    reverse = "-R" in args
    test = dict(
        protocol="UDP",
        num_streams=1,
        reverse=int(reverse),
        bidir=0,
        omit=0,
        duration=option("-t"),
        blksize=size,
        target_bitrate=bps,
        interval=option("-i"),
    )
    start = {"test_start": test, "cookie": "simulated-session"}
    if rate < case.get("from_mbps", 0):
        case = {}
    send, receive = [], []
    total = lost = 0

    def receiver(seconds, packets, drops, jitter):
        return dict(
            seconds=seconds,
            bytes=(packets - drops) * size,
            packets=packets,
            lost_packets=drops,
            lost_percent=100 * drops / packets,
            jitter_ms=jitter,
            sender=False,
        )

    for second in range(1, duration + 1):
        n = bps * second * case.get("sender_percent", 100) // (8 * size * 100)
        packets = n - total
        total = n
        pct = case.get("loss_by_second", {}).get(str(second), 0)
        drops = max(1, round(packets * pct / 100)) if pct else 0
        lost += drops
        bounds = {"start": second - 1, "end": second, "omitted": False}
        send.append(
            {"sum": dict(bounds, seconds=1, bytes=packets * size, packets=packets, sender=True)}
        )
        receive.append({"sum": bounds | receiver(1, packets, drops, 0.15 if drops else 0.1)})

    sent = dict(seconds=duration, packets=total, bytes=total * size, sender=True)
    end = {"sum_sent": sent}
    data = {"start": start, "intervals": [] if reverse else send, "end": end}
    if not case.get("missing_receiver"):
        end["sum_received"] = receiver(duration, total, lost, 0.1)
        if reverse:
            data["intervals"] = receive
        else:
            data["server_output_json"] = {
                "start": start | {"accepted_connection": {"host": "192.0.2.1"}},
                "intervals": receive,
            }
    return data
