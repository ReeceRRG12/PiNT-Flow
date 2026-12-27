"""One refused native connection on a disposable GitHub Mac. No external Flow peer."""

import hashlib
import os
import platform
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

# The peer address belongs only to the other end of our temporary point-to-point link.
SOURCE, PEER, PORT = "192.0.2.21", "192.0.2.22", 5202
HOST = "raw.githubusercontent.com"
REVISION = "adcca27d24ee36b551e173f24d413132ac58e298"
LICENCE = "5337273e373aae69b60f88c608710a6aee5c865ea821314d9482098734dbefa1"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def checksum(data):
    total = sum(word for (word,) in struct.iter_unpack("!H", data))
    while total > 65535:
        total = (total >> 16) + (total & 65535)
    return struct.pack("!H", total ^ 65535)


def refusal(frame):
    """Emulate a closed port for exactly one empty SYN on this isolated link."""
    family = struct.pack("!I", socket.AF_INET)
    local, remote = map(socket.inet_aton, (SOURCE, PEER))
    ip, tcp = frame[4:24], frame[24:]
    require(
        frame[:4] == family
        and len(ip) == 20
        and ip[0] == 0x45
        and ip[9] == 6
        and ip[12:] == local + remote
        and len(tcp) >= 20,
        "Unexpected IPv4 traffic on the test link",
    )
    src, dst, seq = struct.unpack("!HHI", tcp[:8])
    require(
        dst == PORT and tcp[13] & 0x3F == 2 and len(tcp) == (tcp[12] >> 4) * 4,
        "Expected a single SYN without payload",
    )
    ack = (seq + 1) & 0xFFFFFFFF
    header = struct.pack("!BBHHHBBH", 0x45, 0, 40, 1, 0, 64, 6, 0) + remote + local
    reply = struct.pack("!HHIIBBHHH", PORT, src, 0, ack, 0x50, 0x14, 0, 0, 0)
    pseudo = remote + local + struct.pack("!HH", 6, len(reply))
    return (
        family
        + header[:10]
        + checksum(header)
        + header[12:]
        + reply[:16]
        + checksum(pseudo + reply)
        + reply[18:]
    )


def peer():
    # Only setup needs privilege. Closing the kernel control removes the interface.
    signal.alarm(80)
    with socket.socket(socket.AF_SYSTEM, socket.SOCK_DGRAM, socket.SYSPROTO_CONTROL) as link:
        link.connect("com.apple.net.utun_control")
        name = link.getsockopt(socket.SYSPROTO_CONTROL, 2, 32).strip(b"\0").decode()
        require(re.fullmatch(r"utun\d+", name), "Unexpected interface")
        subprocess.run(
            ["/sbin/ifconfig", name, "inet", SOURCE, PEER, "netmask", "255.255.255.252", "up"],
            timeout=5,
            check=True,
        )
        os.setgroups([])
        os.setgid(int(os.environ["SUDO_GID"]))
        os.setuid(int(os.environ["SUDO_UID"]))
        require(os.geteuid() != 0, "Expected unprivileged observer")
        print(name, flush=True)
        sent = False
        while True:
            ready, _, _ = select.select([link, sys.stdin], [], [], 45)
            require(ready, "Timed out waiting for the client")
            if link in ready:
                frame = link.recv(65536)
                if frame[:4] == struct.pack("!I", socket.AF_INET6):
                    continue  # Ignore automatic IPv6 traffic on a new interface.
                require(not sent, "Additional IPv4 traffic after refusal")
                reply = refusal(frame)
                print("SYN", flush=True)
                # Leave a short interval for the independent HTTPS samples.
                time.sleep(0.45)
                reset_time = time.monotonic()
                require(link.send(reply) == len(reply), "Could not return the refusal")
                sent = True
                print(reset_time, flush=True)
            elif sys.stdin in ready:
                require(sent, "The virtual peer saw no SYN")
                return


def route(host, device=None):
    scope = ["-ifscope", device] if device else []
    result = subprocess.check_output(
        ["/sbin/route", "-n", "get", "-inet", *scope, host], text=True, timeout=3
    )
    names = re.findall(r"(?m)^\s*interface:[ \t]*(\S+)", result)
    require(len(names) == 1, "Ambiguous route")
    return names[0]


