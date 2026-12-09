"""Opt-in smoke test against public resolvers (DNSBENCH_PUBLIC_DNS=1, a few lookups).

No winner is expected; it only shows that real packets work from this host.
"""

import os

import pytest

from dnsbench.wire import RESPONSE_STATUSES, lookup

pytestmark = pytest.mark.public


@pytest.mark.skipif(
    os.environ.get("DNSBENCH_PUBLIC_DNS") != "1",
    reason="set DNSBENCH_PUBLIC_DNS=1 to query public resolvers",
)
@pytest.mark.parametrize("ip", ["1.1.1.1", "9.9.9.9", "8.8.8.8"])
async def test_public_resolver_answers(ip):
    r = await lookup(ip, 53, "example.com", "A", timeout=2.0)
    assert r.status in RESPONSE_STATUSES | {"timeout"}
    if r.status == "noerror":
        assert r.latency_ms is not None and r.record_count >= 1
