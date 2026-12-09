"""Container test: native image, isolated internal network, persistent volume.

Run with ``make container-test`` (needs Docker). It builds the image for the
native architecture only and never touches the internet: the network is
created with ``--internal`` and DNS answers come from fixture containers.
"""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.container
APP_DIR = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("DNSBENCH_IMAGE", "dnsbench-local:test")


def sh(*args, check=True, timeout=600):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise AssertionError(f"{' '.join(args)} failed: {r.stdout}\n{r.stderr}")
    return r


@pytest.fixture(scope="module")
def env():
    if sh("docker", "info", check=False).returncode != 0:
        pytest.fail("Docker is required for the container test")
    arch = sh("docker", "info", "--format", "{{.Architecture}}").stdout.strip()
    build_arch = {"x86_64": "amd64", "aarch64": "aarch64"}.get(arch, arch)
    sh(
        "docker",
        "build",
        "-q",
        "-t",
        IMAGE,
        "--build-arg",
        f"BUILD_ARCH={build_arch}",
        "--build-arg",
        "BUILD_VERSION=test",
        str(APP_DIR),
        timeout=1200,
    )
    tag = uuid.uuid4().hex[:8]
    net, vol = f"dnsbench-test-{tag}", f"dnsbench-data-{tag}"
    third = 200 + int(tag[:2], 16) % 50
    subnet = f"10.253.{third}.0/24"
    ip = lambda n: f"10.253.{third}.{n}"  # noqa: E731
    sh("docker", "network", "create", "--internal", "--subnet", subnet, net)
    sh("docker", "volume", "create", vol)
    names = {"fast": f"dnsb-fast-{tag}", "slow": f"dnsb-slow-{tag}", "app": f"dnsb-app-{tag}"}
    for key, n, delay in (("fast", 10, 3), ("slow", 11, 30)):
        sh(
            "docker",
            "run",
            "-d",
            "--name",
            names[key],
            "--network",
            net,
            "--ip",
            ip(n),
            "--entrypoint",
            "python3",
            IMAGE,
            "-m",
            "dnsbench.devtools.fakedns",
            "--host",
            "0.0.0.0",
            "--port",
            "53",
            "--delay-ms",
            str(delay),
        )

    def start_app():
        sh(
            "docker",
            "run",
            "-d",
            "--name",
            names["app"],
            "--init",
            "--network",
            net,
            "--ip",
            ip(20),
            "-v",
            f"{vol}:/data",
            "-e",
            f"DNSBENCH_ALLOWED_CLIENTS={ip(1)}",
            IMAGE,
        )

    start_app()
    ctx = {
        "ip": ip,
        "names": names,
        "net": net,
        "vol": vol,
        "base": f"http://{ip(20)}:8099",
        "start_app": start_app,
        "arch": build_arch,
    }
    try:
        wait_up(ctx)
        yield ctx
    finally:
        logs = sh("docker", "logs", names["app"], check=False)
        Path(os.environ.get("DNSBENCH_ARTIFACTS", APP_DIR.parent / "artifacts")).mkdir(
            parents=True, exist_ok=True
        )
        (
            Path(os.environ.get("DNSBENCH_ARTIFACTS", APP_DIR.parent / "artifacts"))
            / "container-app.log"
        ).write_text(logs.stdout + logs.stderr)
        for n in names.values():
            sh("docker", "rm", "-f", n, check=False)
        sh("docker", "network", "rm", net, check=False)
        sh("docker", "volume", "rm", vol, check=False)


