"""Keep legacy integration tests from opening their own sockets in a held build."""

import subprocess
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from flow import process, safety


@pytest.fixture
def lingering():
    """An iPerf3 that outlives every attempt to stop it. Give poll an exit code to end it."""
    helper = Mock(child=object(), stdout="", stderr="", truncated=False, error="")
    helper.poll.return_value = None
    helper.stop.side_effect = subprocess.TimeoutExpired(["iperf3", "-c", "192.0.2.51"], 2)
    yield helper
    helper.poll.return_value = -9
    assert not process.held()


@pytest.fixture
def live_io():
    if safety.OFFLINE_NOTICE:
        pytest.skip(safety.OFFLINE_NOTICE)


@pytest.fixture
def loopback_server(live_io):
    """One server per test. Pytest captures diagnostics for failed cases."""
    from flow.pilot import available_port
    from flow.server import Server

    @contextmanager
    def listen(engine, *, mode="once", seconds=10):
        port = available_port()
        server = Server(engine, port=port, mode=mode, seconds=seconds)
        try:
            server.start()
            yield port
        finally:
            server.stop()
            process = server._process
            if process:
                print(f"Server {port} stdout: {process.stdout[-2048:]}")
                print(f"Server {port} stderr: {process.stderr[-2048:]}")

    return listen
