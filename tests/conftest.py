"""Keep legacy integration tests from opening their own sockets in a held build."""

from contextlib import contextmanager

import pytest

from flow import safety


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
