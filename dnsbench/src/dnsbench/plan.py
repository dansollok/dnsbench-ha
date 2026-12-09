"""Workload planning: a seeded, reproducible list of logical lookups.

Algorithm version 1:

1. ``rng = random.Random(seed)``.
2. Servers: ``perm = rng.sample(range(S), S)``.
3. Names: ``rng.sample(pool, name_count)`` (without replacement); the order of
   the sample is the run order.
4. Rotation: For the i-th name the servers
   are visited in ``perm`` rotated left by ``i % S``, so over S consecutive
   names every server starts first exactly once (balanced rotation).
5. For each name: all First lookups (type by type, servers in rotated order),
   then the Repeat lookups in the same order (each due ``repeat_pause_s`` after
   its own First finished), then Negative lookups if enabled.
6. Negative labels: ``dnsbench-<seed8>-<i>-<type>`` below the user's test zone,
   one label per name and type, identical for all servers.

Every server gets exactly the same questions.
"""

from __future__ import annotations

import hashlib
import json
import random
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field

ALGORITHM_VERSION = 1
SERIES = ("first", "repeat", "negative")
PROFILES = {"quick": 10, "standard": 50, "extended": 150}
MAX_SERVERS = 16
MAX_LOOKUPS = 20_000
QTYPES = ("A", "AAAA")


class PlanError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Limits:
    per_server_rate: float = 2.0  # lookups started per second per server
    global_rate: float = 12.0  # lookups started per second overall
    global_concurrency: int = 8
    per_server_concurrency: int = 1
    timeout_s: float = 2.0
    repeat_pause_s: float = 1.0

    def as_dict(self) -> dict[str, float | int]:
        return {
            "per_server_rate": self.per_server_rate,
            "global_rate": self.global_rate,
            "global_concurrency": self.global_concurrency,
            "per_server_concurrency": self.per_server_concurrency,
            "timeout_s": self.timeout_s,
            "repeat_pause_s": self.repeat_pause_s,
        }


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True, slots=True)
class PlannedLookup:
    seq: int
    server: int  # index into the run's endpoint list
    name_index: int
    qname: str
    qtype: str
    series: str
    pair: int | None = None  # pair id shared by First and Repeat
    depends_on: int | None = None  # seq of the First lookup a Repeat waits for


@dataclass(slots=True)
class Plan:
    seed: int
    names: list[str]
    qtypes: list[str]
    server_count: int
    negative_zone: str | None
    rotation: list[list[int]]
    items: list[PlannedLookup] = field(default_factory=list)

    @property
    def lookup_count(self) -> int:
        return len(self.items)

    def workload_hash(self) -> str:
        blob = json.dumps(
            {
                "v": ALGORITHM_VERSION,
                "names": self.names,
                "qtypes": self.qtypes,
                "negative_zone": self.negative_zone,
                "seed": self.seed,
            },
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


def new_seed() -> int:
    # Fits in a JSON number / JavaScript safe integer.
    return secrets.randbits(52)


def count_lookups(names: int, qtypes: int, servers: int, negative: bool) -> int:
    return names * qtypes * servers * (3 if negative else 2)


def negative_label(seed: int, i: int, qtype: str, zone: str) -> str:
    return f"dnsbench-{seed & 0xFFFFFFFF:08x}-{i}-{qtype.lower()}.{zone}"


def build_plan(
    *,
    seed: int,
    pool: list[str],
    name_count: int,
    qtypes: Sequence[str],
    server_count: int,
    negative_zone: str | None = None,
    fixed_names: Sequence[str] | None = None,
) -> Plan:
    """Build the plan. ``fixed_names`` replays an existing workload exactly."""
    if server_count < 1:
        raise PlanError("select at least one server")
    if server_count > MAX_SERVERS:
        raise PlanError(f"at most {MAX_SERVERS} servers per run")
    if not qtypes or any(t not in QTYPES for t in qtypes) or len(set(qtypes)) != len(qtypes):
        raise PlanError("query types must be A and/or AAAA")
    rng = random.Random(seed)
    # Draw the server permutation first so a replay with fixed names matches.
    perm = rng.sample(range(server_count), server_count)
    if fixed_names is not None:
        names = list(fixed_names)
    else:
        if name_count < 1:
            raise PlanError("name count must be at least 1")
        if name_count > len(pool):
            raise PlanError(f"only {len(pool)} names available, {name_count} requested")
        names = rng.sample(pool, name_count)
    total = count_lookups(len(names), len(qtypes), server_count, negative_zone is not None)
    if total > MAX_LOOKUPS:
        raise PlanError(f"{total} lookups exceeds the limit of {MAX_LOOKUPS}")

    plan = Plan(seed, names, list(qtypes), server_count, negative_zone, rotation=[])
    seq = 0
    for i, name in enumerate(names):
        k = i % server_count
        order = perm[k:] + perm[:k]
        plan.rotation.append(order)
        first_seq: dict[tuple[str, int], int] = {}
        for t in qtypes:
            for s in order:
                pair = len(plan.items)
                first_seq[(t, s)] = seq
                plan.items.append(PlannedLookup(seq, s, i, name, t, "first", pair=pair))
                seq += 1
        for t in qtypes:
            for s in order:
                f = first_seq[(t, s)]
                plan.items.append(
                    PlannedLookup(
                        seq, s, i, name, t, "repeat", pair=plan.items[f].pair, depends_on=f
                    )
                )
                seq += 1
        if negative_zone is not None:
            for t in qtypes:
                label = negative_label(seed, i, t, negative_zone)
                for s in order:
                    plan.items.append(PlannedLookup(seq, s, i, label, t, "negative"))
                    seq += 1
    return plan
