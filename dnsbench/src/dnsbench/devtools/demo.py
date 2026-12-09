"""Local demo/e2e server with labelled TEST fixtures (never real measurements).

    python -m dnsbench.devtools.demo --port 8765 --data /tmp/dnsbench-demo --fast

Starts deterministic fake DNS servers on 127.0.0.1 and the DNSBench app bound to
127.0.0.1 only. ``--fast`` raises the rate limits so a Standard run takes a few
seconds (test use only; the app itself never accepts these limits).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import uvicorn

from dnsbench.api import create_app
from dnsbench.devtools.fakedns import Behavior, FakeDNSServer, FakeDNSThread
from dnsbench.plan import Limits
from dnsbench.storage import Store

FIXTURES = [
    ("TEST fixture · fast (3 ms)", Behavior(delay_ms=3)),
    ("TEST fixture · steady (12 ms)", Behavior(delay_ms=12)),
    ("TEST fixture · lossy (2 ms, 20 % loss)", Behavior(delay_ms=2, loss_every=5)),
    ("TEST fixture · slow (40 ms)", Behavior(delay_ms=40)),
]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--data", default="data-dev")
    p.add_argument("--fast", action="store_true")
    p.add_argument("--no-seed-settings", action="store_true")
    p.add_argument("--with-dead", action="store_true", help="add a fixture that never answers")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    fixtures = list(FIXTURES)
    if args.with_dead:
        fixtures.append(("TEST fixture · down (no answer)", Behavior(mode="drop")))
    servers = [FakeDNSServer(default=b, negative_zone="nx.dnsbench.test") for _, b in fixtures]
    with FakeDNSThread(servers):
        data = Path(args.data)
        data.mkdir(parents=True, exist_ok=True)
        if not args.no_seed_settings:
            store = Store(data / "dnsbench.sqlite3")
            # Fixture ports change on every start, so refresh the endpoint list.
            current = store.load_settings() or {}
            current["endpoints"] = [
                {"name": name, "ip": s.host, "port": s.port, "enabled": True}
                for (name, _), s in zip(fixtures, servers, strict=True)
            ]
            store.save_settings(current)
            store.close()
        limits = (
            Limits(per_server_rate=100, global_rate=400, timeout_s=0.5, repeat_pause_s=0.05)
            if args.fast
            else Limits()
        )
        app = create_app(data, allowed_clients=["127.0.0.1", "::1"], limits=limits)
        print(json.dumps({"ports": [s.port for s in servers]}), flush=True, file=sys.stderr)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
