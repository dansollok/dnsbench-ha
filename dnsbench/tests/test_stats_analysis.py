"""Statistics, qualification and ranking rules."""

import pytest

from dnsbench.analysis import (
    cache_pairs,
    close_threshold,
    conclusions,
    is_success,
    recommend,
    series_flags,
    series_stats,
)
from dnsbench.stats import mean, median, p95, percentile_nearest_rank, summarize


def test_reference_values_1_to_20():
    v = list(range(1, 21))
    assert median(v) == 10.5
    assert p95(v) == 19
    s = summarize(v)
    assert (s.min, s.max, s.mean, s.count, s.p95_low_n) == (1, 20, 10.5, 20, False)


def test_empty_and_small():
    s = summarize([])
    assert s.median is None and s.p95 is None and s.mean is None and s.min is None
    assert not s.p95_low_n
    assert median([3]) == 3 and p95([3]) == 3
    assert summarize([1, 2]).p95_low_n
    assert median([4, 1, 3]) == 3
    assert p95(list(range(1, 101))) == 95
    assert percentile_nearest_rank([5, 1], 0) == 1
    assert mean([0.1, 0.2, 0.3]) == pytest.approx(0.2)


def test_full_precision():
    assert median([1.0004, 1.0006]) == pytest.approx(1.0005, abs=1e-12)


def test_success_semantics():
    assert is_success("first", "noerror") and not is_success("first", "nodata")
    assert is_success("negative", "nxdomain") and not is_success("negative", "noerror")
    assert series_flags("negative", "noerror") == ["unexpected_answer"]
    assert series_flags("negative", "servfail") == ["unexpected_rcode"]
    assert series_flags("negative", "timeout") == []
    assert series_flags("first", "noerror") == []


def R(server, qname, status="noerror", lat=10.0, series="first", qtype="A", **kw):
    d = {
        "server": server,
        "qname": qname,
        "status": status,
        "latency_ms": None if status == "timeout" else lat,
        "series": series,
        "qtype": qtype,
        "pair": kw.pop("pair", None),
        "flags": [],
        "fallback": False,
    }
    d.update(kw)
    return d


def servers(n):
    return [{"name": f"S{i}"} for i in range(n)]


def make(server, n=50, fails=0, lat=10.0, fail_status="timeout"):
    return [
        R(server, f"n{i}", fail_status if i < fails else "noerror", lat + i * 0.01)
        for i in range(n)
    ]


def test_49_of_50_qualifies_48_does_not():
    res = make(0, fails=1) + make(1, fails=2, lat=5)
    rec = recommend(res, servers(2), ["A"], completed=True, profile="standard")
    e0, e1 = rec["entries"]
    assert e0["qualified"] and e0["success_pct"] == 98.0
    assert not e1["qualified"] and "96.0 %" in e1["reasons"][0]
    assert rec["winner"] is None and "Only one" in rec["no_winner_reason"]


def test_common_set_and_ranking():
    res = make(0, lat=20) + make(1, lat=10) + make(2, fails=1, lat=15)
    rec = recommend(res, servers(3), ["A"], completed=True, profile="standard")
    assert rec["common_names"] == 49
    assert rec["ranking"] == [1, 2, 0] and rec["winner"] == 1
    assert rec["entries"][1]["median_common_ms"] < rec["entries"][2]["median_common_ms"]
    # Basis shown separately from all measurements.
    assert rec["entries"][0]["median_all_ms"] != rec["entries"][0]["median_common_ms"]


def test_common_set_too_small():
    a = [R(0, f"a{i}") for i in range(40)]
    b = [R(1, f"b{i}") for i in range(40)]
    rec = recommend(a + b, servers(2), ["A"], completed=True, profile="standard")
    assert rec["common_names"] == 0 and rec["winner"] is None
    assert "Only 0 names" in rec["no_winner_reason"]


def test_tie_uses_p95_then_order():
    a = [R(0, f"n{i}", lat=10.0) for i in range(40)]
    b = [R(1, f"n{i}", lat=10.0) for i in range(40)]
    b[-1]["latency_ms"] = 10.0
    rec = recommend(a + b, servers(2), ["A"], completed=True, profile="standard")
    assert rec["winner"] == 0 and rec["close_race"]
    c = [R(1, f"n{i}", lat=10.0 if i < 39 else 50.0) for i in range(40)]
    rec2 = recommend(a + c, servers(2), ["A"], completed=True, profile="standard")
    assert rec2["ranking"] == [0, 1]


def test_quick_has_no_winner():
    res = make(0, n=10) + make(1, n=10, lat=5)
    rec = recommend(res, servers(2), ["A"], completed=True, profile="quick")
    assert rec["indicative"] and rec["winner"] is None
    assert all(not e["qualified"] for e in rec["entries"])
    text = conclusions(rec, [], [], servers(2), negative_enabled=False)
    assert any("indicative" in t for t in text)


