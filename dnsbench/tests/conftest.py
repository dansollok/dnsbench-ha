import pytest

from dnsbench.devtools.fakedns import Behavior, FakeDNSServer


@pytest.fixture
async def fake():
    async with FakeDNSServer(default=Behavior()) as srv:
        yield srv
