"""CSV and JSON export, optionally anonymised.

CSV cells that a spreadsheet could read as a formula (starting with ``=``,
``+``, ``-``, ``@``, tab or carriage return) are prefixed with an apostrophe.
Numbers stay numbers.
"""

from __future__ import annotations

import copy
import csv
import io
import json
from typing import Any

from . import __version__
from .endpoints import PRESET_IPS
from .storage import RESULT_COLUMNS

UNITS = {
    "latency_ms": "milliseconds, monotonic clock, from just before sending to a validated answer",
    "elapsed_ms": "milliseconds spent on the lookup, also for failures",
    "gap_ms": "milliseconds between the end of First and the start of Repeat",
    "ttl": "seconds, TTL of the relevant answer RRset",
    "started_utc": "ISO 8601 UTC wall-clock time when the lookup started",
}

_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(v: Any) -> Any:
    if isinstance(v, str) and v.startswith(_DANGEROUS):
        return "'" + v
    return v


def anonymize(
    detail: dict[str, Any], results: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Hide non-preset endpoint names/addresses, own domain names and the test zone."""
    det = copy.deepcopy(detail)
    res = copy.deepcopy(results)
    cfg = det["config"]
    for i, ep in enumerate(cfg["endpoints"], start=1):
        if ep["ip"] in PRESET_IPS:
            continue
        ep["name"] = f"Endpoint {i}"
        ep["ip"] = f"{ep['scope']}-endpoint-{i}"
        ep["display"] = ep["ip"]
        ep["port"] = 53  # a non-standard port can identify a private setup
        ep["id"] = f"endpoint-{i}"
    custom = set(cfg.get("custom_names") or [])
    mapping = {n: f"custom-name-{k}.invalid" for k, n in enumerate(sorted(custom), start=1)}
    zone = cfg.get("negative_zone")

    def name(n: str) -> str:
        if n in mapping:
            return mapping[n]
        if zone and n.endswith("." + zone):
            return n[: -len(zone)] + "test-zone.invalid"
        return n

    det["names"] = [name(n) for n in det.get("names", [])]
    cfg["custom_names"] = sorted(mapping.values())
    if zone:
        cfg["negative_zone"] = "test-zone.invalid"
    for e in det.get("domain_errors", []):
        e["qname"] = name(e["qname"])
    for r in res:
        r["qname"] = name(r["qname"])
        r["answers"] = []
        r["detail"] = None
    rec = det.get("recommendation") or {}
    for e in rec.get("entries", []):
        e["name"] = cfg["endpoints"][e["server"]]["name"]
    for rr in (det.get("recommendations") or {}).values():
        for e in rr.get("entries", []):
            e["name"] = cfg["endpoints"][e["server"]]["name"]
    det["conclusions"] = ["Conclusions are omitted from anonymised exports."]
    det["anonymized"] = True
    return det, res


def to_json(detail: dict[str, Any], results: list[dict[str, Any]]) -> str:
    doc = {
        "format": "dnsbench-export",
        "format_version": 1,
        "app_version": __version__,
        "units": UNITS,
        "run": detail["run"],
        "config": detail["config"],
        "names": detail["names"],
        "anonymized": bool(detail.get("anonymized")),
        "statistics": detail["stats"],
        "cache_pairs": detail["pairs"],
        "recommendation": detail["recommendation"],
        "conclusions": detail["conclusions"],
        "transport_summary": detail["transport_summary"],
        "results": results,
    }
    return json.dumps(doc, indent=1, ensure_ascii=False)


CSV_COLUMNS = ("run_id", "server_name", "server_address", *RESULT_COLUMNS, "success")


def to_csv(detail: dict[str, Any], results: list[dict[str, Any]]) -> str:
    eps = detail["config"]["endpoints"]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    for r in results:
        ep = eps[r["server"]]
        row: list[Any] = [detail["run"]["id"], ep["name"], ep.get("display") or ep["ip"]]
        for k in RESULT_COLUMNS:
            v = r.get(k)
            if k in ("flags", "answers"):
                v = " ".join(v or [])
            elif k == "fallback":
                v = int(bool(v))
            row.append(v)
        row.append(int(bool(r.get("success"))))
        w.writerow([csv_safe(v) for v in row])
    return buf.getvalue()
