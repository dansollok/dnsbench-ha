import time

from starlette.testclient import TestClient

from dnsbench.api import create_app
from dnsbench.plan import Limits

FAST = Limits(per_server_rate=200, global_rate=1000, global_concurrency=8, timeout_s=0.3,
              repeat_pause_s=0.02)


def make_client(tmp_path, ip="127.0.0.1", limits=FAST):
    app = create_app(tmp_path, allowed_clients=["127.0.0.1", "::1"], limits=limits)
    c = TestClient(app, client=(ip, 40000))
    c.headers["X-DNSBench-CSRF"] = app.state.csrf
    return app, c


def ep(name, srv, **kw):
    return {"name": name, "ip": srv.host, "port": srv.port, **kw}


def put_settings(c, **kw):
    r = c.put("/api/settings", json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def wait_done(c, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        st = c.get("/api/status").json()
        if not st["active"]:
            return st
        time.sleep(0.05)
    raise AssertionError("run did not finish")
