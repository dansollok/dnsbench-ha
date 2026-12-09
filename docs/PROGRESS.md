# DNSBench progress log

Resume: read this file, `CLAUDE.md`, `DNSBENCH-PLAN.md` (work order, untracked),
`git log --oneline`, `git diff`, then continue at the first unchecked item.

Branch: `feat/v0.1.0` (local; push/release need separate approval).

## Milestones

- [x] M0 Distribution path and technology (docs/distribution.md)
- [x] M1 Vertical slice: two local DNS fixtures, real packets, median, web page, order swaps
- [x] M2 Measurement protocol (servers, domains, series, scheduling, wire, stats, ranking)
- [x] M3 API, history, persistence, export
- [ ] M4 UI
- [ ] M5 HA packaging, Makefile, CI, container tests
- [ ] M6 Review, docs, screenshots, report

## Decisions

- Own engine in Python 3.13 (dns-bench gives no raw data / cancel / ordering).
- App folder `dnsbench/` is also the Python project (build context = app folder).
- Locally built image (no `image:` key), base `ghcr.io/home-assistant/base-python:3.13-alpine3.24`.
- Engine runs in its own thread + event loop; DB writes in a writer thread,
  so HTTP and SQLite never delay packet receive timestamps.
- Repeat query for (server, name, type) is due `pause` (1.0 s) after that
  pair's First lookup finished; actual gap is recorded.
- First/Negative lookups start in plan order; a busy server is skipped so a
  dead server never blocks others (keeps the seeded rotation meaningful).
- CSRF: per-process token in the page + `X-DNSBench-CSRF` header, JSON only,
  `Sec-Fetch-Site` check; client IP allowlist (172.30.32.2 in HA).
- No licence file added: MIT proposed to owner (docs/distribution.md).

## Test log

(commands and results are appended below)

- 2026-12-09 `cd dnsbench && uv run pytest -q` → 83 passed (wire, plan/scheduler
  virtual clock, stats/ranking, API/service/storage/export with local fixtures).

## Next action

M4: build the UI in dnsbench/src/dnsbench/web/static (index.html, app.js, app.css),
then Playwright tests through an ingress-like proxy.
