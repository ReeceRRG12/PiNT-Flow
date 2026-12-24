"""Temporary. Find which end of an iPerf3 UDP test fails with two streams. Hosted loopback only."""

import json
import os
import platform
import select
import socket
import struct
import subprocess
import sys
import threading
import time

LOOP = "127.0.0.1"
HELLO, REPLY = struct.pack("=I", 0x36373839), struct.pack("=I", 0x39383736)
START, RUNNING, END, PARAMS, STREAMS, RESULTS, SHOW = 1, 2, 4, 9, 10, 13, 14
STREAM_IDS = (1, 3, 4, 5)


def udp(port=0, shared=False):
    sock = socket.socket(type=socket.SOCK_DGRAM)
    if shared:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((LOOP, port))
    sock.settimeout(2)
    return sock


def free_port():
    while True:
        with socket.socket() as sock:
            sock.bind((LOOP, 0))
            port = sock.getsockname()[1]
            try:
                udp(port).close()
                return port
            except OSError:
                continue


def exact(sock, size):
    data = b""
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise ConnectionError("The other end closed the control connection.")
        data += part
    return data


def read_json(sock):
    return json.loads(exact(sock, struct.unpack("!I", exact(sock, 4))[0]))


def write_json(sock, value):
    raw = json.dumps(value).encode()
    sock.sendall(struct.pack("!I", len(raw)) + raw)


def received(sock):
    try:
        return repr(sock.recv(2048))
    except OSError as exc:
        return f"nothing ({type(exc).__name__})"


def plain_sockets():
    """Repeat what the iPerf3 server does for two streams, without iPerf3."""
    first, one, two = udp(shared=True), udp(), udp()
    port = first.getsockname()[1]
    one.sendto(b"stream 1", (LOOP, port))
    first.connect(first.recvfrom(64)[1])
    second = udp(port, shared=True)
    two.sendto(b"stream 2", (LOOP, port))
    print("   new socket on the same port received", received(second))
    print("   socket tied to stream 1 received", received(first))
    for sock in (first, second, one, two):
        sock.close()


