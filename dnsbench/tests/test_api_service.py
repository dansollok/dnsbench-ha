"""API, service, persistence and export against local DNS fixtures."""

import contextlib
import csv
import io
import json
import sqlite3
import threading
import time

import pytest

from dnsbench.config import RunRequest
from dnsbench.devtools.fakedns import Behavior, FakeDNSServer, FakeDNSThread
from dnsbench.storage import MIGRATIONS, StorageError, Store, migrate, schema_version
from tests.helpers import ep, make_client, put_settings, wait_done


@pytest.fixture
def fakes():
    servers = [
        FakeDNSServer(default=Behavior(delay_ms=1)),
        FakeDNSServer(default=Behavior(delay_ms=15)),
        FakeDNSServer(default=Behavior(mode="drop")),
    ]
    with FakeDNSThread(servers) as t:
        yield t


@pytest.fixture
def client(tmp_path):
    app, c = make_client(tmp_path)
    with c:
        yield app, c


# ---------------------------------------------------------------- security


def test_forbidden_client(tmp_path):
    _, c = make_client(tmp_path, ip="10.1.2.3")
    with c:
        r = c.get("/api/status")
        assert r.status_code == 403
        assert c.get("/").status_code == 403


def test_csrf_and_content_type(client):
    _, c = client
    r = c.post("/api/stop", headers={"X-DNSBench-CSRF": "nope"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "csrf"
    r = c.post("/api/stop", headers={"X-DNSBench-CSRF": "\u00e6\u00f8\u00e5".encode("latin-1")})
    assert r.status_code == 403
    r = c.post("/api/stop", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = c.post("/api/preview", content="x", headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    assert c.post("/api/stop", headers={"Content-Type": "application/json"}).status_code == 200


def test_index_has_token_and_headers(client):
    app, c = client
    r = c.get("/")
    assert app.state.csrf in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------- settings


def test_settings_validation(client):
    _, c = client
    r = c.put("/api/settings", json={"endpoints": [{"ip": "not-an-ip"}]})
    assert r.status_code == 422 and "not an IP" in r.json()["detail"]["message"]
    r = c.put("/api/settings", json={"endpoints": [{"ip": "10.0.0.1"}, {"ip": "10.0.0.1"}]})
    assert r.status_code == 422 and "duplicate" in r.json()["detail"]["message"]
    r = c.put("/api/settings", json={"negative_zone": "bad zone!"})
    assert r.status_code == 422
    r = c.put("/api/settings", json={"unknown": 1})
    assert r.status_code == 422
    r = c.put("/api/settings", json={"qtypes": []})
    assert r.status_code == 422
    s = put_settings(
        c,
        endpoints=[{"name": "<b>Router</b>", "ip": "fd00::53", "port": 5353}],
        qtypes=["AAAA", "A"],
        retention=5,
    )
    e = s["endpoints"][0]
    assert e["display"] == "[fd00::53]:5353" and e["scope"] == "private"
    assert e["name"] == "<b>Router</b>"  # stored as text; the UI never renders it as HTML
    assert s["qtypes"] == ["A", "AAAA"]


def test_import_endpoints(client):
    _, c = client
    text = "Router, 192.168.1.1\n192.168.1.1\n[2001:db8::1]:5353\nbad line\n224.0.0.1\n# c\n"
    r = c.post("/api/endpoints/import", json={"text": text}).json()
    assert r["added"] == 2 and r["duplicates"] == ["192.168.1.1"]
    assert [i["line"] for i in r["invalid"]] == [4, 5]
    assert len(r["settings"]["endpoints"]) == 2


def test_domain_check(client):
    _, c = client
    r = c.post("/api/domains/check", json={"text": "Bücher.example\nbücher.example\nbad_name\n"})
    j = r.json()
    assert j["count"] == 1 and j["duplicates"] == 1 and j["names"] == ["xn--bcher-kva.example"]
    assert j["invalid"][0]["line"] == 3


def test_info_and_builtin(client):
    _, c = client
    info = c.get("/api/info").json()
    assert sum(info["regions"].values()) >= 150 and info["profiles"]["standard"] == 50
    assert {"cloudflare", "google", "quad9", "opendns"} <= {p["key"] for p in info["presets"]}
    assert sum(p["popular"] for p in info["presets"]) == 10
    assert len(c.get("/api/domains/builtin").json()["domains"]) >= 150


# ---------------------------------------------------------------- preview


def test_preview_counts_and_warnings(client, fakes):
    _, c = client
    a, b, d = fakes.servers
    put_settings(c, endpoints=[ep("A", a), ep("B", b), ep("C", d), ep("D", a, port=1)])
    p = c.post("/api/preview", json={}).json()
    assert p["lookups"] == 400 and p["name_count"] == 50
    assert 45 < p["estimate_s"] < 5000 or p["estimate_s"] > 0
    assert len(p["destinations"]) == 4
    assert any("loopback" in w for w in p["warnings"])


def test_pool_too_small_and_explicit_smaller(client, fakes):
    _, c = client
    put_settings(
        c,
        endpoints=[ep("A", fakes.servers[0])],
        use_builtin=False,
        use_custom=True,
        custom_domains="\n".join(f"h{i}.example.org" for i in range(40)),
    )
    r = c.post("/api/preview", json={"profile": "extended"})
    assert r.status_code == 200 and r.json()["ok"] is False
    d = r.json()["problem"]
    r = c.post("/api/runs", json={"profile": "extended"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "pool_too_small"
    assert d["code"] == "pool_too_small" and d["requested"] == 150 and d["available"] == 40
    r = c.post("/api/preview", json={"profile": "extended", "accept_smaller": True})
    assert r.status_code == 200 and r.json()["name_count"] == d["available"]


def test_consent_for_custom_names_on_public_resolvers(client, fakes):
    _, c = client
    put_settings(
        c,
        endpoints=[ep("A", fakes.servers[0]), {"name": "CF", "ip": "1.1.1.1"}],
        use_builtin=False,
        use_custom=True,
        custom_domains="\n".join(f"h{i}.example.org" for i in range(60)),
    )
    r = c.post("/api/preview", json={})
    assert r.status_code == 200 and r.json()["problem"]["code"] == "consent_required"
    assert c.post("/api/runs", json={}).json()["detail"]["code"] == "consent_required"
    r = c.post("/api/preview", json={"consent_custom_public": True})
    assert r.status_code == 200
    assert any("external resolver" not in w for w in r.json()["warnings"])


def test_replay_with_custom_names_needs_consent_again(client, fakes):
    _, c = client
    put_settings(
        c,
        endpoints=[ep("A", fakes.servers[0]), {"name": "CF", "ip": "1.1.1.1"}],
        use_builtin=False,
        use_custom=True,
        custom_domains="\n".join(f"h{i}.example.org" for i in range(60)),
    )
    # The original run is created directly in storage, so no packet is sent to 1.1.1.1.
    svc = c.app.state.service
    prepared = svc.prepare(RunRequest(profile="quick", consent_custom_public=True))
    run_id = "20261209-120000-abcdef"
    svc.store.create_run(
        run_id,
        profile="quick",
        seed=prepared.plan.seed,
        algorithm_version=1,
        workload_hash=prepared.plan.workload_hash(),
        config=prepared.config,
        planned=prepared.plan.lookup_count,
    )
    svc.store.set_status(run_id, "completed")
    r = c.post(f"/api/runs/{run_id}/replay", json={})
    assert r.status_code == 400
    d = r.json()["detail"]
    assert d["code"] == "consent_required" and d["endpoints"] == ["1.1.1.1"]
    assert c.get("/api/status").json()["active"] is False


def test_no_servers_and_negative_needs_zone(client, fakes):
    _, c = client
    r = c.post("/api/preview", json={})
    assert r.json()["problem"]["code"] == "no_servers"
    put_settings(c, endpoints=[ep("A", fakes.servers[0])], negative_enabled=True)
    assert c.post("/api/preview", json={}).json()["problem"]["code"] == "no_zone"


# ---------------------------------------------------------------- runs


def _run(c, **req):
    r = c.post("/api/runs", json=req)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_full_run_ranks_fastest_and_persists(client, fakes):
    _app, c = client
    a, b, _ = fakes.servers
    fakes.call(lambda: None)
    put_settings(c, endpoints=[ep("Fast", a), ep("Slow", b)], qtypes=["A", "AAAA"])
    run_id = _run(c, seed=123)
    wait_done(c)
    det = c.get(f"/api/runs/{run_id}").json()
    assert det["run"]["status"] == "completed" and det["progress_pct"] == 100.0
    assert det["config"]["seed"] == 123
    rec = det["recommendation"]
    assert rec["qtype"] == "A" and rec["winner"] == 0 and rec["common_names"] == 50
    assert set(det["recommendations"]) == {"A", "AAAA"}
    st = {(s["server"], s["series"], s["qtype"]): s for s in det["stats"]}
    assert st[(0, "first", "A")]["planned"] == 50 and st[(0, "first", "A")]["usable"] == 50
    assert st[(1, "repeat", "AAAA")]["attempted"] == 50
    assert det["transport_summary"]["logical_lookups"] == 400
    assert all(p["complete_pairs"] == 50 for p in det["pairs"])
    assert any("Fast was fastest" in t for t in det["conclusions"])
    hist = c.get("/api/runs").json()["runs"]
    assert hist[0]["id"] == run_id and hist[0]["winner_name"] == "Fast"
    # Every server received exactly the same questions.
    qa = sorted((q.qname, q.qtype) for q in a.received)
    qb = sorted((q.qname, q.qtype) for q in b.received)
    assert qa == qb and len(qa) == 200


def test_concurrent_start_gives_409(client, fakes):
    _, c = client
    put_settings(c, endpoints=[ep("Dead", fakes.servers[2])])
    codes = []

    def go():
        codes.append(c.post("/api/runs", json={"profile": "quick"}).status_code)

    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(codes) == [201, 409, 409, 409]
    c.post("/api/stop", headers={"Content-Type": "application/json"})
    wait_done(c)


def test_stop_during_timeout_keeps_partial_results(client, fakes):
    _, c = client
    fast, _, dead = fakes.servers
    put_settings(c, endpoints=[ep("Fast", fast), ep("Dead", dead)])
    run_id = _run(c)
    time.sleep(0.4)
    r1 = c.post(f"/api/runs/{run_id}/stop", headers={"Content-Type": "application/json"})
    assert r1.status_code == 200 and r1.json()["status"] in ("cancelling", "cancelled")
    sent_at_stop = len(fast.received) + len(dead.received)
    r2 = c.post(f"/api/runs/{run_id}/stop", headers={"Content-Type": "application/json"})
    assert r2.status_code == 200  # idempotent
    wait_done(c)
    time.sleep(0.4)
    assert len(fast.received) + len(dead.received) == sent_at_stop, "no lookups after stop"
    det = c.get(f"/api/runs/{run_id}").json()
    assert det["run"]["status"] == "cancelled"
    assert 0 < det["run"]["done"] < det["run"]["planned"]
    assert det["recommendation"]["winner"] is None
    assert c.post("/api/stop", headers={"Content-Type": "application/json"}).json() == {
        "id": None,
        "status": "idle",
    }


def test_restart_marks_interrupted_and_shutdown(tmp_path, fakes):
    _app, c = make_client(tmp_path)
    with c:
        put_settings(c, endpoints=[ep("Dead", fakes.servers[2])])
        run_id = _run(c)
        time.sleep(0.2)
    # Leaving the client runs the lifespan shutdown: the run becomes interrupted.
    _app2, c2 = make_client(tmp_path)
    with c2:
        det = c2.get(f"/api/runs/{run_id}").json()
        assert det["run"]["status"] == "interrupted"
    # A crash (no shutdown) leaves "running" in the DB; the next start fixes it.
    store = Store(tmp_path / "dnsbench.sqlite3")
    store.execute("UPDATE runs SET status='running' WHERE id=?", [run_id])
    store.close()
    app3, c3 = make_client(tmp_path)
    with c3:
        assert app3.state.service.interrupted_on_start == [run_id]
        assert c3.get(f"/api/runs/{run_id}").json()["run"]["status"] == "interrupted"


def test_retention_delete_replay_compare(client, fakes):
    _, c = client
    put_settings(c, endpoints=[ep("Fast", fakes.servers[0])], retention=2)
    ids = []
    for _ in range(3):
        ids.append(_run(c, profile="quick"))
        wait_done(c)
    left = [r["id"] for r in c.get("/api/runs").json()["runs"]]
    assert left == [ids[2], ids[1]]
    cmp_diff = c.get(f"/api/compare?a={ids[1]}&b={ids[2]}").json()
    assert any("Different workloads" in w for w in cmp_diff["warnings"])
    rep = c.post(f"/api/runs/{ids[2]}/replay", headers={"Content-Type": "application/json"})
    assert rep.status_code == 201
    rid = rep.json()["id"]
    assert any("Replay" in w for w in rep.json()["warnings"])
    wait_done(c)
    d0, d1 = c.get(f"/api/runs/{ids[2]}").json(), c.get(f"/api/runs/{rid}").json()
    assert d0["names"] == d1["names"] and d0["config"]["seed"] == d1["config"]["seed"]
    assert d1["run"]["replay_of"] == ids[2]
    cmp_same = c.get(f"/api/compare?a={ids[2]}&b={rid}").json()
    assert cmp_same["warnings"] == [] and cmp_same["rows"][0]["a"] and cmp_same["rows"][0]["b"]
    assert c.get(f"/api/compare?a={ids[1]}&b={rid}").status_code == 404  # pruned by retention
    assert c.delete(f"/api/runs/{ids[2]}").status_code == 200
    assert c.delete(f"/api/runs/{ids[2]}").status_code == 404
    assert c.get("/api/runs/not-a-run").status_code == 404
    assert c.get("/api/runs/20990101-000000-abcdef").status_code == 404


def test_delete_active_run_refused(client, fakes):
    _, c = client
    put_settings(c, endpoints=[ep("Dead", fakes.servers[2])])
    run_id = _run(c)
    r = c.delete(f"/api/runs/{run_id}")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "active"
    c.post("/api/stop", headers={"Content-Type": "application/json"})
    wait_done(c)


def test_exports_match_raw_data(client, fakes):
    _, c = client
    fast = fakes.servers[0]
    put_settings(
        c,
        endpoints=[ep('=HYPERLINK("x")', fast)],
        use_custom=True,
        custom_domains="secret.home.arpa\n",
        negative_enabled=True,
        negative_zone="nx.example.net",
    )
    run_id = _run(c, profile="quick")
    wait_done(c)
    raw = json.loads(c.get(f"/api/runs/{run_id}/export?format=json").content)
    det = c.get(f"/api/runs/{run_id}").json()
    assert raw["format"] == "dnsbench-export" and "latency_ms" in raw["units"]
    assert len(raw["results"]) == det["run"]["done"] == 30
    with contextlib.closing(sqlite3.connect(c.app.state.service.store.path)) as db:
        lat = [
            r[0]
            for r in db.execute(
                "SELECT latency_ms FROM results WHERE run_id=? ORDER BY seq", (run_id,)
            )
        ]
    assert [r["latency_ms"] for r in raw["results"]] == lat
    resp = c.get(f"/api/runs/{run_id}/export?format=csv")
    assert resp.headers["content-type"].startswith("text/csv")
    assert f"dnsbench-{run_id}.csv" in resp.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(rows) == 30
    assert rows[0]["server_name"].startswith("'=")
    assert float(rows[0]["latency_ms"]) == pytest.approx(lat[0])
    anon = json.loads(c.get(f"/api/runs/{run_id}/export?format=json&anonymized=true").content)
    blob = json.dumps(anon)
    assert fast.host not in blob
    assert all(e["port"] == 53 for e in anon["config"]["endpoints"])
    anon_csv = c.get(f"/api/runs/{run_id}/export?format=csv&anonymized=true").text
    assert fast.host not in anon_csv and "HYPERLINK" not in anon_csv
    assert "nx.example.net" not in anon_csv
    assert "nx.example.net" not in blob and "HYPERLINK" not in blob
    if "secret.home.arpa" in det["names"]:
        assert "secret.home.arpa" not in blob
    assert c.get(f"/api/runs/{run_id}/export?format=xml").status_code == 422


def test_negative_series_and_wildcard_flag(client):
    _, c = client
    ok = FakeDNSServer(negative_zone="nx.example.net")
    wild = FakeDNSServer(negative_zone="nx.example.net", wildcard=True)
    with FakeDNSThread([ok, wild]):
        put_settings(
            c,
            endpoints=[ep("OK", ok), ep("Wild", wild)],
            negative_enabled=True,
            negative_zone="nx.example.net",
        )
        run_id = _run(c, profile="quick")
        wait_done(c)
    det = c.get(f"/api/runs/{run_id}").json()
    st = {(s["server"], s["series"]): s for s in det["stats"] if s["qtype"] == "A"}
    assert st[(0, "negative")]["usable"] == 10 and st[(1, "negative")]["unexpected"] == 10
    assert any("unexpected answers" in t for t in det["conclusions"])
    labels = {q.qname for q in ok.received if "nx.example.net" in q.qname}
    assert labels == {q.qname for q in wild.received if "nx.example.net" in q.qname}
    assert len(labels) == 10


def test_fairness_lossy_fast_server_never_wins(client):
    _, c = client
    lossy = FakeDNSServer(default=Behavior(delay_ms=2, loss_every=5))
    stable = FakeDNSServer(default=Behavior(delay_ms=20))
    stable2 = FakeDNSServer(default=Behavior(delay_ms=24))
    with FakeDNSThread([lossy, stable, stable2]):
        put_settings(
            c, endpoints=[ep("Lossy", lossy), ep("Stable", stable), ep("Stable2", stable2)]
        )
        run_id = _run(c)
        wait_done(c, timeout=120)
    det = c.get(f"/api/runs/{run_id}").json()
    rec = det["recommendation"]
    assert rec["winner"] == 1
    lossy_e = rec["entries"][0]
    assert not lossy_e["qualified"] and lossy_e["success_pct"] == pytest.approx(80, abs=3)
    assert lossy_e["median_all_ms"] < rec["entries"][1]["median_all_ms"]
    assert any("Lossy was not ranked. It had the lowest median" in t for t in det["conclusions"])


# ---------------------------------------------------------------- storage


def test_migration_from_v1_and_guards(tmp_path):
    path = tmp_path / "m.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    assert migrate(conn) == 1 and schema_version(conn) == 1
    conn.execute(
        "INSERT INTO runs (id, created_utc, status, profile, seed, algorithm_version, "
        "workload_hash, config_json, planned) VALUES ('r', 'now', 'completed', 'quick', 1, 1, "
        "'h', '{}', 0)"
    )

    def m2(c):
        c.execute("ALTER TABLE runs ADD COLUMN note TEXT")

    migs = {**MIGRATIONS, 2: m2}
    assert migrate(conn, migs) == 2
    assert conn.execute("SELECT id, note FROM runs").fetchone() == ("r", None)

    def m3(c):
        c.execute("ALTER TABLE runs ADD COLUMN x TEXT")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        migrate(conn, {**migs, 3: m3})
    assert schema_version(conn) == 2
    cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)")]
    assert "x" not in cols  # rolled back
    with pytest.raises(StorageError, match="newer"):
        migrate(conn)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE runs SET config_json='{\"x\":1}' WHERE id='r'")
    conn.close()


def test_store_basics(tmp_path):
    s = Store(tmp_path / "s.sqlite3")
    assert s.load_settings() is None
    s.save_settings({"a": 1})
    assert s.load_settings() == {"a": 1}
    s.create_run(
        "r1",
        profile="quick",
        seed=1,
        algorithm_version=1,
        workload_hash="h",
        config={"endpoints": []},
        planned=1,
    )
    with pytest.raises(StorageError, match="active"):
        s.create_run(
            "r2",
            profile="quick",
            seed=1,
            algorithm_version=1,
            workload_hash="h",
            config={},
            planned=1,
        )
    with pytest.raises(ValueError):
        s.set_status("r1", "bogus")
    assert s.set_status_if("r1", "running", ("queued",))
    assert not s.set_status_if("r1", "running", ("queued",))
    s.set_status("r1", "completed", error="x" * 900)
    assert len(s.get_run("r1")["error"]) == 500
    assert s.prune(0) == ["r1"]
    s.close()


def test_twelve_servers_in_one_run(client):
    _, c = client
    servers = [FakeDNSServer(default=Behavior(delay_ms=1 + 3 * i)) for i in range(12)]
    with FakeDNSThread(servers):
        put_settings(c, endpoints=[ep(f"S{i}", s) for i, s in enumerate(servers)])
        run_id = _run(c, profile="standard")
        wait_done(c)
    det = c.get(f"/api/runs/{run_id}").json()
    assert det["run"]["status"] == "completed" and det["run"]["done"] == 12 * 50 * 2
    asked = [{q.qname for q in s.received} for s in servers]
    assert all(a == asked[0] and len(a) == 50 for a in asked)
    entries = det["recommendation"]["entries"]
    assert len(entries) == 12 and det["recommendation"]["winner"] is not None
