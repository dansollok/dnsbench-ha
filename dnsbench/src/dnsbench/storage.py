"""SQLite persistence under the data directory (``/data`` in the app).

* Schema version in ``meta``; migrations run in one transaction per step.
* The configuration snapshot of a run is immutable (enforced by a trigger).
* Raw results are stored per run id; deleting a run deletes its results.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FINAL_STATUSES = ("completed", "cancelled", "interrupted", "failed")
ACTIVE_STATUSES = ("queued", "running", "cancelling")
ALL_STATUSES = ACTIVE_STATUSES + FINAL_STATUSES

RESULT_COLUMNS = (
    "seq",
    "server",
    "name_index",
    "qname",
    "qtype",
    "series",
    "pair",
    "started_utc",
    "latency_ms",
    "elapsed_ms",
    "status",
    "rcode",
    "ttl",
    "record_count",
    "transport",
    "fallback",
    "packets_sent",
    "invalid_packets",
    "gap_ms",
    "flags",
    "detail",
    "answers",
)

Migration = Callable[[sqlite3.Connection], None]


_V1 = (
    """CREATE TABLE settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        json TEXT NOT NULL,
        updated_utc TEXT NOT NULL
    )""",
    """CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        created_utc TEXT NOT NULL,
        started_utc TEXT,
        finished_utc TEXT,
        status TEXT NOT NULL,
        profile TEXT NOT NULL,
        seed INTEGER NOT NULL,
        algorithm_version INTEGER NOT NULL,
        workload_hash TEXT NOT NULL,
        replay_of TEXT,
        config_json TEXT NOT NULL,
        planned INTEGER NOT NULL,
        done INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        summary_json TEXT
    )""",
    "CREATE INDEX runs_created ON runs (created_utc)",
    """CREATE TRIGGER runs_config_immutable
        BEFORE UPDATE OF config_json, seed, workload_hash ON runs
        BEGIN SELECT RAISE(ABORT, 'run configuration is immutable'); END""",
    """CREATE TABLE results (
        run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        server INTEGER NOT NULL,
        name_index INTEGER NOT NULL,
        qname TEXT NOT NULL,
        qtype TEXT NOT NULL,
        series TEXT NOT NULL,
        pair INTEGER,
        started_utc TEXT NOT NULL,
        latency_ms REAL,
        elapsed_ms REAL NOT NULL,
        status TEXT NOT NULL,
        rcode INTEGER,
        ttl INTEGER,
        record_count INTEGER NOT NULL,
        transport TEXT NOT NULL,
        fallback INTEGER NOT NULL,
        packets_sent INTEGER NOT NULL,
        invalid_packets INTEGER NOT NULL,
        gap_ms REAL,
        flags TEXT NOT NULL,
        detail TEXT,
        answers TEXT NOT NULL,
        PRIMARY KEY (run_id, seq)
    )""",
)


def _m1(c: sqlite3.Connection) -> None:
    # Statement by statement: executescript() would COMMIT the migration transaction.
    for stmt in _V1:
        c.execute(stmt)


MIGRATIONS: dict[int, Migration] = {1: _m1}
LATEST = max(MIGRATIONS)


class StorageError(RuntimeError):
    pass


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def schema_version(conn: sqlite3.Connection) -> int:
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    if not has:
        return 0
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row else 0


def migrate(conn: sqlite3.Connection, migrations: dict[int, Migration] | None = None) -> int:
    migs = migrations or MIGRATIONS
    target = max(migs)
    current = schema_version(conn)
    if current > target:
        raise StorageError(
            f"database schema {current} is newer than this app supports ({target}); "
            "install a newer DNSBench version or remove the database"
        )
    for version in range(current + 1, target + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
            if version == 1:
                conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            migs[version](conn)
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(version),),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return target


class Store:
    """Thread-safe wrapper around one SQLite connection."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        with self._lock:
            migrate(self._conn)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _tx(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                out = fn(self._conn)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")
            return out

    # Settings -----------------------------------------------------------
    def load_settings(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT json FROM settings WHERE id = 1").fetchone()
        return None if row is None else dict(json.loads(row[0]))

    def save_settings(self, data: dict[str, Any]) -> None:
        blob = json.dumps(data, separators=(",", ":"))
        self._tx(
            lambda c: c.execute(
                "INSERT INTO settings (id, json, updated_utc) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET json = excluded.json, "
                "updated_utc = excluded.updated_utc",
                (blob, utcnow()),
            )
        )

    # Runs ---------------------------------------------------------------
    def create_run(
        self,
        run_id: str,
        *,
        profile: str,
        seed: int,
        algorithm_version: int,
        workload_hash: str,
        config: dict[str, Any],
        planned: int,
        replay_of: str | None = None,
    ) -> None:
        def fn(c: sqlite3.Connection) -> None:
            active = c.execute(
                f"SELECT id FROM runs WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))})",  # noqa: S608
                ACTIVE_STATUSES,
            ).fetchone()
            if active:
                raise StorageError(f"run {active[0]} is still active")
            c.execute(
                "INSERT INTO runs (id, created_utc, status, profile, seed, algorithm_version, "
                "workload_hash, replay_of, config_json, planned) "
                "VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    utcnow(),
                    profile,
                    seed,
                    algorithm_version,
                    workload_hash,
                    replay_of,
                    json.dumps(config, separators=(",", ":")),
                    planned,
                ),
            )

        self._tx(fn)

    def set_status(
        self,
        run_id: str,
        status: str,
        *,
        error: str | None = None,
        summary: dict[str, Any] | None = None,
        done: int | None = None,
    ) -> None:
        if status not in ALL_STATUSES:
            raise ValueError(status)
        sets = ["status = ?"]
        args: list[Any] = [status]
        if status == "running":
            sets.append("started_utc = COALESCE(started_utc, ?)")
            args.append(utcnow())
        if status in FINAL_STATUSES:
            sets.append("finished_utc = ?")
            args.append(utcnow())
        if error is not None:
            sets.append("error = ?")
            args.append(error[:500])
        if summary is not None:
            sets.append("summary_json = ?")
            args.append(json.dumps(summary, separators=(",", ":")))
        if done is not None:
            sets.append("done = ?")
            args.append(done)
        args.append(run_id)
        self._tx(lambda c: c.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id = ?", args))  # noqa: S608

    def set_status_if(self, run_id: str, status: str, allowed_from: Sequence[str]) -> bool:
        """Change status only if the current status is one of ``allowed_from``."""
        q = ",".join("?" * len(allowed_from))

        def fn(c: sqlite3.Connection) -> bool:
            cur = c.execute(
                f"UPDATE runs SET status = ? WHERE id = ? AND status IN ({q})",  # noqa: S608
                (status, run_id, *allowed_from),
            )
            return cur.rowcount > 0

        return bool(self._tx(fn))

    def mark_interrupted(self) -> list[str]:
        """After a restart every unfinished run becomes ``interrupted``."""

        def fn(c: sqlite3.Connection) -> list[str]:
            q = ",".join("?" * len(ACTIVE_STATUSES))
            ids = [
                r[0]
                for r in c.execute(f"SELECT id FROM runs WHERE status IN ({q})", ACTIVE_STATUSES)  # noqa: S608
            ]
            c.execute(
                f"UPDATE runs SET status = 'interrupted', finished_utc = ?, "  # noqa: S608
                f"error = COALESCE(error, 'app stopped during the run') "
                f"WHERE status IN ({q})",
                (utcnow(), *ACTIVE_STATUSES),
            )
            return ids

        return list(self._tx(fn))

    def add_results(self, run_id: str, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        cols = ("run_id", *RESULT_COLUMNS)
        sql = (
            f"INSERT INTO results ({', '.join(cols)}) "  # noqa: S608
            f"VALUES ({', '.join('?' * len(cols))})"
        )

        def enc(r: dict[str, Any]) -> tuple[Any, ...]:
            vals: list[Any] = [run_id]
            for k in RESULT_COLUMNS:
                v = r.get(k)
                if k in ("flags", "answers"):
                    v = json.dumps(v or [])
                elif k == "fallback":
                    v = int(bool(v))
                vals.append(v)
            return tuple(vals)

        def fn(c: sqlite3.Connection) -> None:
            c.executemany(sql, [enc(r) for r in rows])
            c.execute(
                "UPDATE runs SET done = (SELECT COUNT(*) FROM results WHERE run_id = ?) "
                "WHERE id = ?",
                (run_id, run_id),
            )

        self._tx(fn)

    @staticmethod
    def _run_row(row: sqlite3.Row, with_config: bool = True) -> dict[str, Any]:
        d = dict(row)
        cfg = json.loads(d.pop("config_json"))
        summary = d.pop("summary_json", None)
        if with_config:
            d["config"] = cfg
        else:
            d["endpoints"] = [e.get("name") for e in cfg.get("endpoints", [])]
            d["qtypes"] = cfg.get("qtypes")
            d["transport"] = cfg.get("transport")
            d["name_count"] = len(cfg.get("names", []))
        d["summary"] = json.loads(summary) if summary else None
        return d

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return None if row is None else self._run_row(row)

    def list_runs(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs ORDER BY created_utc DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            d = self._run_row(r, with_config=False)
            summ = d.pop("summary") or {}
            d["winner_name"] = summ.get("winner_name")
            d["no_winner_reason"] = summ.get("no_winner_reason")
            out.append(d)
        return out

    def active_run(self) -> dict[str, Any] | None:
        q = ",".join("?" * len(ACTIVE_STATUSES))
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM runs WHERE status IN ({q}) LIMIT 1",  # noqa: S608
                ACTIVE_STATUSES,
            ).fetchone()
        return None if row is None else self._run_row(row)

    def results(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(RESULT_COLUMNS)} FROM results "  # noqa: S608
                "WHERE run_id = ? ORDER BY seq",
                (run_id,),
            ).fetchall()
        out = []
        for row in rows:
            d = dict(row)
            d["flags"] = json.loads(d["flags"])
            d["answers"] = json.loads(d["answers"])
            d["fallback"] = bool(d["fallback"])
            out.append(d)
        return out

    def delete_run(self, run_id: str) -> bool:
        def fn(c: sqlite3.Connection) -> bool:
            row = c.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return False
            if row[0] in ACTIVE_STATUSES:
                raise StorageError("stop the run before deleting it")
            c.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            return True

        return bool(self._tx(fn))

    def prune(self, keep: int) -> list[str]:
        """Keep the newest ``keep`` finished runs; never touch active runs."""

        def fn(c: sqlite3.Connection) -> list[str]:
            q = ",".join("?" * len(FINAL_STATUSES))
            ids = [
                r[0]
                for r in c.execute(
                    f"SELECT id FROM runs WHERE status IN ({q}) "  # noqa: S608
                    "ORDER BY created_utc DESC, rowid DESC LIMIT -1 OFFSET ?",
                    (*FINAL_STATUSES, max(keep, 0)),
                )
            ]
            c.executemany("DELETE FROM runs WHERE id = ?", [(i,) for i in ids])
            return ids

        return list(self._tx(fn))

    def count_results(self, run_id: str) -> int:
        with self._lock:
            return int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM results WHERE run_id = ?", (run_id,)
                ).fetchone()[0]
            )

    def execute(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        """Testing/diagnostics helper."""
        with self._lock:
            return list(self._conn.execute(sql, tuple(args)).fetchall())
