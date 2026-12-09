"""Domain lists: the built-in curated list and user lists.

Normalisation: trim, lower-case, strip a trailing dot, IDNA (UTS-46) encode,
check label (1-63) and name (<= 253) lengths, remove duplicates and report
invalid lines with a reason. No runtime download and no history/log import.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib import resources

import idna

REGIONS = ("dk", "nordic", "global")
MAX_CUSTOM_LINES = 5000
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class DomainError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Domain:
    name: str  # ASCII (A-label) form, no trailing dot
    region: str
    category: str
    source: str  # "builtin" or "custom"


def normalize_name(text: str) -> str:
    t = text.strip().lower().rstrip(".")
    if not t:
        raise DomainError("empty")
    if any(c.isspace() for c in t):
        raise DomainError("contains whitespace")
    if "://" in t or "/" in t:
        raise DomainError("looks like a URL; enter a host name only")
    try:
        ascii_name = idna.encode(t, uts46=True).decode("ascii")
    except idna.IDNAError as exc:
        raise DomainError(f"invalid IDNA name: {exc}") from exc
    if len(ascii_name) > 253:
        raise DomainError("name longer than 253 characters")
    labels = ascii_name.split(".")
    if len(labels) < 2:
        raise DomainError("needs at least two labels (e.g. example.com)")
    for label in labels:
        if not _LABEL.match(label):
            raise DomainError(f"invalid label {label!r}")
    if labels[-1].isdigit():
        raise DomainError("looks like an IP address")
    return ascii_name


@dataclass(slots=True)
class ParseReport:
    domains: list[Domain] = field(default_factory=list)
    duplicates: int = 0
    invalid: list[dict[str, object]] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "count": len(self.domains),
            "duplicates": self.duplicates,
            "invalid": self.invalid,
        }


def parse_custom(text: str) -> ParseReport:
    rep = ParseReport()
    seen: set[str] = set()
    lines = text.splitlines()
    if len(lines) > MAX_CUSTOM_LINES:
        rep.invalid.append({"line": MAX_CUSTOM_LINES + 1, "text": "", "error": "too many lines"})
        lines = lines[:MAX_CUSTOM_LINES]
    for lineno, raw in enumerate(lines, start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            name = normalize_name(line)
        except DomainError as exc:
            rep.invalid.append({"line": lineno, "text": raw.strip()[:120], "error": str(exc)})
            continue
        if name in seen:
            rep.duplicates += 1
            continue
        seen.add(name)
        rep.domains.append(Domain(name, "custom", "custom", "custom"))
    return rep


@cache
def builtin_domains() -> tuple[Domain, ...]:
    text = resources.files("dnsbench.data").joinpath("domains.txt").read_text("utf-8")
    out: list[Domain] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, region, category = line.split("\t")
        if region not in REGIONS:
            raise DomainError(f"bad region in built-in list: {line!r}")
        n = normalize_name(name)
        if n in seen:
            raise DomainError(f"duplicate in built-in list: {n}")
        seen.add(n)
        out.append(Domain(n, region, category, "builtin"))
    return tuple(out)


def select_pool(
    regions: Sequence[str] | None, custom: list[Domain], use_builtin: bool = True
) -> list[Domain]:
    """Built-in names filtered by region, followed by custom names (deduplicated)."""
    pool: list[Domain] = []
    seen: set[str] = set()
    if use_builtin:
        wanted = set(regions or REGIONS)
        for d in builtin_domains():
            if d.region in wanted:
                pool.append(d)
                seen.add(d.name)
    for d in custom:
        if d.name not in seen:
            pool.append(d)
            seen.add(d.name)
    return pool
