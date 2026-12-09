import os
import secrets
from pathlib import Path

import pytest

from dnsbench.api import create_app
from dnsbench.devtools.fakedns import Behavior, FakeDNSServer, FakeDNSThread
from dnsbench.plan import Limits
from tests.e2e.ingress import ServerThread, free_port, make_proxy

pytestmark = pytest.mark.e2e
ARTIFACTS = Path(os.environ.get("DNSBENCH_ARTIFACTS", Path(__file__).parents[3] / "artifacts"))
E2E_LIMITS = Limits(per_server_rate=150, global_rate=600, timeout_s=0.3, repeat_pause_s=0.02)


@pytest.fixture(scope="session")
def fixtures():
    servers = {
        "fast": FakeDNSServer(default=Behavior(delay_ms=2), negative_zone="nx.dnsbench.test"),
        "slow": FakeDNSServer(default=Behavior(delay_ms=25), negative_zone="nx.dnsbench.test"),
        "lossy": FakeDNSServer(default=Behavior(delay_ms=1, loss_every=5)),
        "dead": FakeDNSServer(default=Behavior(mode="drop")),
    }
    with FakeDNSThread(list(servers.values())):
        yield servers


@pytest.fixture
def stack(tmp_path, fixtures):
    """App + ingress proxy with a fresh random prefix and an empty data dir."""
    app = create_app(tmp_path, allowed_clients=["127.0.0.1"], limits=E2E_LIMITS)
    app_port, proxy_port = free_port(), free_port()
    token = secrets.token_hex(16)
    with (
        ServerThread(app, app_port),
        ServerThread(make_proxy(f"http://127.0.0.1:{app_port}", token), proxy_port),
    ):
        yield {
            "url": f"http://127.0.0.1:{proxy_port}/api/hassio_ingress/{token}/",
            "fixtures": fixtures,
            "app": app,
            "data": tmp_path,
        }


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def new_page(browser, request):
    pages = []

    def make(width=1280, height=900, scheme="light"):
        ctx = browser.new_context(
            viewport={"width": width, "height": height}, color_scheme=scheme, accept_downloads=True
        )
        page = ctx.new_page()
        page.console_errors = []
        page.on(
            "console",
            lambda m: (
                page.console_errors.append(m.text) if m.type in ("error", "warning") else None
            ),
        )
        page.on("pageerror", lambda e: page.console_errors.append(str(e)))
        page.on(
            "dialog", lambda d: (page.console_errors.append(f"dialog: {d.message}"), d.dismiss())
        )
        pages.append(page)
        return page

    yield make
    failed = getattr(request.node, "rep_call", None) and request.node.rep_call.failed
    for i, page in enumerate(pages):
        if failed:
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(ARTIFACTS / f"fail-{request.node.name}-{i}.png"), full_page=True
            )
        page.context.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, "rep_" + rep.when, rep)
