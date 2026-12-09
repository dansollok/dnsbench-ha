"""Resource use: Extended run on local fixtures and repeated stops free sockets/tasks."""

import os
import resource
import threading
import time

from dnsbench.config import RunRequest, Settings
from dnsbench.devtools.fakedns import Behavior, FakeDNSServer, FakeDNSThread
from dnsbench.plan import Limits
from dnsbench.service import BenchmarkService
from dnsbench.storage import Store

FAST = Limits(
    per_server_rate=500, global_rate=4000, global_concurrency=8, timeout_s=0.2, repeat_pause_s=0.0
)


def open_fds():
    return len(os.listdir("/proc/self/fd"))


def test_extended_run_and_repeated_stops_release_resources(tmp_path):
    servers = [FakeDNSServer(default=Behavior(delay_ms=d)) for d in (0, 1, 2)]
    servers.append(FakeDNSServer(default=Behavior(mode="drop")))
    with FakeDNSThread(servers):
        store = Store(tmp_path / "r.sqlite3")
        svc = BenchmarkService(store, limits=FAST)
        eps = [{"name": f"f{i}", "ip": s.host, "port": s.port} for i, s in enumerate(servers)]
        svc.save_settings(
            Settings(
                endpoints=eps[:3],
                qtypes=["A", "AAAA"],
                negative_enabled=True,
                negative_zone="nx.example.net",
            )
        )
        fds0, threads0 = open_fds(), threading.active_count()
        t0 = time.time()
        run = svc.start(RunRequest(profile="extended"))
        assert run["lookups"] == 150 * 2 * 3 * 3
        assert svc.wait(300)
        elapsed = time.time() - t0
        det = svc.details(run["id"])
        assert det["run"]["status"] == "completed" and det["run"]["done"] == 2700
        rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        print(f"\nextended: 2700 lookups in {elapsed:.1f}s, peak RSS {rss_mb:.0f} MiB")
        assert rss_mb < 400
        # Stop cycles include a server that never answers (lookups in flight).
        svc.save_settings(Settings(endpoints=eps, qtypes=["A"]))
        for _ in range(5):
            svc.start(RunRequest(profile="standard"))
            time.sleep(0.15)
            svc.stop()
            assert svc.wait(10)
        time.sleep(0.2)
        assert open_fds() <= fds0 + 2, "sockets or files leaked"
        assert threading.active_count() <= threads0, "threads leaked"
        statuses = [r["status"] for r in store.list_runs()]
        assert statuses.count("cancelled") == 5
        store.close()