def client(device):
    from PySide6.QtWidgets import QApplication

    from flow import desktop, native_io, network
    from flow.brand import VERSION
    from flow.model import Plan
    from flow.safety import require_live

    require_live()
    require(os.geteuid() != 0 and VERSION == os.environ["EXPECTED_VERSION"], "Wrong client")
    require(re.fullmatch(r"utun\d+", device), "Expected a temporary test link")
    require(route(PEER) == route(PEER, device) == device, "Peer outside the test link")
    index = socket.if_nametoindex(device)
    plan = Plan(host=PEER, port=PORT, bind=SOURCE, direction="upload", rate=0.1, duration=1)
    app = QApplication([])
    window = desktop.Window()
    page = window.client
    events = []
    violations = []

    def wait_for(condition, label):
        end = time.monotonic() + 12
        while not condition():
            require(time.monotonic() < end, f"Timed out during {label}")
            app.processEvents()
            time.sleep(0.01)

    def stop(reason):
        violations.append(reason)
        raise RuntimeError(reason)

    def audit(event, args):
        if event == "socket.connect":
            sock, target = args
            if (
                "start" not in events
                or "connect" in events
                or target != (PEER, PORT)
                or sock.getsockname()[0] != SOURCE
                or sock.getsockopt(socket.IPPROTO_IP, getattr(socket, "IP_BOUND_IF", 25))
                != index
            ):
                stop("Unexpected connection, source or adapter")
            events.append("connect")
        elif event == "socket.__new__" and args[1:3] != (socket.AF_INET, socket.SOCK_STREAM):
            stop("Unexpected socket type")
        elif event in {"subprocess.Popen", "os.posix_spawn"}:
            if list(args[1]) == ["/sbin/route", "-n", "get", "-inet", "-ifscope", device, PEER]:
                if event == "subprocess.Popen":
                    events.append("route")
            else:
                stop("Unexpected helper")
        elif event in {"socket.getaddrinfo", "os.system"}:
            stop("Unexpected resolution or helper")

    try:
        window.show()
        wait_for(lambda: window.server.scan is None, "initial interface scan")
        page.apply(plan, device=device)
        require(page.plan() == plan and page.bind.selected_device() == device, "Wrong plan")
        # Fail closed even if a future client attempts TLS. Never replace the connect call.
        native_io.client_context = lambda: stop("Unexpected TLS")
        if VERSION == "0.6.9":
            verify = network.verify_mac_binding

            def observed_binding(*args):
                verify(*args)
                events.append("verified binding")

            network.verify_mac_binding = observed_binding
        platform.platform()  # Cache OS metadata before auditing the client.
        sys.addaudithook(audit)
        page.inspect_button.click()
        wait_for(
            lambda: (
                page.check
                and not page.check.thread.is_alive()
                and all(item in page.path.text() for item in (device, SOURCE, PEER))
            ),
            "source preview",
        )
        require(not events and not violations and page.start.isEnabled(), "Unsafe preview")
        print(f"Flow {VERSION} Qt source preview complete, no connection or helper")
        events.append("start")
        page.start.click()
        wait_for(lambda: not page.testing and page.start.isEnabled(), "first connection")
        expected = (
            ["start", "connect"]
            if VERSION == "0.6.8"
            else ["start", "route", "verified binding", "connect"]
        )
        print("Application events", events, "violations", violations)
        require(not violations and events == expected, "Unexpected connection sequence")
        require(page.last, "The UI did not return a record")
        record = window.store.read(page.last["id"])
        require(
            page.state.text() == "Failed"
            and "Nothing is listening" in page.detail.text()
            and page.result.text() == "No measurement"
            and window.engine is None
            and record["outcome"] == "failed"
            and record["source"] == "live"
            and record["path"]["interface"] == device
            and [p["name"] for p in record["phases"]] == ["setup"]
            and not any(record.get(k) for k in ("observed", "intervals", "summaries", "legs")),
            "The UI and stored result did not confirm a refusal before measurement",
        )
        print("One source- and interface-bound TCP attempt. Nothing is listening. Setup only.")
    finally:
        window.close()
        app.processEvents()


