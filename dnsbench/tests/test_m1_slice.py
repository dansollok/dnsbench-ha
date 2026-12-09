"""M1 vertical slice: two local fixtures, real packets, the faster wins, order swaps."""

import asyncio

from dnsbench.devtools.fakedns import Behavior, FakeDNSServer
from dnsbench.stats import median
from dnsbench.wire import lookup

NAMES = [f"host{i}.example.test." for i in range(12)]


async def _medians(delay_a: float, delay_b: float) -> dict[str, float]:
    async with (
        FakeDNSServer(default=Behavior(delay_ms=delay_a)) as a,
        FakeDNSServer(default=Behavior(delay_ms=delay_b)) as b,
    ):
        lat: dict[str, list[float]] = {"a": [], "b": []}
        for i, name in enumerate(NAMES):
            order = [("a", a), ("b", b)] if i % 2 == 0 else [("b", b), ("a", a)]
            for key, srv in order:
                r = await lookup(srv.host, srv.port, name, "A", timeout=2)
                assert r.status == "noerror", r
                assert r.latency_ms is not None
                lat[key].append(r.latency_ms)
        assert [q.qname for q in a.received] == NAMES
        assert [q.qname for q in b.received] == NAMES
        assert all(q.rd for q in a.received)
        return {k: median(v) for k, v in lat.items()}  # type: ignore[misc]


async def test_fast_server_wins_and_order_swaps() -> None:
    m1 = await _medians(5, 40)
    assert m1["a"] < m1["b"]
    m2 = await _medians(40, 5)
    assert m2["b"] < m2["a"]
    # The delays dominate: each median is at least its configured delay.
    assert m1["b"] >= 40 and m2["a"] >= 40