def req(ctx, method, path, body=None, token=None):
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(ctx["base"] + path, data=data, method=method)
    if body is not None or method != "GET":
        r.add_header("Content-Type", "application/json")
        r.add_header("X-DNSBench-CSRF", token or ctx.get("token", ""))
        if data is None:
            r.data = b"{}"
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def wait_up(ctx, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        try:
            status, html = req(ctx, "GET", "/")
            if status == 200:
                ctx["token"] = re.search(r'name="csrf" content="([^"]+)"', html).group(1)
                return
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        time.sleep(0.5)
    raise AssertionError("app did not start: " + sh("docker", "logs", ctx["names"]["app"]).stderr)


def wait_idle(ctx, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        _, st = req(ctx, "GET", "/api/status")
        if not st["active"]:
            return st
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def test_startup_ui_and_security(env):
    status, html = req(env, "GET", "/")
    assert status == 200 and "DNSBench" in html
    status, _ = req(env, "GET", "/static/app.js")
    assert status == 200
    status, _body = req(env, "POST", "/api/stop", token="wrong")
    assert status == 403
    insp = json.loads(sh("docker", "inspect", env["names"]["app"]).stdout)[0]
    assert insp["HostConfig"]["Privileged"] is False
    assert not insp["HostConfig"]["PortBindings"]
    assert insp["HostConfig"]["NetworkMode"] != "host"
    # Another client on the network is refused (only the allowed proxy IP may connect).
    probe = sh(
        "docker",
        "run",
        "--rm",
        "--network",
        env["net"],
        "--entrypoint",
        "python3",
        IMAGE,
        "-c",
        "import urllib.request,urllib.error\n"
        f"try:\n urllib.request.urlopen('{env['base']}/api/status', timeout=5)\n"
        " print('open')\nexcept urllib.error.HTTPError as e:\n print(e.code)",
        check=False,
    )
    assert probe.stdout.strip() == "403", probe.stdout + probe.stderr


def test_run_dns_restart_and_sigterm(env):
    ip = env["ip"]
    status, s = req(
        env,
        "PUT",
        "/api/settings",
        {
            "endpoints": [
                {"name": "TEST fixture fast", "ip": ip(10)},
                {"name": "TEST fixture slow", "ip": ip(11)},
            ],
        },
    )
    assert status == 200, s
    status, r = req(env, "POST", "/api/runs", {"profile": "standard"})
    assert status == 201, r
    run_id = r["id"]
    wait_idle(env)
    status, det = req(env, "GET", f"/api/runs/{run_id}")
    assert det["run"]["status"] == "completed", det["run"]
    assert det["recommendation"]["winner"] == 0
    assert det["transport_summary"]["logical_lookups"] == 200
    stats = docker_stats(env)

    # Restart: data persists on the volume.
    sh("docker", "restart", "-t", "20", env["names"]["app"])
    wait_up(env)
    status, runs = req(env, "GET", "/api/runs")
    assert [x["id"] for x in runs["runs"]] == [run_id]

    # SIGTERM during a run: graceful stop, run marked interrupted after restart.
    status, r2 = req(env, "POST", "/api/runs", {"profile": "extended"})
    assert status == 201
    time.sleep(2)
    t = time.time()
    sh("docker", "stop", "-t", "20", env["names"]["app"])
    took = time.time() - t
    code = json.loads(sh("docker", "inspect", env["names"]["app"]).stdout)[0]["State"]["ExitCode"]
    logs = sh("docker", "logs", env["names"]["app"]).stderr
    # uvicorn re-raises SIGTERM after a clean shutdown, so 143 (128 + 15) is expected.
    assert code in (0, 143), logs
    assert "Application shutdown complete" in logs, logs
    assert "finished: interrupted" in logs, logs
    assert took < 15, f"stop took {took:.1f}s"
    assert "Traceback" not in logs, logs
    sh("docker", "start", env["names"]["app"])
    wait_up(env)
    status, det2 = req(env, "GET", f"/api/runs/{r2['id']}")
    assert det2["run"]["status"] == "interrupted"
    assert 0 < det2["run"]["done"] < det2["run"]["planned"]
    print(f"\ncontainer arch={env['arch']} memory={stats}")


def docker_stats(env):
    out = sh("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", env["names"]["app"])
    return out.stdout.strip()
