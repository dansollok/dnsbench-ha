"""Browser tests through an Ingress-like proxy with a random path prefix."""

import csv
import io
import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from dnsbench.devtools.fakedns import Behavior, FakeDNSServer, FakeDNSThread
from tests.e2e.conftest import ARTIFACTS

pytestmark = pytest.mark.e2e


def add_server(page, name, srv):
    page.click("#tab-setup")
    page.fill("#add-name", name)
    page.fill("#add-addr", f"{srv.host}:{srv.port}")
    page.click("button:text-is('Add server')")
    page.wait_for_selector(f".ep-list >> text={name}")


def run_and_wait(page, profile="standard", timeout=90_000):
    page.select_option("#profile", profile)
    page.click("#run-btn")
    page.wait_for_selector("dialog[open] >> text=Start benchmark")
    page.click("dialog[open] button.primary")
    page.wait_for_selector("#stop-btn:enabled", timeout=10_000)
    page.wait_for_selector("#run-btn:enabled", timeout=timeout)
    assert "Last run completed" in page.inner_text("#progress-text")


def shot(page, name):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS / f"{name}.png"), full_page=True)


def no_horizontal_overflow(page, width):
    sw = page.evaluate("document.documentElement.scrollWidth")
    assert sw <= width + 1, f"page is {sw}px wide at {width}px viewport"
    # Font metrics differ between machines (CI showed a 23 px overflow that the
    # dev box did not). Widen monospace text by 40 % so the check does not
    # depend on which fonts happen to be installed.
    sw = page.evaluate(
        """() => {
            const els = [...document.querySelectorAll('.mono, code')];
            els.forEach((e) => { e.style.fontSize = '1.3em'; e.style.letterSpacing = '0.1em'; });
            const w = document.documentElement.scrollWidth;
            els.forEach((e) => { e.style.fontSize = ''; e.style.letterSpacing = ''; });
            return w;
        }"""
    )
    assert sw <= width + 1, f"page is {sw}px wide at {width}px with wider monospace"


def test_full_flow_desktop(stack, new_page):
    fx = stack["fixtures"]
    page = new_page()
    page.goto(stack["url"])
    page.wait_for_selector("text=No DNS servers yet")
    assert "Measuring from" in page.inner_text("#measured-from")
    shot(page, "desktop-light-empty")

    add_server(page, "Fast fixture", fx["fast"])
    # Import two more, plus an invalid line and a duplicate.
    page.click("text=Import several (one per line)")
    page.fill(
        "#import-text",
        f"Slow fixture, 127.0.0.1:{fx['slow'].port}\n"
        f"Lossy fixture, 127.0.0.1:{fx['lossy'].port}\n"
        f"127.0.0.1:{fx['fast'].port}\nnot-an-address\n",
    )
    page.click("button:text-is('Import')")
    page.wait_for_selector(".ep-list >> text=Lossy fixture")
    page.wait_for_selector("#import-report >> text=Line 4")
    expect(page.locator(".ep-list .ep")).to_have_count(3)

    run_and_wait(page)
    rows = page.locator(".rows .row")
    assert rows.count() == 3
    assert "Fast fixture" in rows.nth(0).inner_text()
    assert "fastest" in rows.nth(0).inner_text()
    assert "not ranked" in page.locator(".row", has_text="Lossy fixture").inner_text()
    assert "100 %" in page.inner_text("#progress-text")
    shot(page, "desktop-light-benchmark")

    # Reload keeps the finished run.
    page.reload()
    page.wait_for_selector(".rows .row >> text=Fast fixture")
    assert page.locator(".rows .row").count() == 3

    # Metric and fixed scale with clipping.
    page.select_option("#metric", "p95")
    page.select_option("#scale", "25")
    page.wait_for_selector("text=beyond scale")

    # Details: sort and export.
    page.click("#tab-details")
    page.click("button[data-sort=median_ms]")
    assert page.get_attribute("th:has(button[data-sort=median_ms])", "aria-sort") == "ascending"
    page.click("button[data-sort=median_ms]")
    assert page.get_attribute("th:has(button[data-sort=median_ms])", "aria-sort") == "descending"
    with page.expect_download() as dl:
        page.click("a:text-is('JSON')")
    data = json.loads(Path(dl.value.path()).read_text())
    assert data["format"] == "dnsbench-export"
    assert len(data["results"]) == data["run"]["planned"] == 300
    with page.expect_download() as dl2:
        page.click("a:text-is('CSV')")
    rows_csv = list(csv.DictReader(io.StringIO(Path(dl2.value.path()).read_text())))
    assert len(rows_csv) == 300
    lat = {r["seq"]: r["latency_ms"] for r in data["results"]}
    for r in rows_csv[:20]:
        if r["latency_ms"]:
            assert float(r["latency_ms"]) == pytest.approx(lat[int(r["seq"])])
    shot(page, "desktop-light-details")

    page.click("#tab-concl")
    page.wait_for_selector("text=Fast fixture was fastest")
    page.wait_for_selector("text=Lossy fixture was not ranked. It had the lowest median")
    shot(page, "desktop-light-conclusions")

    # History: replay and compare.
    page.click("#tab-history")
    page.click("button:text-is('Replay')")
    page.click("dialog[open] button.primary")
    page.wait_for_selector("text=Replay started.")
    page.wait_for_selector("#run-btn:enabled", timeout=90_000)
    assert "completed" in page.inner_text("#progress-text")
    page.click("#tab-history")
    boxes = page.locator("table input[type=checkbox]")
    expect(boxes).to_have_count(2)
    boxes.nth(0).check()
    boxes.nth(1).check()
    page.click("text=Compare selected")
    page.wait_for_selector("#compare >> text=Comparison")
    expect(page.locator("#compare tbody tr")).to_have_count(3)
    assert "Different workloads" not in page.inner_text("#compare")
    expect(page.locator("table tbody td", has_text="running")).to_have_count(0)
    shot(page, "desktop-light-history")

    # Delete with confirmation.
    page.locator("button:text-is('Delete')").first.click()
    page.click("dialog[open] button.danger")
    page.wait_for_selector("text=Run deleted.")
    expect(page.locator("table input[type=checkbox]")).to_have_count(1)

    # Keyboard: tabs move with arrow keys and focus is visible.
    page.focus("#tab-history")
    page.keyboard.press("ArrowRight")
    assert page.get_attribute("#tab-setup", "aria-selected") == "true"
    assert page.evaluate("document.activeElement.id") == "tab-setup"
    assert page.console_errors == []


