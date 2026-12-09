"""The benchmark service: one process owns the queue and at most one active run.

The run executes in its own thread with its own asyncio loop, so HTTP handling
never delays packet timestamps. Results go to SQLite through a single writer
thread in batches. Stop is idempotent: once confirmed, no new lookup starts;
in-flight lookups are cancelled (sockets closed) and finished results kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import socket
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import __version__
from .analysis import (
    cache_pairs,
    conclusions,
    histograms,
    is_success,
    recommend,
    series_flags,
    series_stats,
)
from .config import RunRequest, Settings
from .domains import parse_custom, select_pool
from .endpoints import PRESET_IPS, classify, endpoint_from_dict, format_address
from .plan import (
    ALGORITHM_VERSION,
    DEFAULT_LIMITS,
    MAX_SERVERS,
    PROFILES,
    Limits,
    Plan,
    PlanError,
    PlannedLookup,
    build_plan,
    new_seed,
)
from .scheduler import Dispatcher, estimate_seconds
from .storage import ACTIVE_STATUSES, StorageError, Store
from .wire import lookup

log = logging.getLogger("dnsbench")

FLUSH_INTERVAL_S = 0.5


class ServiceError(Exception):
    status_code = 400

    def __init__(self, message: str, code: str = "bad_request", **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra


class Conflict(ServiceError):
    status_code = 409


class NotFound(ServiceError):
    status_code = 404


@dataclass
class Prepared:
    plan: Plan
    config: dict[str, Any]
    endpoints: list[dict[str, Any]]
    warnings: list[str]
    estimate_s: float


@dataclass
class ActiveRun:
    id: str
    prepared: Prepared
    planned_map: dict[tuple[int, str, str], int]
    started_mono: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)
    results: list[dict[str, Any]] = field(default_factory=list)
    stop_event: threading.Event = field(default_factory=threading.Event)
    stop_reason: str = "cancelled"
    loop: asyncio.AbstractEventLoop | None = None
    dispatcher: Dispatcher | None = None
    wake: asyncio.Event | None = None
    stopping: bool = False
    thread: threading.Thread | None = None
    status: str = "queued"
    finished: threading.Event = field(default_factory=threading.Event)


def planned_counts(cfg: dict[str, Any]) -> dict[tuple[int, str, str], int]:
    n = len(cfg["names"])
    out: dict[tuple[int, str, str], int] = {}
    for s in range(len(cfg["endpoints"])):
        for t in cfg["qtypes"]:
            out[(s, "first", t)] = n
            out[(s, "repeat", t)] = n
            if cfg.get("negative_zone"):
                out[(s, "negative", t)] = n
    return out


def source_address(ip: str, port: int) -> str | None:
    """Local source address the kernel would use (no packet is sent)."""
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_DGRAM)
    try:
        s.connect((ip, port))
        return str(s.getsockname()[0])
    except OSError:
        return None
    finally:
        s.close()


class BenchmarkService:
    def __init__(self, store: Store, *, limits: Limits = DEFAULT_LIMITS) -> None:
        self.store = store
        self.limits = limits
        self._lock = threading.Lock()
        self._active: ActiveRun | None = None
        self.interrupted_on_start = store.mark_interrupted()
        if self.interrupted_on_start:
            log.warning(
                "marked %d unfinished run(s) as interrupted", len(self.interrupted_on_start)
            )

    # Settings -----------------------------------------------------------
    def settings(self) -> Settings:
        raw = self.store.load_settings()
        if raw is None:
            return Settings()
        try:
            return Settings.model_validate(raw)
        except ValueError:
            log.exception("stored settings invalid; using defaults")
            return Settings()

    def save_settings(self, s: Settings) -> Settings:
        self.store.save_settings(s.model_dump())
        return s

    # Preparation --------------------------------------------------------
    def prepare(self, req: RunRequest, *, replay_of: dict[str, Any] | None = None) -> Prepared:
        warnings: list[str] = []
        if replay_of is not None:
            cfg0 = replay_of["config"]
            eps = cfg0["endpoints"]
            plan = build_plan(
                seed=cfg0["seed"],
                pool=[],
                name_count=0,
                qtypes=cfg0["qtypes"],
                server_count=len(eps),
                negative_zone=cfg0.get("negative_zone"),
                fixed_names=cfg0["names"],
            )
            config = dict(cfg0)
            config.update(
                replay_of=replay_of["id"], app_version=__version__, limits=self.limits.as_dict()
            )
            warnings.append(
                "Replay uses the same names, order and seed. Caches and network conditions "
                "may have changed since the original run."
            )
            if cfg0.get("negative_zone"):
                warnings.append(
                    "Negative lookups reuse the same labels, so resolvers may now answer them "
                    "from their negative cache."
                )
            warnings.extend(self._endpoint_warnings(eps))
            est = estimate_seconds(plan.items, len(eps), self.limits)
            return Prepared(plan, config, eps, warnings, est)

        s = self.settings()
        profile = req.profile or s.profile
        all_eps = [endpoint_from_dict(e) for e in s.endpoints]
        if req.endpoint_ids is not None:
            wanted = set(req.endpoint_ids)
            chosen = [e for e in all_eps if e.id in wanted]
        else:
            chosen = [e for e in all_eps if e.enabled]
        if not chosen:
            raise ServiceError("Add or enable at least one DNS server.", "no_servers")
        if len(chosen) > MAX_SERVERS:
            raise ServiceError(f"At most {MAX_SERVERS} servers per run.", "too_many_servers")
        eps = [
            {
                "id": e.id,
                "name": e.name,
                "ip": e.ip,
                "port": e.port,
                "preset": e.preset,
                "scope": classify(e.ip),
                "display": e.display,
            }
            for e in chosen
        ]
        custom = parse_custom(s.custom_domains).domains if s.use_custom else []
        pool = select_pool(s.regions, custom, use_builtin=s.use_builtin)
        if not pool:
            raise ServiceError("The domain list is empty. Choose regions or add names.", "no_names")
        size = req.name_count or PROFILES[profile]
        if size > len(pool):
            if not req.accept_smaller:
                raise ServiceError(
                    f"The {profile} profile needs {size} names but only {len(pool)} are "
                    "available. Run a smaller test or add names.",
                    "pool_too_small",
                    available=len(pool),
                    requested=size,
                )
            size = len(pool)
        custom_names = {d.name for d in custom}
        public_eps = [e for e in eps if e["scope"] == "public"]
        if custom_names & {d.name for d in pool} and public_eps and not req.consent_custom_public:
            raise ServiceError(
                "Your own domain names would be sent to public resolvers: "
                + ", ".join(e["name"] for e in public_eps)
                + ". Confirm this explicitly to continue.",
                "consent_required",
                endpoints=[e["display"] for e in public_eps],
            )
        zone = s.negative_zone if s.negative_enabled else None
        if s.negative_enabled and not zone:
            raise ServiceError("Negative lookups need a test zone you control.", "no_zone")
        seed = req.seed if req.seed is not None else new_seed()
        try:
            plan = build_plan(
                seed=seed,
                pool=[d.name for d in pool],
                name_count=size,
                qtypes=s.qtypes,
                server_count=len(eps),
                negative_zone=zone,
            )
        except PlanError as exc:
            raise ServiceError(str(exc), "plan") from exc
        warnings.extend(self._endpoint_warnings(eps))
        if profile == "quick" or size < 30:
            warnings.append("Small runs are indicative only; no overall winner is given.")
        if "AAAA" in s.qtypes:
            warnings.append(
                "AAAA lookups are sent over the endpoint's own address family; names without "
                "IPv6 answer NODATA, which is shown separately."
            )
        if zone:
            warnings.append(
                f"Negative lookups use unique labels under {zone}. Make sure the zone has no "
                "wildcard records."
            )
        config = {
            "snapshot_version": 1,
            "app_version": __version__,
            "algorithm_version": ALGORITHM_VERSION,
            "seed": seed,
            "profile": profile,
            "name_count": size,
            "qtypes": list(s.qtypes),
            "transport": s.transport,
            "negative_zone": zone,
            "limits": self.limits.as_dict(),
            "endpoints": eps,
            "regions": list(s.regions),
            "use_builtin": s.use_builtin,
            "use_custom": s.use_custom,
            "names": plan.names,
            "custom_names": sorted(custom_names & set(plan.names)),
            "consent_custom_public": bool(req.consent_custom_public),
            "replay_of": None,
        }
        est = estimate_seconds(plan.items, len(eps), self.limits)
        return Prepared(plan, config, eps, warnings, est)

    @staticmethod
    def _endpoint_warnings(eps: list[dict[str, Any]]) -> list[str]:
        out = []
        for e in eps:
            if e["scope"] == "public" and e["ip"] not in PRESET_IPS:
                out.append(
                    f"{e['name']} ({e['display']}) is an external resolver you added yourself; "
                    "it will receive every test name."
                )
            if e["scope"] == "loopback":
                out.append(
                    f"{e['name']} ({e['display']}) is a loopback address. Inside the app it "
                    "points to the app container itself, not to the Home Assistant host."
                )
        return out

    def preview(self, req: RunRequest) -> dict[str, Any]:
        p = self.prepare(req)
        cfg = p.config
        n_custom = len(cfg["custom_names"])
        return {
            "profile": cfg["profile"],
            "name_count": cfg["name_count"],
            "qtypes": cfg["qtypes"],
            "transport": cfg["transport"],
            "negative_zone": cfg["negative_zone"],
            "lookups": p.plan.lookup_count,
            "estimate_s": round(p.estimate_s, 1),
            "destinations": [
                {
                    "name": e["name"],
                    "address": e["display"],
                    "scope": e["scope"],
                    "preset": e["preset"],
                    "source": source_address(e["ip"], e["port"]),
                }
                for e in p.endpoints
            ],
            "custom_names_in_sample": n_custom,
            "warnings": p.warnings,
            "limits": cfg["limits"],
        }

    # Running ------------------------------------------------------------
    def start(self, req: RunRequest) -> dict[str, Any]:
        with self._lock:
            if self._active is not None:
                raise Conflict("A run is already active.", "active", run_id=self._active.id)
            prepared = self.prepare(req)
            return self._launch(prepared)

    def replay(self, run_id: str, *, consent_custom_public: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._active is not None:
                raise Conflict("A run is already active.", "active", run_id=self._active.id)
            orig = self.store.get_run(run_id)
            if orig is None:
                raise NotFound("Run not found.", "not_found")
            cfg = orig["config"]
            public = [e for e in cfg["endpoints"] if e.get("scope") == "public"]
            if cfg.get("custom_names") and public and not consent_custom_public:
                raise ServiceError(
                    "This replay sends your own domain names to public resolvers again: "
                    + ", ".join(e["name"] for e in public)
                    + ". Confirm this explicitly to continue.",
                    "consent_required",
                    endpoints=[e["display"] for e in public],
                )
            prepared = self.prepare(RunRequest(), replay_of=orig)
            return self._launch(prepared)

    def _launch(self, p: Prepared) -> dict[str, Any]:
        run_id = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        try:
            self.store.create_run(
                run_id,
                profile=p.config["profile"],
                seed=p.plan.seed,
                algorithm_version=ALGORITHM_VERSION,
                workload_hash=p.plan.workload_hash(),
                config=p.config,
                planned=p.plan.lookup_count,
                replay_of=p.config.get("replay_of"),
            )
        except StorageError as exc:
            raise Conflict(str(exc), "active") from exc
        ar = ActiveRun(run_id, p, planned_counts(p.config))
        ar.thread = threading.Thread(
            target=self._thread_main, args=(ar,), name=f"run-{run_id}", daemon=True
        )
        self._active = ar
        ar.thread.start()
        log.info(
            "run %s started: %d lookups, %d servers", run_id, p.plan.lookup_count, len(p.endpoints)
        )
        return {
            "id": run_id,
            "status": "queued",
            "lookups": p.plan.lookup_count,
            "estimate_s": round(p.estimate_s, 1),
            "warnings": p.warnings,
        }

    def _thread_main(self, ar: ActiveRun) -> None:
        final = "failed"
        error: str | None = None
        try:
            final = asyncio.run(self._execute(ar))
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("run %s failed", ar.id)
            error = f"{type(exc).__name__}: {exc}"
        try:
            self._finish(ar, final, error)
        except Exception:  # pragma: no cover - defensive
            log.exception("could not finalise run %s", ar.id)
        finally:
            with self._lock:
                if self._active is ar:
                    self._active = None
            ar.finished.set()

    async def _execute(self, ar: ActiveRun) -> str:
        loop = asyncio.get_running_loop()
        ar.loop = loop
        ar.wake = asyncio.Event()
        p = ar.prepared
        d = Dispatcher(p.plan.items, len(p.endpoints), self.limits)
        ar.dispatcher = d
        if ar.stop_event.is_set():
            return ar.stop_reason
        ar.status = "running"
        self.store.set_status(ar.id, "running")
        writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"db-{ar.id}")
        writes: list[Future[None]] = []
        pending_rows: list[dict[str, Any]] = []
        tasks: set[asyncio.Task[None]] = set()
        base = time.monotonic()
        transport = str(p.config["transport"])
        timeout = float(self.limits.timeout_s)

        def now() -> float:
            return time.monotonic() - base

        async def one(it: PlannedLookup, start_rel: float) -> None:
            ep = p.endpoints[it.server]
            gap_ms = None
            if it.depends_on is not None:
                fin = d.first_finished_at(it.depends_on)
                gap_ms = None if fin is None else (start_rel - fin) * 1000
            started_utc = (
                datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            )
            res = await lookup(
                ep["ip"], int(ep["port"]), it.qname, it.qtype, timeout=timeout, transport=transport
            )
            d.complete(it, now())
            row = {
                "seq": it.seq,
                "server": it.server,
                "name_index": it.name_index,
                "qname": it.qname,
                "qtype": it.qtype,
                "series": it.series,
                "pair": it.pair,
                "started_utc": started_utc,
                "latency_ms": res.latency_ms,
                "elapsed_ms": res.elapsed_ms,
                "status": res.status,
                "rcode": res.rcode,
                "ttl": res.ttl,
                "record_count": res.record_count,
                "transport": res.transport,
                "fallback": res.fallback,
                "packets_sent": res.packets_sent,
                "invalid_packets": res.invalid_packets,
                "gap_ms": gap_ms,
                "flags": res.flags + series_flags(it.series, res.status),
                "detail": res.detail,
                "answers": res.answers,
                "success": is_success(it.series, res.status),
            }
            with ar.lock:
                ar.results.append(row)
            pending_rows.append(row)
            assert ar.wake is not None
            ar.wake.set()

        def flush() -> None:
            if pending_rows:
                batch = list(pending_rows)
                pending_rows.clear()
                writes.append(writer.submit(self.store.add_results, ar.id, batch))

        last_flush = time.monotonic()
        finished_all = False
        try:
            while True:
                if ar.stopping or ar.stop_event.is_set():
                    break
                t = now()
                while (it := d.ready(t)) is not None:
                    d.start(it, t)
                    task = asyncio.create_task(one(it, t))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                if d.done:
                    finished_all = True
                    break
                if time.monotonic() - last_flush >= FLUSH_INTERVAL_S:
                    flush()
                    last_flush = time.monotonic()
                w = d.next_wakeup(t)
                wait = FLUSH_INTERVAL_S if w is None else min(max(w - now(), 0.0), FLUSH_INTERVAL_S)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ar.wake.wait(), wait)
                ar.wake.clear()
        finally:
            d.drop_pending()
            for task in list(tasks):
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            flush()
            for f in writes:
                await asyncio.wrap_future(f)
            writer.shutdown(wait=True)
        if finished_all:
            return "completed"
        return ar.stop_reason

    def _finish(self, ar: ActiveRun, final: str, error: str | None) -> None:
        cfg = ar.prepared.config
        with ar.lock:
            results = list(ar.results)
        summary = None
        try:
            rec = recommend(
                results,
                cfg["endpoints"],
                cfg["qtypes"],
                completed=final == "completed",
                profile=cfg["profile"],
            )
            winner = rec["winner"]
            summary = {
                "winner": winner,
                "winner_name": None if winner is None else cfg["endpoints"][winner]["name"],
                "no_winner_reason": rec["no_winner_reason"],
                "close_race": rec["close_race"],
            }
        except Exception:  # pragma: no cover - defensive
            log.exception("analysis failed for %s", ar.id)
        if final == "failed" and error is None:
            error = "run failed"
        if final == "interrupted":
            error = error or "app stopped during the run"
        self.store.set_status(
            ar.id, final, error=error, summary=summary, done=self.store.count_results(ar.id)
        )
        ar.status = final
        removed = self.store.prune(self.settings().retention)
        if removed:
            log.info("retention removed %d old run(s)", len(removed))
        log.info("run %s finished: %s (%d results)", ar.id, final, len(results))

    def stop(self, run_id: str | None = None, *, reason: str = "cancelled") -> dict[str, Any]:
        """Idempotent stop. Returns once no new lookup can start."""
        with self._lock:
            ar = self._active
        if ar is None or (run_id is not None and ar.id != run_id):
            if run_id is not None:
                run = self.store.get_run(run_id)
                if run is None:
                    raise NotFound("Run not found.", "not_found")
                return {"id": run_id, "status": run["status"]}
            return {"id": None, "status": "idle"}
        ar.stop_reason = reason
        ar.stop_event.set()
        loop = ar.loop
        if loop is not None and not ar.finished.is_set():

            async def confirm() -> None:
                ar.stopping = True
                if ar.dispatcher is not None:
                    ar.dispatcher.drop_pending()
                if ar.wake is not None:
                    ar.wake.set()

            with contextlib.suppress(RuntimeError, TimeoutError):
                asyncio.run_coroutine_threadsafe(confirm(), loop).result(timeout=5)
        if not ar.finished.is_set():
            self.store.set_status_if(ar.id, "cancelling", ("queued", "running"))
            ar.status = "cancelling" if ar.status in ("queued", "running") else ar.status
        run = self.store.get_run(ar.id)
        return {"id": ar.id, "status": run["status"] if run else ar.status}

    def wait(self, timeout: float = 30.0) -> bool:
        with self._lock:
            ar = self._active
        return True if ar is None else ar.finished.wait(timeout)

    def shutdown(self, timeout: float = 8.0) -> None:
        with self._lock:
            ar = self._active
        if ar is None:
            return
        self.stop(ar.id, reason="interrupted")
        ar.finished.wait(timeout)

    # Reading ------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        with self._lock:
            ar = self._active
        if ar is None:
            last = self.store.list_runs(1)
            return {"active": False, "run": last[0] if last else None}
        with ar.lock:
            rows = list(ar.results)
        p = ar.prepared
        planned = p.plan.lookup_count
        done = len(rows)
        elapsed = time.monotonic() - ar.started_mono
        remaining = max(p.estimate_s - elapsed, 0.0)
        if done >= max(10, planned // 10):
            remaining = elapsed / done * (planned - done)
        stats = series_stats(rows, ar.planned_map)
        return {
            "active": True,
            "run": {
                "id": ar.id,
                "status": ar.status,
                "profile": p.config["profile"],
                "qtypes": p.config["qtypes"],
                "negative_zone": p.config["negative_zone"],
                "replay_of": p.config.get("replay_of"),
            },
            "progress": {
                "done": done,
                "planned": planned,
                "pct": 100.0 * done / planned if planned else 100.0,
                "elapsed_s": round(elapsed, 1),
                "remaining_s": round(remaining, 1),
            },
            "endpoints": p.endpoints,
            "stats": stats,
        }

    def details(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:
            raise NotFound("Run not found.", "not_found")
        cfg = run["config"]
        with self._lock:
            ar = self._active if self._active and self._active.id == run_id else None
        if ar is not None:
            with ar.lock:
                results = list(ar.results)
        else:
            results = self.store.results(run_id)
        for r in results:
            r.setdefault("success", is_success(r["series"], r["status"]))
        servers = cfg["endpoints"]
        stats = series_stats(results, planned_counts(cfg))
        pairs = cache_pairs(results)
        completed = run["status"] == "completed"
        recs = {
            t: recommend(
                results,
                servers,
                cfg["qtypes"],
                completed=completed,
                profile=cfg["profile"],
                qtype=t,
            )
            for t in cfg["qtypes"]
        }
        default_t = "A" if "A" in cfg["qtypes"] else cfg["qtypes"][0]
        concl = conclusions(
            recs[default_t], stats, pairs, servers, negative_enabled=bool(cfg.get("negative_zone"))
        )
        progress_pct = (
            100.0
            if run["status"] == "completed"
            else (100.0 * len(results) / run["planned"] if run["planned"] else 100.0)
        )
        return {
            "run": {k: v for k, v in run.items() if k != "config"},
            "config": {k: v for k, v in cfg.items() if k != "names"},
            "names": cfg["names"],
            "progress_pct": progress_pct,
            "stats": stats,
            "pairs": pairs,
            "recommendation": recs[default_t],
            "recommendations": recs,
            "conclusions": concl,
            "domain_errors": domain_errors(results, len(servers)),
            "domain_errors_all_failed": all_failed(results),
            "histograms": histograms(results),
            "transport_summary": transport_summary(results),
        }

    def compare(self, a: str, b: str) -> dict[str, Any]:
        ra, rb = self.store.get_run(a), self.store.get_run(b)
        if ra is None or rb is None:
            raise NotFound("Run not found.", "not_found")
        warnings = []
        if ra["workload_hash"] != rb["workload_hash"]:
            warnings.append("Different workloads (names, order, seed or types); compare with care.")
        ca, cb = ra["config"], rb["config"]
        if ca["transport"] != cb["transport"]:
            warnings.append(f"Different transport: {ca['transport']} vs {cb['transport']}.")
        if ca["qtypes"] != cb["qtypes"]:
            warnings.append("Different query types.")
        if ca.get("negative_zone") != cb.get("negative_zone"):
            warnings.append("Different negative test settings.")
        da, db = self.details(a), self.details(b)

        def medians(det: dict[str, Any]) -> dict[str, dict[str, Any]]:
            eps = det["config"]["endpoints"]
            out: dict[str, dict[str, Any]] = {}
            for st in det["stats"]:
                key = format_address(eps[st["server"]]["ip"], eps[st["server"]]["port"])
                e = out.setdefault(key, {"name": eps[st["server"]]["name"]})
                e[f"{st['series']}_{st['qtype']}"] = {
                    "median_ms": st["median_ms"],
                    "p95_ms": st["p95_ms"],
                    "success_pct": st["success_pct"],
                }
            return out

        ma, mb = medians(da), medians(db)
        rows = []
        for key in list(dict.fromkeys([*ma, *mb])):
            rows.append(
                {
                    "address": key,
                    "name": (ma.get(key) or mb.get(key) or {}).get("name"),
                    "a": ma.get(key),
                    "b": mb.get(key),
                }
            )
        return {
            "a": {k: v for k, v in ra.items() if k != "config"},
            "b": {k: v for k, v in rb.items() if k != "config"},
            "warnings": warnings,
            "rows": rows,
        }

    def is_active(self) -> bool:
        with self._lock:
            return self._active is not None and self._active.status in ACTIVE_STATUSES


def all_failed(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """(server, series, qtype) groups in which every lookup failed."""
    ok: dict[tuple[int, str, str], int] = defaultdict(int)
    for r in results:
        ok[(r["server"], r["series"], r["qtype"])] += is_success(r["series"], r["status"])
    return [
        {"server": k[0], "series": k[1], "qtype": k[2]} for k, v in sorted(ok.items()) if v == 0
    ]


def domain_errors(results: list[dict[str, Any]], n_servers: int) -> list[dict[str, Any]]:
    """Names where at least one endpoint failed, with each endpoint's status.

    Endpoints that failed every lookup of a series are left out (they say
    nothing about individual names) and reported by :func:`all_failed`.
    """
    dead = {(d["server"], d["series"], d["qtype"]) for d in all_failed(results)}
    by: dict[tuple[str, str, str], dict[int, str]] = defaultdict(dict)
    for r in results:
        by[(r["qname"], r["series"], r["qtype"])][r["server"]] = r["status"]
    out: list[dict[str, Any]] = []
    for (qname, series, qtype), st in sorted(by.items()):
        fails = {
            s: v
            for s, v in st.items()
            if not is_success(series, v) and (s, series, qtype) not in dead
        }
        if fails:
            out.append(
                {
                    "qname": qname,
                    "series": series,
                    "qtype": qtype,
                    "failed": len(fails),
                    "statuses": {str(k): v for k, v in st.items()},
                }
            )
    out.sort(key=lambda e: (-e["failed"], e["qname"]))
    return out[:500]


def transport_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    c: Counter[str] = Counter(r["transport"] for r in results)
    return {
        "by_transport": dict(c),
        "fallbacks": sum(1 for r in results if r["fallback"]),
        "packets_sent": sum(int(r["packets_sent"] or 0) for r in results),
        "logical_lookups": len(results),
    }
