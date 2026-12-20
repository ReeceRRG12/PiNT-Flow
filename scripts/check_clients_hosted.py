"""Real client/server transfers, restricted to a dedicated pair of hosted Linux namespaces."""

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE, SERVER = "192.0.2.50", "192.0.2.51"


def verify_environment(side):
    if (
        not sys.platform.startswith("linux")
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("PINT_FLOW_OFFLINE") == "1"
        or (ROOT / ".local/offline-only").exists()
        or not __debug__
        or os.geteuid() == 0
    ):
        raise SystemExit("Requires the isolated GitHub-hosted integration job.")
    import socket

    import psutil

    assert set(os.listdir("/sys/class/net")) == {"lo", side}
    assert not any(
        row.split()[1] == "00000000"
        for row in Path("/proc/net/route").read_text().splitlines()[1:]
    )
    ips = [r.address for r in psutil.net_if_addrs()[side] if r.family == socket.AF_INET]
    assert ips == [SERVER if side == "server" else SOURCE]
    # The veth pair can have its addresses before both ends report carrier.
    for _ in range(50):
        stats = psutil.net_if_stats().get(side)
        if stats and stats.isup:
            break
        time.sleep(0.1)
    assert stats and stats.isup, (side, stats)
    print(side, ips, "carrier up", flush=True)


def listen(ready, speed):
    # Use the checked-out server and the clients' installed wheel in separate processes.
    sys.path.insert(0, str(ROOT))
    from flow.native import NativeServer

    server = NativeServer(SERVER, seconds=35, speed_test=speed)
    server.start()
    try:
        status = server.status()
        assert status["state"] == "Ready" and status["addresses"] == [SERVER]
        assert status["port"] == 5202 and "invite" not in status
        ready.touch(exist_ok=False)
        while server.status()["running"]:
            time.sleep(0.05)
        status = server.status()
        assert status["state"] == "Completed" and status["client"] == SOURCE, status
        print("One IP test completed, listener closed.")
    finally:
        server.stop()


def test_client(name, speed):
    sys.path.insert(0, str(ROOT / name))
    rate = "auto" if speed else 1
    if name == "desktop":
        from network import flow_client, flow_path, flow_source

        def current():
            return flow_path.snapshot("client", native=True)

        snapshot = current()
        print(
            "Desktop",
            snapshot.name,
            snapshot.addresses,
            snapshot.up,
            flow_source.sources(snapshot),
            flush=True,
        )
        review = flow_source.prepare(snapshot, SOURCE, SERVER, "5202", rate=rate)
        result = flow_client.NativeJob.server(review, current).run()
        assert result.status == "completed" and result.adapter == "client", result.warnings
        doc = result.native
        assert [leg.receiver_mbps for leg in result.legs] == [
            r["mbps"] for r in doc["summaries"]
        ]
    else:
        from app import Desktop

        beacon = Desktop(lab=True)
        assert {"address": SOURCE, "interface": "client"} in beacon.flow_native_sources()
        doc = beacon.flow_native_run(SOURCE, SERVER, 5202, rate, True, False)

    assert doc["source"] == "live" and doc["outcome"] == "completed"
    assert doc["engine"] == "PiNT Flow TCP/1"
    assert doc["observed"] == {"source": SOURCE, "destination": SERVER, "port": 5202}
    assert doc["path"]["interface"] == "client"
    assert [r["direction"] for r in doc["summaries"]] == ["upload", "download"]
    duration = 10 if speed else 2
    assert len(doc["intervals"]) == duration * 2
    assert doc["config"]["rate"] == (0 if speed else 1)
    for row in doc["summaries"]:
        assert row["role"] == "receiver" and row["bytes"] > 0
        assert duration - 0.1 <= row["seconds"] <= duration + 1
        assert row["bytes"] == sum(
            i["bytes"] for i in doc["intervals"] if i["direction"] == row["direction"]
        )
        assert (
            0 < row["mbps"]
            and abs(row["mbps"] - 8 * row["bytes"] / row["seconds"] / 1e6) < 1e-5
        )
        print(
            name,
            row["direction"],
            row["bytes"],
            "received bytes,",
            round(row["mbps"], 3),
            "Mbps",
            flush=True,
        )
        if speed:
            # Allow for protocol overhead and scheduler variation on the hosted link.
            ceiling = 200 if row["direction"] == "upload" else 400
            assert 0.80 * ceiling <= row["mbps"] <= 1.05 * ceiling, "Unexpected link rate"
        else:
            assert row["bytes"] <= 250_000


if __name__ == "__main__":
    target = sys.argv[1]
    assert sys.argv[2] in ("limited", "speed")
    speed = sys.argv[2] == "speed"
    if target == "server":
        verify_environment("server")
        listen(Path(sys.argv[3]), speed)
    elif target in {"beacon", "desktop"}:
        verify_environment("client")
        test_client(target, speed)
    else:
        raise SystemExit("Unknown test role.")