class HTTPS:
    """Fresh, uncached TLS sessions to one pinned address, using two route selections."""

    def __init__(self):
        import ipaddress

        self.ip = socket.getaddrinfo(HOST, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        require(ipaddress.ip_address(self.ip).is_global, "Non-public HTTPS address")
        self.device = route(self.ip)
        self.source = None

    def sample(self, phase):
        import psutil

        require(route(self.ip) == self.device, "HTTPS route changed")
        requests = []
        for extra in ([], ["--interface", self.device]):
            process = subprocess.Popen(
                [
                    "/usr/bin/curl",
                    "-q",
                    "-4",
                    "--silent",
                    "--show-error",
                    "--fail",
                    "--noproxy",
                    "*",
                    "--max-time",
                    "5",
                    "--resolve",
                    f"{HOST}:443:{self.ip}",
                    *extra,
                    "-w",
                    "\n%{http_code} %{local_ip} %{remote_ip} %{time_total}",
                    f"https://{HOST}/ReeceRRG12/PiNT-Flow/{REVISION}/LICENSE",
                ],
                stdout=subprocess.PIPE,
            )
            requests.append(process)
        launched = time.monotonic()
        completed = []
        for mode, process in zip(("default", "selected"), requests, strict=True):
            output, _ = process.communicate(timeout=7)
            completed.append(time.monotonic())
            require(process.returncode == 0, f"{phase} {mode} HTTPS failed")
            body, status = output.rsplit(b"\n", 1)
            code, source, remote, seconds = status.decode().split()
            if self.source is None:
                self.source = source
            require(
                code == "200"
                and remote == self.ip
                and float(seconds) <= 5
                and source == self.source
                and source in [row.address for row in psutil.net_if_addrs()[self.device]]
                and hashlib.sha256(body).hexdigest() == LICENCE,
                f"{phase} {mode} HTTPS identity, path, status, timing or content changed",
            )
            print(f"HTTPS {phase} {mode} 200 verified {seconds}s")
        return launched, completed


def check():
    require(os.geteuid() != 0, "The client must run as the runner user")
    web = HTTPS()
    web.sample("baseline")
    startup = Path(__file__).with_name("check_macos_startup.py")
    with subprocess.Popen([sys.executable, "-I", "-B", startup]) as package:
        time.sleep(4)
        require(package.poll() is None, "Packaged startup finished early")
        web.sample("startup")
        require(package.wait(timeout=30) == 0, "Packaged startup failed")

    command = [sys.executable, "-I", "-B", "-u", __file__]
    setup = [
        "sudo",
        "-n",
        "--preserve-env=GITHUB_ACTIONS,RUNNER_ENVIRONMENT",
        sys.executable,
        "-S",
        *command[1:],
    ]
    with subprocess.Popen(
        [*setup, "--peer"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as fixture:
        name = fixture.stdout.readline().strip()
        require(re.fullmatch(r"utun\d+", name), "Virtual link unavailable")
        web.sample("before")
        with subprocess.Popen([*command, "--client", name]) as ui:
            while not select.select([fixture.stdout], [], [], 0.1)[0]:
                require(ui.poll() is None, "Client stopped before the SYN")
            require(fixture.stdout.readline().strip() == "SYN", "Missing SYN")
            launched, completed = web.sample("during")
            reset = float(fixture.stdout.readline())
            require(launched < reset, "HTTPS samples started after refusal")
            print(f"Single SYN, HTTPS launched {(reset - launched) * 1000:.0f} ms before RST")
            print(
                "HTTPS responses complete before reset",
                sum(t < reset for t in completed),
                "of 2",
            )
            require(ui.wait(timeout=15) == 0, "Qt client failed")
        web.sample("after")
        time.sleep(max(0, reset + 30 - time.monotonic()))
        web.sample("30s")
        fixture.stdin.close()
        require(fixture.wait(timeout=5) == 0, "Unexpected peer traffic")
    print("PASS. One virtual refusal, no measurement, stable HTTPS path.")


if __name__ == "__main__":
    require(
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("PINT_FLOW_OFFLINE")
        and not (Path(__file__).resolve().parents[1] / ".local/offline-only").exists(),
        "This check requires a disposable GitHub-hosted Apple Silicon runner",
    )
    if sys.argv[1:] == ["--peer"]:
        peer()
    elif len(sys.argv) == 3 and sys.argv[1] == "--client":
        signal.alarm(40)
        client(sys.argv[2])
    elif len(sys.argv) == 1:
        check()
    else:
        raise SystemExit("Unexpected arguments")
