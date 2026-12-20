"""Keep legacy integration tests from opening their own sockets in a held build."""

import pytest

from flow import safety


@pytest.fixture
def live_io():
    if safety.OFFLINE_NOTICE:
        pytest.skip(safety.OFFLINE_NOTICE)