def serve(engine, port):
    return subprocess.Popen(
        [engine, "-s", "-B", LOOP, "-p", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )


def dial(port):
    for _ in range(60):
        try:
            return socket.create_connection((LOOP, port), 5)
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("The iPerf3 server did not start.")


def real_server(engine, label, **terms):
    port = free_port()
    proc = serve(engine, port)
    socks = []
    try:
        with dial(port) as control:
            control.sendall(b"a" * 36 + b"\0")
            assert exact(control, 1)[0] == PARAMS
            common = dict(udp=True, omit=0, time=1, num=0, blockcount=0, parallel=1, len=1200)
            common.update(bandwidth=1000000, pacing_timer=1000, client_version="3.22.2")
            write_json(control, {**common, **terms})
            assert exact(control, 1)[0] == STREAMS
            for number in (1, 2):
                socks.append(udp())
                socks[-1].sendto(HELLO, (LOOP, port))
                answer = received(socks[-1])
                print(
                    f"   {label}: stream {number}",
                    "answered" if answer == repr(REPLY) else answer,
                )
    finally:
        proc.kill()
        proc.wait()
        for sock in socks:
            sock.close()


def scripted_server(port, ready, notes):
    """Accept every stream on one UDP socket, so nothing depends on sharing a port."""
    try:
        with socket.socket() as gate, udp(port) as data:
            gate.bind((LOOP, port))
            gate.listen()
            gate.settimeout(15)
            ready.set()
            with gate.accept()[0] as control:
                control.settimeout(10)
                exact(control, 37)
                control.sendall(bytes([PARAMS]))
                terms = read_json(control)
                control.sendall(bytes([STREAMS]))
                wanted = terms["parallel"] * (2 if terms.get("bidirectional") else 1)
                peers = {}
                while len(peers) < wanted:
                    peer = data.recvfrom(2048)[1]
                    if peer not in peers:
                        peers[peer] = [0, 0]
                        data.sendto(REPLY, peer)
                control.sendall(bytes([START, RUNNING]))
                while True:
                    readable = select.select([control, data], [], [], 10)[0]
                    if data in readable:
                        raw, peer = data.recvfrom(2048)
                        peers[peer][0] += len(raw)
                        peers[peer][1] += 1
                    if control in readable and exact(control, 1)[0] == END:
                        break
                control.sendall(bytes([RESULTS]))
                read_json(control)
                streams = [
                    dict(id=i, bytes=size, retransmits=-1, jitter=0, errors=0, omitted_errors=0)
                    | dict(packets=count, omitted_packets=0, start_time=0, end_time=1)
                    for i, (size, count) in zip(STREAM_IDS, peers.values())
                ]
                usage = dict(cpu_util_total=0, cpu_util_user=0, cpu_util_system=0)
                write_json(control, {**usage, "sender_has_retransmits": 0, "streams": streams})
                control.sendall(bytes([SHOW]))
                exact(control, 1)
                notes.append(f"packets per stream {[count for _, count in peers.values()]}")
    except Exception as exc:
        notes.append(f"scripted server stopped: {type(exc).__name__} {exc}")


def client(engine, port, *flags, limit=8):
    begun = time.monotonic()
    command = [engine, "-c", LOOP, "-p", str(port), "-t", "1", *flags]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        return f"HUNG, stopped after {limit} s"
    if done.returncode:
        return "failed: " + (done.stderr.strip() or done.stdout.strip()[-160:])
    return f"finished in {time.monotonic() - begun:.1f} s"


def real_client(engine, label, *flags):
    port, ready, notes = free_port(), threading.Event(), []
    worker = threading.Thread(target=scripted_server, args=(port, ready, notes))
    worker.start()
    ready.wait(5)
    result = client(engine, port, "-u", "-b", "1M", "-l", "1200", *flags, limit=12)
    worker.join(20)
    print(f"   {label}: {result}, {', '.join(notes)}")


def both_real(engine, label, *flags):
    port = free_port()
    proc = serve(engine, port)
    try:
        time.sleep(1)
        result = client(engine, port, "-b", "1M", *flags)
        again = client(engine, port, "-b", "1M", limit=6)
        print(f"   {label}: {result}. Next TCP test on the same server: {again}")
    finally:
        proc.kill()
        proc.wait()


def main():
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("GitHub-hosted runners only.")
    engine = os.path.abspath(sys.argv[1])
    print(
        platform.platform(),
        subprocess.check_output([engine, "--version"], text=True).split("\n")[0],
    )
    small = ("-u", "-l", "1200")
    steps = [
        ("A. Two sockets on one UDP port, without iPerf3", [(plain_sockets,)]),
        (
            "B. Real iPerf3 server, scripted client",
            [
                (real_server, engine, "two streams"),
                (real_server, engine, "both ways"),
            ],
        ),
        (
            "C. Real iPerf3 client, scripted server",
            [
                (real_client, engine, "one stream"),
                (real_client, engine, "two streams", "-P", "2"),
                (real_client, engine, "both ways", "--bidir"),
            ],
        ),
        (
            "D. Real iPerf3 at both ends",
            [
                (both_real, engine, "UDP up, one stream", *small),
                (both_real, engine, "UDP down, one stream", *small, "-R"),
                (both_real, engine, "UDP up, two streams", *small, "-P", "2"),
                (both_real, engine, "UDP down, two streams", *small, "-R", "-P", "2"),
                (both_real, engine, "UDP both ways", *small, "--bidir"),
                (both_real, engine, "TCP both ways, two streams", "--bidir", "-P", "2"),
            ],
        ),
    ]
    extra = {"two streams": dict(parallel=2), "both ways": dict(bidirectional=True)}
    for title, calls in steps:
        print(title)
        for run, *args in calls:
            try:
                run(*args, **(extra[args[1]] if run is real_server else {}))
            except Exception as exc:
                print(f"   could not finish {args[1:]}: {type(exc).__name__} {exc}")


if __name__ == "__main__":
    main()
