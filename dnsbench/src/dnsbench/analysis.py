"""Turn raw lookup results into statistics, a recommendation and conclusions.

Definitions (see docs/methodology.md):

* attempted: lookups that were sent and finished (planned minus not started).
* response: a matching DNS response, any RCODE (SERVFAIL counts).
* success: First/Repeat need NOERROR with relevant data; Negative needs the
  expected NXDOMAIN. NODATA is shown separately.
* usable: successful lookups; only they feed the latency distribution.
* Timeouts never get a latency value (no zeroes).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from .stats import median, summarize

MIN_ATTEMPTS = 30
MIN_SUCCESS_PCT = 98.0
MIN_COMMON = 30
CLOSE_ABS_MS = 1.0
CLOSE_REL = 0.05

Result = Mapping[str, Any]


def is_success(series: str, status: str) -> bool:
    if series == "negative":
        return status == "nxdomain"
    return status == "noerror"


def series_flags(series: str, status: str) -> list[str]:
    """Extra flags that depend on what the series expected."""
    if series != "negative":
        return []
    if status == "noerror":
        return ["unexpected_answer"]  # wildcard or synthesised answer
    if status in {"nodata", "servfail", "refused", "rcode_other"}:
        return ["unexpected_rcode"]
    return []


RESPONSE = {"noerror", "nodata", "nxdomain", "servfail", "refused", "rcode_other"}


def _pct(part: int, whole: int) -> float | None:
    return None if whole == 0 else 100.0 * part / whole


@dataclass(slots=True)
class Counters:
    planned: int = 0
    attempted: int = 0
    usable: int = 0
    responses: int = 0
    errors: int = 0  # responses that are neither success nor NODATA
    nodata: int = 0
    timeouts: int = 0
    network_errors: int = 0
    invalid: int = 0
    fallbacks: int = 0
    possible_block: int = 0
    unexpected: int = 0


def series_stats(
    results: Iterable[Result], planned: Mapping[tuple[int, str, str], int]
) -> list[dict[str, Any]]:
    """Statistics per (server, series, qtype)."""
    buckets: dict[tuple[int, str, str], list[Result]] = defaultdict(list)
    for r in results:
        buckets[(r["server"], r["series"], r["qtype"])].append(r)
    out = []
    for key in sorted(set(planned) | set(buckets)):
        rows = buckets.get(key, [])
        c = Counters(planned=planned.get(key, 0), attempted=len(rows))
        lat: list[float] = []
        for r in rows:
            st = r["status"]
            ok = is_success(r["series"], st)
            if st in RESPONSE:
                c.responses += 1
            if ok:
                c.usable += 1
                if r["latency_ms"] is not None:
                    lat.append(float(r["latency_ms"]))
            elif st == "nodata":
                c.nodata += 1
            elif st in RESPONSE:
                c.errors += 1
            elif st == "timeout":
                c.timeouts += 1
            elif st == "invalid":
                c.invalid += 1
            else:
                c.network_errors += 1
            flags = r.get("flags") or []
            c.fallbacks += bool(r.get("fallback"))
            c.possible_block += "possible_block" in flags
            c.unexpected += any(f in flags for f in ("unexpected_answer", "unexpected_rcode"))
        s = summarize(lat)
        out.append(
            {
                "server": key[0],
                "series": key[1],
                "qtype": key[2],
                **asdict(c),
                "response_pct": _pct(c.responses, c.attempted),
                "success_pct": _pct(c.usable, c.attempted),
                **{f"{k}_ms": v for k, v in s.as_dict().items() if k not in ("count", "p95_low_n")},
                "p95_low_n": s.p95_low_n,
            }
        )
    return out


def cache_pairs(results: Iterable[Result]) -> list[dict[str, Any]]:
    """First/Repeat pairs per (server, qtype): complete pairs and median gain."""
    firsts: dict[tuple[int, str, int], Result] = {}
    repeats: dict[tuple[int, str, int], Result] = {}
    for r in results:
        if r["series"] == "first":
            firsts[(r["server"], r["qtype"], r["pair"])] = r
        elif r["series"] == "repeat":
            repeats[(r["server"], r["qtype"], r["pair"])] = r
    acc: dict[tuple[int, str], dict[str, Any]] = {}
    for key, rep in repeats.items():
        f = firsts.get(key)
        if f is None:
            continue
        a = acc.setdefault(
            (key[0], key[1]),
            {
                "pairs": 0,
                "complete": 0,
                "after_failed_first": 0,
                "diffs": [],
                "gaps": [],
                "ttl_zero": 0,
            },
        )
        a["pairs"] += 1
        f_ok = is_success("first", f["status"])
        r_ok = is_success("repeat", rep["status"])
        if not f_ok:
            a["after_failed_first"] += 1
        if f.get("ttl") == 0:
            a["ttl_zero"] += 1
        if rep.get("gap_ms") is not None:
            a["gaps"].append(float(rep["gap_ms"]))
        if f_ok and r_ok and f["latency_ms"] is not None and rep["latency_ms"] is not None:
            a["complete"] += 1
            a["diffs"].append(float(f["latency_ms"]) - float(rep["latency_ms"]))
    out = []
    for (server, qtype), a in sorted(acc.items()):
        out.append(
            {
                "server": server,
                "qtype": qtype,
                "pairs": a["pairs"],
                "complete_pairs": a["complete"],
                "after_failed_first": a["after_failed_first"],
                "ttl_zero": a["ttl_zero"],
                "median_gain_ms": median(a["diffs"]),
                "median_gap_ms": median(a["gaps"]),
            }
        )
    return out


def close_threshold(best_median: float) -> float:
    return max(CLOSE_ABS_MS, CLOSE_REL * best_median)


def recommend(
    results: Sequence[Result],
    servers: Sequence[Mapping[str, Any]],
    qtypes: Sequence[str],
    *,
    completed: bool,
    profile: str,
    qtype: str | None = None,
    series: str = "first",
) -> dict[str, Any]:
    """Rank endpoints on the First series (A by default).

    Qualification: completed run, >= 30 attempts and >= 98 % success. Qualified
    endpoints are compared on the names they all answered successfully (at
    least 30), by median then p95.
    """
    qt = qtype or ("A" if "A" in qtypes else (qtypes[0] if qtypes else "A"))
    rows = [r for r in results if r["series"] == series and r["qtype"] == qt]
    per: dict[int, list[Result]] = defaultdict(list)
    for r in rows:
        per[r["server"]].append(r)
    entries: list[dict[str, Any]] = []
    for idx, srv in enumerate(servers):
        rs = per.get(idx, [])
        ok = [r for r in rs if is_success(series, r["status"])]
        attempts = len(rs)
        rate = _pct(len(ok), attempts)
        lat_all = [float(r["latency_ms"]) for r in ok if r["latency_ms"] is not None]
        reasons = []
        if attempts < MIN_ATTEMPTS:
            reasons.append(f"only {attempts} attempts (needs {MIN_ATTEMPTS})")
        if rate is None or rate < MIN_SUCCESS_PCT:
            shown = "no" if rate is None else f"{rate:.1f} %"
            reasons.append(
                f"success {shown} ({len(ok)} of {attempts}) is below {MIN_SUCCESS_PCT:.0f} %"
            )
        entries.append(
            {
                "server": idx,
                "name": srv.get("name"),
                "attempts": attempts,
                "successes": len(ok),
                "success_pct": rate,
                "median_all_ms": median(lat_all),
                "p95_all_ms": summarize(lat_all).p95,
                "qualified": not reasons,
                "reasons": reasons,
                "_ok": {
                    r["qname"]: float(r["latency_ms"]) for r in ok if r["latency_ms"] is not None
                },
            }
        )
    qualified = [e for e in entries if e["qualified"]]
    common: set[str] = set()
    if qualified:
        common = set.intersection(*(set(e["_ok"]) for e in qualified))
    for e in entries:
        if e["qualified"]:
            vals = [e["_ok"][n] for n in common]
            s = summarize(vals)
            e["median_common_ms"], e["p95_common_ms"] = s.median, s.p95
        else:
            e["median_common_ms"] = e["p95_common_ms"] = None
    for e in entries:
        del e["_ok"]

    no_winner: str | None = None
    if not completed:
        no_winner = "The run did not complete, so no overall winner is given."
    elif len(qualified) == 0:
        no_winner = "No endpoint met the qualification rules."
    elif len(qualified) == 1:
        no_winner = "Only one endpoint qualified, so there is nothing to compare it with."
    elif len(common) < MIN_COMMON:
        no_winner = (
            f"Only {len(common)} names were answered successfully by every qualified "
            f"endpoint (needs {MIN_COMMON})."
        )
    ranking = sorted(
        (e for e in qualified if e["median_common_ms"] is not None),
        key=lambda e: (e["median_common_ms"], e["p95_common_ms"], e["server"]),
    )
    threshold = None
    if ranking:
        best = ranking[0]["median_common_ms"]
        threshold = close_threshold(best)
        for pos, e in enumerate(ranking, start=1):
            e["rank"] = pos
            e["behind_ms"] = e["median_common_ms"] - best
            e["close_to_best"] = pos > 1 and e["behind_ms"] < threshold
    winner = None if no_winner or not ranking else ranking[0]["server"]
    return {
        "series": series,
        "qtype": qt,
        "profile": profile,
        "indicative": profile == "quick",
        "completed": completed,
        "rules": {
            "min_attempts": MIN_ATTEMPTS,
            "min_success_pct": MIN_SUCCESS_PCT,
            "min_common": MIN_COMMON,
            "close_abs_ms": CLOSE_ABS_MS,
            "close_rel": CLOSE_REL,
        },
        "common_names": len(common),
        "close_threshold_ms": threshold,
        "winner": winner,
        "close_race": bool(winner is not None and len(ranking) > 1 and ranking[1]["close_to_best"]),
        "no_winner_reason": no_winner,
        "ranking": [e["server"] for e in ranking],
        "entries": entries,
    }


def _fmt(v: float | None) -> str:
    return "–" if v is None else f"{v:.1f} ms"


def conclusions(
    rec: Mapping[str, Any],
    stats: Sequence[Mapping[str, Any]],
    pairs: Sequence[Mapping[str, Any]],
    servers: Sequence[Mapping[str, Any]],
    *,
    negative_enabled: bool,
) -> list[str]:
    """Plain-language explanation of the result with concrete numbers."""
    out: list[str] = []
    names = {i: str(s.get("name")) for i, s in enumerate(servers)}
    entries = {e["server"]: e for e in rec["entries"]}
    label = f"First lookup ({rec['qtype']})"
    if rec["indicative"]:
        out.append("Quick runs are indicative only: too few names for a recommendation.")
    if rec["winner"] is not None:
        w = entries[rec["winner"]]
        line = (
            f"{names[rec['winner']]} was fastest on the {rec['common_names']} names every "
            f"qualified endpoint answered: median {_fmt(w['median_common_ms'])}, "
            f"p95 {_fmt(w['p95_common_ms'])} ({label})."
        )
        out.append(line)
        for sid in rec["ranking"][1:]:
            e = entries[sid]
            tag = (
                " – a close race (practical threshold, not a significance test)"
                if e["close_to_best"]
                else ""
            )
            out.append(
                f"{names[sid]}: median {_fmt(e['median_common_ms'])}, "
                f"{e['behind_ms']:.1f} ms behind{tag}."
            )
    elif rec["no_winner_reason"]:
        out.append(rec["no_winner_reason"])
    fastest_all = sorted(
        (e for e in rec["entries"] if e["median_all_ms"] is not None),
        key=lambda e: e["median_all_ms"],
    )
    for e in rec["entries"]:
        if not e["qualified"]:
            why = "; ".join(e["reasons"])
            extra = ""
            if fastest_all and fastest_all[0] is e and len(fastest_all) > 1:
                extra = f" It had the lowest median ({_fmt(e['median_all_ms'])}) but"
                out.append(f"{names[e['server']]} was not ranked.{extra} {why}.")
                continue
            out.append(f"{names[e['server']]} was not ranked: {why}.")
    for p in pairs:
        if p["qtype"] == rec["qtype"] and p["complete_pairs"]:
            gain = p["median_gain_ms"] or 0.0
            who = names[p["server"]]
            basis = f"median of {p['complete_pairs']} complete pairs"
            if abs(gain) < 0.5:
                out.append(
                    f"{who}: Repeat was about as fast as First ({basis}, difference "
                    f"{gain:+.2f} ms), so no clear cache effect."
                )
            elif gain > 0:
                out.append(
                    f"{who}: Repeat was {_fmt(gain)} faster than First ({basis}). This suggests "
                    "caching but does not prove a cache hit."
                )
            else:
                out.append(f"{who}: Repeat was {_fmt(-gain)} slower than First ({basis}).")
    for st in stats:
        if st["possible_block"]:
            out.append(
                f"{names[st['server']]} returned {st['possible_block']} answers that look like "
                f"blocking (0.0.0.0, ::, or loopback) in {st['series']} {st['qtype']}."
            )
        if st["series"] == "negative" and st["unexpected"]:
            out.append(
                f"{names[st['server']]} gave {st['unexpected']} unexpected answers for "
                "non-existent names (wildcard, synthesised answer or unexpected RCODE)."
            )
        if st["fallbacks"]:
            out.append(
                f"{names[st['server']]}: {st['fallbacks']} lookups were truncated and "
                f"retried over TCP ({st['series']} {st['qtype']})."
            )
    if not negative_enabled:
        out.append(
            "Negative lookups (blue) were off. They need a test zone you control, so DNSBench "
            "never invents names under other people's domains."
        )
    return out


HIST_BINS = 12


def histograms(results: Iterable[Result], series: str = "first") -> list[dict[str, Any]]:
    """Latency histograms of successful lookups, one shared axis per query type.

    The upper edge is 1.25 x the largest per-endpoint p95 (at least 1 ms); slower
    values are counted in the last bin and flagged as overflow.
    """
    per: dict[tuple[int, str], list[float]] = defaultdict(list)
    for r in results:
        if (
            r["series"] == series
            and is_success(series, r["status"])
            and r["latency_ms"] is not None
        ):
            per[(r["server"], r["qtype"])].append(float(r["latency_ms"]))
    upper: dict[str, float] = {}
    for (_, qt), vals in per.items():
        p = summarize(vals).p95 or 0.0
        upper[qt] = max(upper.get(qt, 1.0), p * 1.25)
    out = []
    for (server, qt), vals in sorted(per.items()):
        top = upper[qt]
        counts = [0] * HIST_BINS
        overflow = 0
        for v in vals:
            k = int(v / top * HIST_BINS)
            if k >= HIST_BINS:
                overflow += 1 if v > top else 0
                k = HIST_BINS - 1
            counts[k] += 1
        out.append(
            {
                "server": server,
                "qtype": qt,
                "series": series,
                "upper_ms": top,
                "counts": counts,
                "overflow": overflow,
                "total": len(vals),
            }
        )
    return out
