"""Exercise the installed wheel across two isolated GitHub-hosted namespaces."""

import os
import sys
import time
from pathlib import Path
from threading import Event

ADDRESSES = {"advert": "192.0.2.51", "browse": "192.0.2.50"}
PORT = 5312


def check_namespace(side):
    if (
        not __debug__
        or not sys.platform.startswith("linux")
        or os.geteuid() == 0
        or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.getenv("PINT_FLOW_OFFLINE") == "1"
        or (Path(__file__).resolve().parents[1] / ".local/offline-only").exists()
    ):
        raise SystemExit("Use the isolated GitHub-hosted discovery check.")
    import psutil

    from flow.network import selected_device

    assert set(os.listdir("/sys/class/net")) == {"lo", side}
    assert not any(
        row.split()[1] == "00000000"
        for row in Path("/proc/net/route").read_text().splitlines()[1:]
    )
    # The peer can have an address before Linux reports carrier on both ends.
    for _ in range(50):
        link = psutil.net_if_stats().get(side)
        if link and link.isup:
            break
        time.sleep(0.1)
    assert link and link.isup, (side, link)
    assert selected_device(ADDRESSES[side]) == side
    print(side, ADDRESSES[side], "carrier up", flush=True)


def advertise():
    from flow.native import MIN_SPEED_LIFETIME, NativeServer

    # The shortest lifetime a speed test server accepts, and still within the TTL.
    server = NativeServer(
        ADDRESSES["advert"], PORT, seconds=MIN_SPEED_LIFETIME, speed_test=True
    )
    server.start()
    try:
        advertised = False
        while (status := server.status())["running"]:
            advertised |= status["mdns"]["state"] == "advertising"
            time.sleep(0.05)
        assert advertised and status["state"] == "Expired" and not status["client"], status
        print("Server expired with its single TCP slot unused.")
    finally:
        server.stop()


def browse():
    from zeroconf import IPVersion, ServiceBrowser, ServiceListener, Zeroconf

    from flow.brand import VERSION

    class Observer(ServiceListener):
        def add_service(self, zc, type_, name):
            self.name = name
            found.set()

        def update_service(self, zc, type_, name):
            pass

        def remove_service(self, zc, type_, name):
            if name == self.name:
                removed.set()

    observer = Observer()
    found, removed = Event(), Event()
    service = "_pint-flow._tcp.local."
    with Zeroconf(interfaces=[ADDRESSES["browse"]], ip_version=IPVersion.V4Only) as zc:
        browser = ServiceBrowser(zc, service, observer)
        try:
            assert found.wait(7), "No Flow service found"
            info = zc.get_service_info(service, observer.name, timeout=2000)
            assert (
                info and info.port == PORT and info.parsed_addresses() == [ADDRESSES["advert"]]
            )
            assert info.decoded_properties == {
                "txtvers": "1",
                "version": VERSION,
                "mode": "speed",
                "seconds": "10",
                "wire": "2",
            }
            print("Resolved", info.name, info.server, info.parsed_addresses(), info.port)
            assert removed.wait(24), "No withdrawal before the 30-second TTL"
            print("Received the withdrawal without a TCP probe.")
        finally:
            browser.cancel()


if __name__ == "__main__":
    side = sys.argv[1]
    check_namespace(side)
    (advertise if side == "advert" else browse)()