def test_incomplete_run_has_no_winner():
    res = make(0) + make(1, lat=5)
    rec = recommend(res, servers(2), ["A"], completed=False, profile="standard")
    assert rec["winner"] is None and "did not complete" in rec["no_winner_reason"]


def test_close_race_threshold():
    assert close_threshold(10) == 1.0
    assert close_threshold(100) == 5.0
    res = make(0, lat=100) + make(1, lat=104) + make(2, lat=110)
    rec = recommend(res, servers(3), ["A"], completed=True, profile="standard")
    e = {x["server"]: x for x in rec["entries"]}
    assert e[1]["close_to_best"] and not e[2]["close_to_best"] and rec["close_race"]


def test_aaaa_only_ranks_aaaa():
    res = [R(0, f"n{i}", qtype="AAAA") for i in range(30)]
    rec = recommend(res, servers(1), ["AAAA"], completed=True, profile="standard")
    assert rec["qtype"] == "AAAA" and rec["entries"][0]["qualified"]


def test_fast_lossy_server_never_wins():
    lossy = [R(0, f"n{i}", "timeout" if i % 5 == 0 else "noerror", 2.0) for i in range(50)]
    stable = [R(1, f"n{i}", "noerror", 20.0) for i in range(50)]
    third = [R(2, f"n{i}", "noerror", 25.0) for i in range(50)]
    rec = recommend(lossy + stable + third, servers(3), ["A"], completed=True, profile="standard")
    assert rec["winner"] == 1
    text = conclusions(rec, [], [], servers(3), negative_enabled=True)
    assert any("S0 was not ranked. It had the lowest median (2.0 ms)" in t for t in text)


def test_series_stats_counters():
    res = [
        R(0, "a", "noerror", 5.0),
        R(0, "b", "nodata", 6.0),
        R(0, "c", "servfail", 7.0),
        R(0, "d", "timeout"),
        R(0, "e", "network_error", None),
        R(0, "f", "invalid", None),
        R(0, "g", "noerror", 9.0, fallback=True, flags=["possible_block"]),
        R(0, "x", "noerror", 3.0, series="negative", flags=["unexpected_answer"]),
    ]
    st = {
        (s["series"]): s
        for s in series_stats(
            res, {(0, "first", "A"): 8, (0, "negative", "A"): 1, (0, "repeat", "A"): 1}
        )
    }
    f = st["first"]
    assert (f["planned"], f["attempted"], f["usable"], f["responses"]) == (8, 7, 2, 4)
    assert (f["nodata"], f["errors"], f["timeouts"], f["network_errors"], f["invalid"]) == (
        1,
        1,
        1,
        1,
        1,
    )
    assert f["success_pct"] == pytest.approx(200 / 7)
    assert f["median_ms"] == 7.0 and f["fallbacks"] == 1 and f["possible_block"] == 1
    assert st["negative"]["usable"] == 0 and st["negative"]["unexpected"] == 1
    empty = st["repeat"]
    assert empty["attempted"] == 0 and empty["median_ms"] is None
    assert empty["success_pct"] is None


def test_cache_pairs():
    res = [
        R(0, "a", lat=30, pair=1, ttl=300),
        R(0, "a", lat=5, series="repeat", pair=1, gap_ms=1000),
        R(0, "b", "timeout", pair=2, ttl=None),
        R(0, "b", lat=6, series="repeat", pair=2),
        R(0, "c", lat=20, pair=3, ttl=0),
        R(0, "c", lat=4, series="repeat", pair=3),
        R(0, "z", lat=20, series="repeat", pair=99),
    ]
    (p,) = cache_pairs(res)
    assert p["pairs"] == 3 and p["complete_pairs"] == 2 and p["after_failed_first"] == 1
    assert p["median_gain_ms"] == 20.5 and p["ttl_zero"] == 1 and p["median_gap_ms"] == 1000


def test_conclusions_texts():
    res = make(0, lat=20) + make(1, lat=10)
    rec = recommend(res, servers(2), ["A"], completed=True, profile="standard")
    stats = [
        {
            "server": 0,
            "series": "negative",
            "qtype": "A",
            "possible_block": 2,
            "unexpected": 3,
            "fallbacks": 4,
        }
    ]
    pairs = [{"server": 0, "qtype": "A", "complete_pairs": 5, "median_gain_ms": 12.0}]
    text = " ".join(conclusions(rec, stats, pairs, servers(2), negative_enabled=False))
    for frag in (
        "S1 was fastest",
        "10.0 ms behind",
        "look like blocking",
        "unexpected answers",
        "retried over TCP",
        "does not prove",
        "Negative lookups (blue) were off",
    ):
        assert frag in text