def test_stop_interrupted_session_and_reload(stack, new_page):
    fx = stack["fixtures"]
    page = new_page()
    page.goto(stack["url"])
    add_server(page, "Fast fixture", fx["fast"])
    add_server(page, "Dead fixture", fx["dead"])
    page.select_option("#profile", "standard")
    page.click("#run-btn")
    page.click("dialog[open] button.primary")
    page.wait_for_selector("#stop-btn:enabled")
    page.wait_for_selector(".badge.live")
    # Close the browser mid-run; the run continues on the server.
    page.context.close()
    page2 = new_page()
    page2.goto(stack["url"])
    page2.wait_for_selector("#stop-btn:enabled")
    assert "Measuring" in page2.inner_text("#progress-text")
    page2.click("#stop-btn")
    page2.wait_for_selector("#run-btn:enabled", timeout=15_000)
    assert "stopped" in page2.inner_text("#progress-text")
    page2.reload()
    page2.wait_for_selector("text=stopped")
    page2.click("#tab-concl")
    page2.wait_for_selector("text=No overall winner")
    page2.wait_for_selector("text=The run did not complete")
    assert page2.console_errors == []


def test_all_servers_down(stack, new_page):
    fx = stack["fixtures"]
    page = new_page()
    page.goto(stack["url"])
    add_server(page, "Dead fixture", fx["dead"])
    run_and_wait(page, profile="quick", timeout=60_000)
    page.wait_for_selector(".badge.bad >> text=no answers")
    assert "10 timeouts" in page.inner_text(".rows")
    page.click("#tab-concl")
    page.wait_for_selector("text=No overall winner")
    page.click("#tab-details")
    page.wait_for_selector("text=Failed every lookup")
    assert page.console_errors == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width,height", [(375, 812), (1280, 900)])
def test_layout_themes_xss_and_long_ipv6(stack, new_page, scheme, width, height):
    fx = stack["fixtures"]
    page = new_page(width=width, height=height, scheme=scheme)
    page.goto(stack["url"])
    page.wait_for_selector("text=No DNS servers yet")
    no_horizontal_overflow(page, width)
    evil = '<img src=x onerror="alert(1)">'
    add_server(page, evil, fx["fast"])
    page.fill("#add-name", "Very long IPv6 resolver name for layout testing purposes")
    page.fill("#add-addr", "[2001:db8:ffff:ffff:ffff:ffff:ffff:fff1]:65535")
    page.click("button:text-is('Add server')")
    page.wait_for_selector("text=[2001:db8:ffff:ffff:ffff:ffff:ffff:fff1]:65535")
    assert page.locator("img[src=x]").count() == 0
    no_horizontal_overflow(page, width)
    # Disable the unreachable IPv6 endpoint and run on the fixture only.
    page.locator(".ep", has_text="Very long IPv6").locator("input[type=checkbox]").uncheck()
    page.wait_for_timeout(300)
    run_and_wait(page, profile="quick", timeout=60_000)
    assert page.locator("#bench .row-name", has_text=evil).count() == 1
    assert page.locator("img[src=x]").count() == 0
    no_horizontal_overflow(page, width)
    tag = f"{'mobile' if width < 500 else 'desktop'}-{scheme}"
    shot(page, f"{tag}-benchmark-quick")
    for tab in ("details", "concl", "history", "setup"):
        page.click(f"#tab-{tab}")
        page.wait_for_timeout(300)
        if tab != "details":  # wide tables scroll inside their own container
            no_horizontal_overflow(page, width)
        if width < 500:
            shot(page, f"{tag}-{tab}")
    # Theme toggle cycles and persists.
    page.click("#theme-btn")
    assert re.search("Theme", page.get_attribute("#theme-btn", "aria-label"))
    assert page.console_errors == []


