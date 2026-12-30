"""iPerf3 from a chosen IPv6 address on a disposable GitHub Mac, over a virtual link only."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import build_iperf
import psutil

from flow import network
from flow.engine import discover
from flow.model import Plan
from flow.runner import arguments

# Documentation addresses on two virtual Ethernet ports that exist only on this runner.
NEAR, FAR = "feth70", "feth71"
V4, PEER4 = "192.0.2.21", "192.0.2.22"
V6, PEER6 = "2001:db8:77::21", "2001:db8:77::22"
BIND_TO_DEVICE = 0x1134  # Darwin sys/socket.h. Python does not export it on a Mac.


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def ifconfig(*args):
    subprocess.run(["sudo", "-n", "/sbin/ifconfig", *args], check=True, timeout=10)


def link():
    for name in (NEAR, FAR):
        ifconfig(name, "create")
    ifconfig(NEAR, "peer", FAR)
    for name, v4, v6 in ((NEAR, V4, V6), (FAR, PEER4, PEER6)):
        ifconfig(name, "inet", v4, "netmask", "255.255.255.0", "up")
        ifconfig(name, "inet6", v6, "prefixlen", "64")
    end = time.monotonic() + 15
    while time.monotonic() < end:
        shown = [subprocess.check_output(["/sbin/ifconfig", n], text=True) for n in (NEAR, FAR)]
        if not any("tentative" in text or v not in text for text, v in zip(shown, (V6, PEER6))):
            return
        time.sleep(0.5)
    raise RuntimeError("The virtual link never became ready")


def option(family, level, name, value):
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.setsockopt(level, name, value)
        except OSError as exc:
            return os.strerror(exc.errno)
    return "accepted"


def options():
    """Which ways of choosing a device does this kernel accept on each kind of socket?"""
    index, name = socket.if_nametoindex(NEAR), NEAR.encode().ljust(16, b"\0")
    six, ip6 = socket.AF_INET6, socket.IPPROTO_IPV6
    return {
        "SO_BINDTODEVICE on IPv4": option(
            socket.AF_INET, socket.SOL_SOCKET, BIND_TO_DEVICE, name
        ),
        "SO_BINDTODEVICE on IPv6": option(six, socket.SOL_SOCKET, BIND_TO_DEVICE, name),
        "IP_BOUND_IF on IPv6": option(six, socket.IPPROTO_IP, 25, index),
        "IPV6_BOUND_IF on IPv6": option(six, ip6, 125, index),
    }


def reference(source, peer):
    """Flow's own device selection on a plain socket, to prove that the link works."""
    family = socket.AF_INET6 if ":" in peer else socket.AF_INET
    with socket.create_server((peer, 5209), family=family) as server:
        server.settimeout(5)
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            try:
                network.bind_device(sock, NEAR, source)
                sock.bind((source, 0))
                sock.connect((peer, 5209))
                server.accept()[0].close()
            except OSError as exc:
                return f"{type(exc).__name__}: {exc}"
    return "connected"


