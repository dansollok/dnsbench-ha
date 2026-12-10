"""Maintainer tool: check that built-in names have an A record. Opt-in, not in CI.

Sends real queries to the public resolvers given on the command line, slowly
(at most 10 names per second). Run from the `dnsbench` folder:

    uv run python ../tools/check_domains.py [FILE] [--resolver IP ...] [--prune]

A name is rejected when any resolver fails to return a normal, public-looking
A record in two attempts. `--prune` rewrites FILE without the rejected names.
"""

from __future__ import annotations

import argparse
import asyncio
import pathlib
import sys

from dnsbench.analysis import is_success
from dnsbench.wire import WireResult, lookup

DEFAULT_FILE = pathlib.Path(__file__).parent.parent / "dnsbench/src/dnsbench/data/domains.txt"
# Two unfiltered resolvers plus two that filter, so names on common block lists are dropped.
DEFAULT_RESOLVERS = ["1.1.1.1", "8.8.8.8", "9.9.9.9", "94.140.14.14"]
NAMES_PER_SECOND = 10


async def problem(ip: str, name: str) -> str | None:
    res: WireResult | None = None
    for _ in range(2):
        res = await lookup(ip, 53, name, "A", timeout=3.0)
        if is_success("first", res.status) and "possible_block" not in res.flags:
            return None
        await asyncio.sleep(1)
    assert res is not None
    return f"{ip}: {res.status} {' '.join(res.flags)}".strip()


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", nargs="?", type=pathlib.Path, default=DEFAULT_FILE)
    ap.add_argument("--resolver", action="append")
    ap.add_argument("--prune", action="store_true")
    args = ap.parse_args()
    resolvers = args.resolver or DEFAULT_RESOLVERS
    lines = args.file.read_text("utf-8").splitlines()
    names = [ln.split("\t")[0] for ln in lines if ln.strip() and not ln.startswith("#")]
    bad: dict[str, list[str]] = {}

    async def check(name: str) -> None:
        found = await asyncio.gather(*(problem(ip, name) for ip in resolvers))
        if errors := [f for f in found if f]:
            bad[name] = errors

    tasks = []
    for name in names:
        tasks.append(asyncio.create_task(check(name)))
        await asyncio.sleep(1 / NAMES_PER_SECOND)
    await asyncio.gather(*tasks)
    for name in names:
        if name in bad:
            print(f"{name}\t{'; '.join(bad[name])}")
    print(f"{len(names)} names checked on {len(resolvers)} resolvers, {len(bad)} rejected")
    if args.prune and bad:
        keep = [ln for ln in lines if ln.startswith("#") or ln.split("\t")[0] not in bad]
        args.file.write_text("\n".join(keep) + "\n", "utf-8")
    return 1 if bad and not args.prune else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
