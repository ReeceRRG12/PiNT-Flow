"""No non-local connections. Real server checks require explicit opt-in."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from flow.cli import _path
from flow.engine import Engine, discover
from flow.exchange import load
from flow.server import Server

FLAGS = frozenset({"-s", "-B", "-p", "--version4", "--one-off"})
ENGINE = Engine("/unavailable/iperf3", "fixture", FLAGS)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"port": 0},
        {"port": True},
        {"seconds": 86401},
        {"mode": "forever"},
        {"bind": "example.org"},
        {"bind": "fe80::1"},
        {"bind": "--forceflush"},
        {"max_duration": 5},
        {"max_rate_mbps": 2},
        {"max_duration": -5},
    ],
)
def test_bad_settings(kwargs):
    with pytest.raises(ValueError):
        Server(ENGINE, **kwargs)


def test_safe_preview():
    listener = Server(ENGINE)
    info = listener.status()
    assert info["state"] == "Idle" and not info["running"]
    assert info["addresses"] == ["127.0.0.1"]
    assert info["example"] == "iperf3 -c 127.0.0.1 -p 5201 -t 3 -J"
    listener.stop()
    with pytest.raises(RuntimeError):
        listener.start()
    with pytest.raises(ValueError):
        _path("../../other")


@pytest.fixture
def real(live_io):
    path = os.environ.get("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE to a trusted absolute path for real loopback tests")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return discover(path), sock.getsockname()[1]


def eventually(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_collision_expiry_and_restart(real):
    engine, port = real
    first = Server(engine, port=port, mode="timed", seconds=1)
    first.start()
    try:
        assert first.status()["state"] == "Ready"
        with pytest.raises(RuntimeError):
            Server(engine, port=port).start()
        assert first.status()["running"]
        eventually(lambda: first.status()["state"] == "Expired")
    finally:
        first.stop()
    second = Server(engine, port=port, mode="persistent")
    try:
        second.start()
    finally:
        second.stop()
        second.stop()
    assert second.status()["state"] == "Stopped"


def test_stock_client(real):
    engine, port = real
    listener = Server(
        engine,
        port=port,
        seconds=10,
        max_duration=4 if engine.supports("--server-max-duration") else 0,
        max_rate_mbps=10 if engine.supports("--server-bitrate-limit") else 0,
    )
    try:
        listener.start()
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(
                subprocess.check_output,
                [
                    engine.path,
                    "-c",
                    "127.0.0.1",
                    "-p",
                    str(port),
                    "-t",
                    "1",
                    "-b",
                    "2M",
                    "-J",
                ],
                timeout=6,
            )
            eventually(lambda: listener.status()["client"] == "127.0.0.1")
            assert json.loads(task.result())["end"]["sum_received"]["bytes"] > 0
        eventually(lambda: listener.status()["state"] == "Completed")
    finally:
        listener.stop()
    assert not listener.status()["running"]


@pytest.mark.parametrize("engine", ["FLOW_TEST_ENGINE", "FLOW_TEST_OLDER_ENGINE"])
@pytest.mark.parametrize("options", ["-b 5M", "-P 3", "--bidir", "--bidir -P 2", "-u --bidir"])
def test_reports_from_both_ends_open(live_io, tmp_path, engine, options):
    """Open files as people save them. Debian 12 still ships iPerf3 3.12."""
    path = os.environ.get(engine)
    if not path:
        pytest.skip(f"Set {engine} to a trusted absolute path")
    if os.name == "nt" and "-u" in options:
        pytest.skip("iPerf3 on Windows can only serve one UDP stream at a time")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        place = ["-p", str(sock.getsockname()[1]), "-J"]
    files = {role: tmp_path / f"{role}.json" for role in ("client", "server")}
    with files["server"].open("wb") as sink:
        server = subprocess.Popen([path, "-s", "-1", "-B", "127.0.0.1", *place], stdout=sink)
        try:
            for _ in range(40):
                command = [path, "-c", "127.0.0.1", "-t", "1", *place, *options.split()]
                client = subprocess.run(command, capture_output=True, timeout=10)
                if client.returncode == 0:
                    break
                time.sleep(0.1)
            assert client.returncode == 0, client.stdout[-400:]
            server.wait(5)
        finally:
            server.kill()
            server.wait()
    files["client"].write_bytes(client.stdout)
    for role, file in files.items():
        record = load(file)
        assert record["role"] == role
        directions = ["upload", "download"] if "--bidir" in options else ["upload"]
        assert [s["direction"] for s in record["summaries"]] == directions
        assert all(s["mbps"] > 0 for s in record["summaries"])


@pytest.mark.skipif(os.name != "posix", reason="Headless CLI targets Linux")
@pytest.mark.parametrize("via_signal", [True, False])
def test_cli_status_stop(real, via_signal):
    # Unix sockets on macOS have a 103-byte path limit.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        _cli_check(real, directory, via_signal)


def _cli_check(real, tmp_path, via_signal):
    engine, port = real
    cmd = [sys.executable, "-m", "flow.cli", "--json", "server"]
    env = {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)}
    with subprocess.Popen(
        [
            *cmd,
            "start",
            "--port",
            str(port),
            "--engine",
            engine.path,
            "--mode",
            "timed",
            "--seconds",
            "8",
        ],
        env=env,
        stdout=subprocess.PIPE,
    ) as process:
        try:
            assert json.loads(process.stdout.readline())["state"] == "Idle"
            assert json.loads(process.stdout.readline())["state"] == "Ready"
            status = subprocess.check_output([*cmd, "status"], env=env, timeout=5)
            assert json.loads(status)["port"] == port
            if via_signal:
                process.terminate()
            else:
                stop = subprocess.check_output([*cmd, "stop"], env=env, timeout=5)
                assert json.loads(stop)["state"] == "Stopped"
            assert process.wait(timeout=4) == 0
            assert (
                subprocess.run([*cmd, "status"], env=env, timeout=5, check=False).returncode
                == 3
            )
        finally:
            if process.poll() is None:
                process.terminate()


def test_stop_during_start(real):
    engine, port = real
    listener = Server(engine, port=port, seconds=5)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(listener.start)
        eventually(lambda: listener.status()["running"])
        listener.stop()
        job.result(timeout=5)
    assert listener.status()["state"] == "Stopped"
    assert listener._process.poll() is not None


def test_busy_and_stop(real):
    engine, port = real
    listener = Server(engine, port=port, mode="timed", seconds=10)
    cmd = [engine.path, "-c", "127.0.0.1", "-p", str(port), "-t", "3", "-b", "1M", "-J"]
    try:
        listener.start()
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as client:
            try:
                eventually(lambda: listener.status()["state"] == "Testing")
                result = subprocess.run(cmd, check=False, timeout=5, capture_output=True)
                said = result.stdout.lower() + result.stderr.lower()
                # Windows can drop the server's reason when the server closes the connection.
                assert b"busy" in said or (os.name == "nt" and b"reset by peer" in said), said
                listener.stop()
                client.wait(timeout=4)
            finally:
                if client.poll() is None:
                    client.terminate()
    finally:
        listener.stop()
    assert listener.status()["state"] == "Stopped"