def run(engine, args, peer):
    server = subprocess.Popen(
        [engine.path, "-s", "-1", "-B", peer, "-p", "5201"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        end = time.monotonic() + 5
        while not any(
            c.status == "LISTEN" for c in psutil.Process(server.pid).net_connections()
        ):
            require(server.poll() is None and time.monotonic() < end, "No iPerf3 server")
            time.sleep(0.05)
        before = psutil.net_io_counters(pernic=True)[NEAR].bytes_sent
        done = subprocess.run(args, capture_output=True, text=True, timeout=25)
        sent = psutil.net_io_counters(pernic=True)[NEAR].bytes_sent - before
    finally:
        server.kill()
        server.wait(5)
    received, error = 0, done.stderr.strip()
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "error":
            error = event["data"]
        if event.get("event") == "end":
            received = event["data"].get("sum_received", {}).get("bytes", 0)
            error = event["data"].get("error", error)
    ok = done.returncode == 0 and received > 100_000
    return {
        "ok": ok,
        "received": received,
        "over_link": sent,
        "exit": done.returncode,
        "error": error[:200],
    }


def flow_args(engine, source, peer):
    """The exact command that Flow would run."""
    plan = Plan(host=peer, bind=source, direction="upload", rate=10, duration=1)
    args = arguments(plan, engine, peer)
    require(args[args.index("--bind-dev") + 1] == NEAR, "Flow chose another device")
    return args


def link_local():
    """Flow lists link-local addresses with a numeric zone. The peer is on the same link."""
    found = {}
    for row in network.interfaces():
        if row["name"] in (NEAR, FAR):
            found[row["name"]] = next((a for a in row["addresses"] if a[:4] == "fe80"), "")
    if not (found.get(NEAR) and found.get(FAR)):
        return "", "", ""
    peer = found[FAR].partition("%")[0]
    return found[NEAR], f"{peer}%{socket.if_nametoindex(NEAR)}", found[FAR]


def compare(label, engine):
    print(f"\n{label}: {engine.version}", flush=True)
    rows = {}

    def case(name, args, peer):
        try:
            rows[name] = run(engine, args(), peer)
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            rows[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        print(f"RESULT {label} | {name} | {json.dumps(rows[name])}", flush=True)

    def no_device():
        args = flow_args(engine, V6, PEER6)
        at = args.index("--bind-dev")
        return args[:at] + args[at + 2 :]

    case("IPv4 as Flow runs it", lambda: flow_args(engine, V4, PEER4), PEER4)
    case("IPv6 without --bind-dev", no_device, PEER6)
    case("IPv6 as Flow runs it", lambda: flow_args(engine, V6, PEER6), PEER6)
    case("IPv6 with -6 added", lambda: [*flow_args(engine, V6, PEER6), "-6"], PEER6)
    source, target, listen = link_local()
    if source:
        case("Link-local as Flow runs it", lambda: flow_args(engine, source, target), listen)
    else:
        print("No link-local addresses on the virtual link", flush=True)
    return rows


def corrected(source):
    """Choose the option from the socket's own family. 3.22.2 compares it with IPPROTO values."""
    for old, new in (
        ("    int opt;\n", "    int level, opt;\n"),
        (
            "        case IPPROTO_IP:\n",
            "        case AF_INET:\n            level = IPPROTO_IP;\n",
        ),
        (
            "        case IPPROTO_IPV6:\n",
            "        case AF_INET6:\n            level = IPPROTO_IPV6;\n",
        ),
        ("setsockopt(s, domain, opt, &index", "setsockopt(s, level, opt, &index"),
        (
            "bind_to_device(s, domain, bind_dev)",
            "bind_to_device(s, server_res->ai_family, bind_dev)",
        ),
    ):
        require(source.count(old) == 1, f"Review the correction against net.c: {old.strip()}")
        source = source.replace(old, new)
    return source


def build(correct):
    """The same build as the package, without SO_BINDTODEVICE so that the older code runs."""
    prepare = original = build_iperf.prepare_source

    def patched(directory, *rest):
        src = original(directory, *rest)
        net = src / "src" / "net.c"
        net.write_text(corrected(net.read_text()))
        return src

    build_iperf.prepare_source = patched if correct else prepare
    os.environ["iperf3_cv_header_so_bindtodevice"] = "no"
    try:
        built = build_iperf.build()
    finally:
        build_iperf.prepare_source = original
        del os.environ["iperf3_cv_header_so_bindtodevice"]
    kept = built.with_name("iperf3-corrected" if correct else "iperf3-older-code")
    built.replace(kept)
    return discover(str(kept))


def main():
    require(
        os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and sys.platform == "darwin",
        "GitHub-hosted Mac only",
    )
    link()
    print("Kernel options", json.dumps(options()), flush=True)
    paths = {"IPv4": reference(V4, PEER4), "IPv6": reference(V6, PEER6)}
    print("Plain sockets on the chosen device", json.dumps(paths), flush=True)
    shipped = compare("Shipped 0.7.6", discover(str(Path(sys.argv[1]).resolve())))
    brew = Path("/opt/homebrew/bin/iperf3")
    if brew.is_file():
        compare("Homebrew", discover(str(brew)))
    older = compare("Older device code", build(False))
    fixed = compare("Corrected code", build(True))
    flow, plain = "IPv6 as Flow runs it", "IPv6 without --bind-dev"
    require(shipped[plain]["ok"] and paths["IPv6"] == "connected", "INCONCLUSIVE: no IPv6 link")
    print("\nVERDICT shipped:", "works" if shipped[flow]["ok"] else "FAULT CONFIRMED")
    print("VERDICT older device code:", "works" if older[flow]["ok"] else "FAULT CONFIRMED")
    print("VERDICT corrected code:", "works" if fixed[flow]["ok"] else "still fails")


if __name__ == "__main__":
    main()
