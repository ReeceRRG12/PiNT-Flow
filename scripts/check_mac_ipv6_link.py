"""Which adapter does iPerf3 use for a chosen IPv6 address? For a disposable GitHub Mac only.

Two point-to-point links lead to the same peer address. Their far ends are in this script, not
in the Mac's own network stack, so every attempt has to leave by a link. Each one is refused.
"""

import ipaddress
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from flow import network
from flow.engine import discover
from flow.model import Plan
from flow.runner import arguments

# Documentation addresses. The interfaces disappear when the peer process ends.
PEER4, PEER6, PEER_LOCAL = "192.0.2.22", "2001:db8:77::22", "fe80::22"
LINKS = (("192.0.2.21", "2001:db8:77::21", "fe80::21"), ("", "2001:db8:77::31", "fe80::31"))


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def checksum(data):
    total = sum(word for (word,) in struct.iter_unpack("!H", data))
    while total > 65535:
        total = (total >> 16) + (total & 65535)
    return struct.pack("!H", total ^ 65535)


def refuse(frame):
    """Answer a connection attempt as a closed port would. Ignore everything else."""
    v6 = frame[4] >> 4 == 6
    size = 40 if v6 else (frame[4] & 15) * 4
    ip, tcp = frame[4 : 4 + size], frame[4 + size :]
    if ip[6 if v6 else 9] != 6 or len(tcp) < 20 or tcp[13] & 0x3F != 2:
        return None
    source, target = (ip[8:24], ip[24:40]) if v6 else (ip[12:16], ip[16:20])
    port, listener, seq = struct.unpack("!HHI", tcp[:8])
    ack = (seq + 1) & 0xFFFFFFFF
    reply = struct.pack("!HHIIBBHHH", listener, port, 0, ack, 0x50, 0x14, 0, 0, 0)
    if v6:
        pseudo = target + source + struct.pack("!II", 20, 6)
        header = struct.pack("!IHBB", 6 << 28, 20, 6, 64) + target + source
    else:
        pseudo = target + source + struct.pack("!HH", 6, 20)
        header = struct.pack("!BBHHHBBH", 0x45, 0, 40, 1, 0, 64, 6, 0) + target + source
        header = header[:10] + checksum(header) + header[12:]
    reply = reply[:16] + checksum(pseudo + reply) + reply[18:]
    return frame[:4] + header + reply, *(str(ipaddress.ip_address(a)) for a in (source, target))


def ifconfig(*args, check=True):
    subprocess.run(["/sbin/ifconfig", *args], check=check, timeout=10)


def peer():
    signal.alarm(240)
    links = {}
    for v4, v6, local in LINKS:
        link = socket.socket(socket.AF_SYSTEM, socket.SOCK_DGRAM, socket.SYSPROTO_CONTROL)
        link.connect("com.apple.net.utun_control")
        name = link.getsockopt(socket.SYSPROTO_CONTROL, 2, 32).strip(b"\0").decode()
        if v4:
            ifconfig(name, "inet", v4, PEER4, "netmask", "255.255.255.255", "up")
        ifconfig(name, "inet6", v6, "prefixlen", "64", "up")
        if not any(a.address.startswith("fe80") for a in psutil.net_if_addrs().get(name, [])):
            ifconfig(name, "inet6", f"{local}%{name}", "prefixlen", "64", check=False)
        links[link] = name
    os.setgroups([])
    os.setgid(int(os.environ["SUDO_GID"]))
    os.setuid(int(os.environ["SUDO_UID"]))
    print(json.dumps(list(links.values())), flush=True)
    while True:
        ready, _, _ = select.select([*links, sys.stdin], [], [])
        if sys.stdin in ready:
            return
        for link in ready:
            answer = refuse(link.recv(65536))
            if answer:
                link.send(answer[0])
                print(json.dumps([links[link], answer[1], answer[2]]), flush=True)


def iperf(engine, source, target, option=True):
    """The exact command that Flow would run, or the same one without the device option."""
    plan = Plan(host=target, bind=source, direction="upload", rate=10, duration=1)
    args = arguments(plan, engine, target)
    if not option:
        at = args.index("--bind-dev")
        del args[at : at + 2]
    done = subprocess.run(args, capture_output=True, text=True, timeout=20)
    errors = [json.loads(line) for line in done.stdout.splitlines() if '"error"' in line]
    return str(errors[0]["data"] if errors else done.stderr or "no error").rsplit(": ", 1)[-1]


def plain(name, source, target):
    """Flow's own device selection on an ordinary socket, as a control for the link."""
    family = socket.AF_INET6 if ":" in target else socket.AF_INET

    def address(host, port):
        return socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)[0][4]

    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        network.bind_device(sock, name, source)
        sock.bind(address(source, 0))
        sock.connect(address(target, 5201))
    return "connected"


def main():
    require(
        os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and sys.platform == "darwin",
        "GitHub-hosted Mac only",
    )
    engine = discover(str(Path(sys.argv[1]).resolve()))
    command = ["sudo", "-n", sys.executable, "-B", "-u", __file__, "peer"]
    remote = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    first, second = json.loads(remote.stdout.readline())
    seen = []

    def listen():
        for line in remote.stdout:
            seen.append(tuple(json.loads(line)))

    threading.Thread(target=listen, daemon=True).start()
    time.sleep(3)
    rows = {row["name"]: row for row in network.interfaces()}
    local = {
        n: next((a for a in rows[n]["addresses"] if a.startswith("fe80")), "")
        for n in (first, second)
    }
    print("Links", {n: rows[n]["addresses"] for n in (first, second)}, flush=True)

    def attempt(label, name, source, action):
        seen.clear()
        try:
            outcome = action()
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            outcome = f"{type(exc).__name__}: {exc}"[:160]
        time.sleep(0.4)
        # The address on the wire has no zone.
        held = {(link, a) for link, a, _ in seen} == {(name, source.partition("%")[0])}
        shown = "left by the chosen adapter" if held else "NOT SEEN on the chosen adapter only"
        print(
            f"RESULT {label} | {shown} | {len(seen)} attempts {sorted(set(seen))} | {outcome}"
        )
        return held

    checks = [("IPv4, first link", first, LINKS[0][0], PEER4)]
    checks += [("IPv6, first link", first, LINKS[0][1], PEER6)]
    checks += [("IPv6, second link", second, LINKS[1][1], PEER6)]
    for title, name in (("first", first), ("second", second)):
        if local[name]:
            zone = socket.if_nametoindex(name)
            checks += [(f"Link-local, {title} link", name, local[name], f"{PEER_LOCAL}%{zone}")]
    held, controls = {}, {}
    for label, name, source, target in checks:
        controls[label] = attempt(
            f"plain socket: {label}", name, source, lambda: plain(name, source, target)
        )
        held[label] = attempt(
            f"iPerf3 as Flow runs it: {label}",
            name,
            source,
            lambda: iperf(engine, source, target),
        )
        attempt(
            f"iPerf3 without --bind-dev: {label}",
            name,
            source,
            lambda: iperf(engine, source, target, False),
        )
    remote.stdin.close()
    print("VERDICT controls:", json.dumps(controls))
    print("VERDICT iPerf3 as Flow runs it:", json.dumps(held))
    require(controls["IPv6, second link"], "INCONCLUSIVE: the control failed")


if __name__ == "__main__":
    peer() if sys.argv[1:] == ["peer"] else main()