def test_preview_consent_and_small_pool(stack, new_page):
    fx = stack["fixtures"]
    page = new_page()
    page.goto(stack["url"])
    add_server(page, "Fast fixture", fx["fast"])
    page.uncheck("label:has-text('Use the built-in list') input")
    page.check("label:has-text('Add my own names') input")
    page.fill("#custom-domains", "\n".join(f"h{i}.example.org" for i in range(40)))
    page.click("text=Save domain options")
    page.wait_for_selector("text=Options saved.")
    page.select_option("#profile", "extended")
    page.click("#run-btn")
    page.wait_for_selector("dialog[open] >> text=Not enough names")
    page.click("dialog[open] button.primary")
    page.wait_for_selector("dialog[open] >> text=Start benchmark")
    assert "Destinations" in page.inner_text("dialog[open]")
    page.click("dialog[open] button:text-is('Cancel')")
    assert page.console_errors == []


def test_typing_in_setup_survives_polling(stack, new_page):
    """Status polling must never rebuild the Setup forms while the user types.

    Regression: the page redrew the active tab on every poll (5 s idle, 1 s
    during a run), so a half-typed server address was wiped.
    """
    fx = stack["fixtures"]
    page = new_page()
    page.goto(stack["url"])
    page.click("#tab-setup")
    # Idle: type slowly across more than one 5 s poll.
    page.locator("#add-name").press_sequentially("Rout", delay=50)
    page.wait_for_timeout(5_500)
    page.locator("#add-name").press_sequentially("er", delay=50)
    assert page.input_value("#add-name") == "Router"
    page.fill("#add-name", "")
    add_server(page, "Dead fixture", fx["dead"])
    # Active run: polls every second. Start it, then type on the Setup tab.
    page.click("#run-btn")
    page.click("dialog[open] button.primary")
    page.wait_for_selector("#stop-btn:enabled")
    page.click("#tab-setup")
    addr = f"{fx['fast'].host}:{fx['fast'].port}"
    page.locator("#add-name").press_sequentially("Fast fixture", delay=150)
    page.locator("#add-addr").press_sequentially(addr, delay=150)
    page.locator("#custom-domains").press_sequentially("example.org", delay=150)
    assert page.input_value("#add-name") == "Fast fixture"
    assert page.input_value("#add-addr") == addr
    assert page.input_value("#custom-domains") == "example.org"
    assert page.evaluate("document.activeElement.id") == "custom-domains"
    page.click("#stop-btn")
    page.wait_for_selector("#run-btn:enabled", timeout=15_000)
    assert page.console_errors == []


def test_popular_resolvers_button_and_server_limit(stack, new_page):
    """Adds presets only; never starts a run, so nothing is sent to them."""
    page = new_page()
    page.goto(stack["url"])
    page.click("#tab-setup")
    page.click("button:text-is('+ 1.1.1.1')")
    page.wait_for_selector("button:text-is('Add 9 popular resolvers')")
    page.click("summary:has-text('Import several')")
    page.fill("#import-text", "\n".join(f"Own {i}, 10.9.8.{i}" for i in range(1, 10)))
    page.click("button:text-is('Import')")
    page.wait_for_selector(".ep-list >> text=Own 9")
    page.click("#add-popular")
    page.wait_for_selector("button:text-is('Popular resolvers added')")
    # 1 + 9 + 9 servers, but only 16 may be ticked for one run.
    assert page.locator(".ep-list input[type=checkbox]").count() == 19
    assert page.locator(".ep-list input[type=checkbox]:checked").count() == 16
    assert page.is_disabled("#add-popular")
    assert page.console_errors == []


@pytest.mark.parametrize("width", [1280, 375])
def test_twelve_servers_compared(stack, new_page, width):
    servers = [FakeDNSServer(default=Behavior(delay_ms=2 + 3 * i)) for i in range(12)]
    with FakeDNSThread(servers):
        page = new_page(width=width)
        page.goto(stack["url"])
        page.click("#tab-setup")
        page.click("summary:has-text('Import several')")
        text = "\n".join(f"TEST resolver {i + 1}, {s.host}:{s.port}" for i, s in enumerate(servers))
        page.fill("#import-text", text)
        page.click("button:text-is('Import')")
        page.wait_for_selector(".ep-list >> text=TEST resolver 12")
        run_and_wait(page)
        page.click("#tab-bench")
        page.wait_for_selector(".badge >> text=fastest")
        assert page.locator(".rows .row").count() == 12
        for tab in ("bench", "details", "concl"):
            page.click(f"#tab-{tab}")
            page.wait_for_timeout(300)
            no_horizontal_overflow(page, width)
            shot(page, f"twelve-{tab}-{width}")
        assert page.console_errors == []
