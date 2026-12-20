"""Exercise Winsock interface selection on hosted Windows. Only listen on loopback."""

import os
import socket
import struct
import sys
from ipaddress import IPv4Address


def report(label, sock, index):
    raw = sock.getsockopt(socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", 31), 4)
    print(
        label,
        "expected index",
        index,
        "raw",
        raw.hex(),
        "native",
        struct.unpack("=I", raw)[0],
        "network",
        struct.unpack("!I", raw)[0],
        flush=True,
    )


def main():
    if (
        sys.platform != "win32"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or not __debug__
    ):
        raise SystemExit("GitHub-hosted Windows only.")
    import psutil

    from flow import network, safety

    safety.require_live()
    stats = psutil.net_if_stats()
    address, device = next(
        (r.address, name)
        for name, rows in psutil.net_if_addrs().items()
        if name in stats and stats[name].isup
        for r in rows
        if r.family == socket.AF_INET
        and not IPv4Address(r.address).is_loopback
        and not IPv4Address(r.address).is_link_local
        and network._index(name)
    )
    index = network._index(device)
    with socket.socket() as bound:
        network.bind_device(bound, device, address)
        report("selected", bound, index)
        bound.bind((address, 0))
        report("bound", bound, index)
    host = "127.0.0.1"
    loop = network._index(network.selected_device(host))
    assert loop

    def select_loop(sock):
        sock.setsockopt(
            socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", 31), struct.pack("!I", loop)
        )

    with socket.socket() as listener, socket.socket() as client:
        listener.settimeout(4)
        client.settimeout(4)
        select_loop(listener)
        listener.bind((host, 0))
        listener.listen(1)
        report("listener", listener, loop)
        select_loop(client)
        client.bind((host, 0))
        client.connect(listener.getsockname())
        with listener.accept()[0] as accepted:
            report("client", client, loop)
            report("accepted", accepted, loop)
            select_loop(accepted)
            report("accepted after explicit selection", accepted, loop)


if __name__ == "__main__":
    main()
