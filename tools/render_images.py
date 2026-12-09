"""Render dnsbench/icon.png (128x128) and dnsbench/logo.png (250x100) from our own SVG.

    cd dnsbench && uv run python ../tools/render_images.py
"""

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MARK = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="{s}" height="{s}">
<rect x="1" y="1" width="30" height="30" rx="8" fill="#14213d"/>
<rect x="7" y="9" width="18" height="3" rx="1.5" fill="#40c057"/>
<rect x="7" y="14.5" width="8" height="3" rx="1.5" fill="#fa5252"/>
<rect x="7" y="20" width="13" height="3" rx="1.5" fill="#4dabf7"/></svg>"""
PAGE = """<!doctype html><html><head><style>
html,body{{margin:0;background:transparent}}
.logo{{display:flex;align-items:center;gap:10px;width:250px;height:100px;
font:700 34px system-ui,Arial,sans-serif;color:#3d6cb9;letter-spacing:-.5px}}
</style></head><body>{body}</body></html>"""


def main() -> None:
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 128, "height": 128})
        pg.set_content(PAGE.format(body=MARK.format(s=128)))
        pg.locator("svg").screenshot(path=str(ROOT / "dnsbench" / "icon.png"), omit_background=True)
        pg.set_viewport_size({"width": 250, "height": 100})
        pg.set_content(PAGE.format(body=f'<div class="logo">{MARK.format(s=64)}DNSBench</div>'))
        pg.locator(".logo").screenshot(path=str(ROOT / "dnsbench" / "logo.png"),
                                       omit_background=True)
        b.close()


if __name__ == "__main__":
    main()
