"""Planning and scheduling on a virtual clock."""

import itertools
from collections import Counter, defaultdict

import pytest

from dnsbench.plan import (
    DEFAULT_LIMITS,
    MAX_LOOKUPS,
    Limits,
    PlanError,
    build_plan,
    count_lookups,
)
from dnsbench.scheduler import Dispatcher, estimate_seconds, simulate

POOL = [f"name{i}.example" for i in range(300)]


def plan(seed=1, n=50, types=("A",), servers=4, zone=None):
    return build_plan(
        seed=seed,
        pool=POOL,
        name_count=n,
        qtypes=list(types),
        server_count=servers,
        negative_zone=zone,
    )


def test_same_seed_reproduces_plan():
    a, b = plan(seed=42), plan(seed=42)
    assert a.items == b.items and a.names == b.names
    assert a.workload_hash() == b.workload_hash()


def test_other_seed_varies_plan():
    a, b = plan(seed=1), plan(seed=2)
    assert a.names != b.names
    assert a.workload_hash() != b.workload_hash()


def test_names_without_replacement():
    p = plan(n=150)
    assert len(set(p.names)) == 150


def test_every_server_gets_same_questions():
    p = plan(types=("A", "AAAA"), zone="nx.example.org")
    per = defaultdict(list)
    for it in p.items:
        per[it.server].append((it.qname, it.qtype, it.series))
    ref = sorted(per[0])
    for s in range(4):
        assert sorted(per[s]) == ref
    assert Counter(it.series for it in p.items) == {"first": 400, "repeat": 400, "negative": 400}


def test_balanced_rotation():
    p = plan(servers=4, n=40)
    firsts = Counter(order[0] for order in p.rotation)
    assert set(firsts.values()) == {10}
    for order in p.rotation:
        assert sorted(order) == [0, 1, 2, 3]


def test_repeat_depends_on_its_first():
    p = plan(n=5)
    by_seq = {it.seq: it for it in p.items}
    for it in p.items:
        if it.series == "repeat":
            f = by_seq[it.depends_on]
            assert (f.series, f.server, f.qname, f.qtype, f.pair) == (
                "first",
                it.server,
                it.qname,
                it.qtype,
                it.pair,
            )


def test_negative_labels_unique_per_name_and_type_same_for_servers():
    p = plan(n=3, types=("A", "AAAA"), zone="nx.example.org")
    neg = [it for it in p.items if it.series == "negative"]
    labels = {(it.name_index, it.qtype): it.qname for it in neg}
    assert len(set(labels.values())) == 6
    for it in neg:
        assert it.qname == labels[(it.name_index, it.qtype)]
        assert it.qname.endswith(".nx.example.org")


def test_replay_with_fixed_names():
    p = plan(seed=9)
    r = build_plan(seed=9, pool=[], name_count=0, qtypes=["A"], server_count=4, fixed_names=p.names)
    assert r.items == p.items


@pytest.mark.parametrize(
    "kwargs, msg",
    [
        ({"servers": 0}, "at least one"),
        ({"servers": 17}, "at most 16"),
        ({"n": 0}, "at least 1"),
        ({"n": 301}, "only 300"),
        ({"types": ()}, "A and/or AAAA"),
        ({"types": ("MX",)}, "A and/or AAAA"),
    ],
)
def test_plan_validation(kwargs, msg):
    with pytest.raises(PlanError, match=msg):
        plan(**kwargs)


def test_lookup_limit():
    big = [f"n{i}.example" for i in range(700)]
    assert count_lookups(700, 2, 16, True) > MAX_LOOKUPS
    with pytest.raises(PlanError, match="exceeds"):
        build_plan(
            seed=1,
            pool=big,
            name_count=700,
            qtypes=["A", "AAAA"],
            server_count=16,
            negative_zone="nx.example.org",
        )


def _check_limits(events, limits: Limits):
    eps = 1e-9
    starts = sorted(e.start for e in events)
    for a, b in itertools.pairwise(starts):
        assert b - a >= 1 / limits.global_rate - eps
    per = defaultdict(list)
    for e in events:
        per[e.item.server].append(e)
    for evs in per.values():
        evs.sort(key=lambda e: e.start)
        for a, b in itertools.pairwise(evs):
            assert b.start >= a.end - eps, "one active lookup per server"
            assert b.start - a.start >= 1 / limits.per_server_rate - eps
    points = sorted(
        [(e.start, 1) for e in events] + [(e.end, -1) for e in events], key=lambda x: (x[0], x[1])
    )
    active = peak = 0
    for _, d in points:
        active += d
        peak = max(peak, active)
    assert peak <= limits.global_concurrency
    ends = {e.item.seq: e.end for e in events}
    for e in events:
        if e.item.series == "repeat":
            assert e.start >= ends[e.item.depends_on] + limits.repeat_pause_s - eps


def test_standard_example_400_lookups_virtual_clock():
    p = plan(n=50, servers=4)
    assert p.lookup_count == 400 == count_lookups(50, 1, 4, False)
    events = simulate(p.items, 4, DEFAULT_LIMITS, lambda it: 0.02 + 0.01 * it.server)
    assert len(events) == 400
    _check_limits(events, DEFAULT_LIMITS)
    # Per-server rate 2/s bounds a server's 100 lookups to >= 49.5 s.
    assert 49.5 <= max(e.end for e in events) < 75
    assert estimate_seconds(p.items, 4, DEFAULT_LIMITS) == pytest.approx(
        max(e.end for e in simulate(p.items, 4, DEFAULT_LIMITS, lambda it: 0.04))
    )


def test_global_limits_with_many_servers():
    p = plan(n=20, servers=16, types=("A", "AAAA"), zone="nx.example.org")
    events = simulate(p.items, 16, DEFAULT_LIMITS, lambda it: 0.9 if it.server % 3 else 0.05)
    assert len(events) == p.lookup_count
    _check_limits(events, DEFAULT_LIMITS)


def test_dead_server_does_not_block_healthy_ones():
    p = plan(n=30, servers=4)
    limits = DEFAULT_LIMITS
    events = simulate(p.items, 4, limits, lambda it: 2.0 if it.server == 0 else 0.01)
    end = defaultdict(float)
    for e in events:
        end[e.item.server] = max(end[e.item.server], e.end)
    healthy = max(end[s] for s in (1, 2, 3))
    assert healthy < 0.5 * end[0]
    _check_limits(events, limits)


def test_rotation_order_observed_in_dispatch():
    p = plan(n=8, servers=4)
    events = simulate(p.items, 4, DEFAULT_LIMITS, lambda it: 0.001)
    first_events = sorted((e for e in events if e.item.series == "first"), key=lambda e: e.start)
    by_name = defaultdict(list)
    for e in first_events:
        by_name[e.item.name_index].append(e.item.server)
    for i, order in by_name.items():
        assert order == p.rotation[i]


def test_dispatcher_drop_pending_and_wakeup():
    p = plan(n=2, servers=2)
    d = Dispatcher(p.items, 2, DEFAULT_LIMITS)
    it = d.ready(0.0)
    d.start(it, 0.0)
    assert d.ready(0.0) is None  # global spacing
    assert d.next_wakeup(0.0) == pytest.approx(1 / 12)
    d.complete(it, 0.01)
    assert d.first_finished_at(it.seq) == pytest.approx(0.01)
    assert d.first_finished_at(9999) is None
    assert d.drop_pending() == len(p.items) - 1
    assert d.done
