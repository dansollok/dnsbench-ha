# DNSBench progress log

Resume: read this file, `CLAUDE.md`, `DNSBENCH-PLAN.md` (work order, untracked),
`git log --oneline`, `git diff`, then continue at the first unchecked item.

Branch: `feat/v0.1.0` (local; push/release need separate approval).

## Milestones

- [x] M0 Distribution path and technology (docs/distribution.md)
- [x] M1 Vertical slice: two local DNS fixtures, real packets, median, web page, order swaps
- [x] M2 Measurement protocol (servers, domains, series, scheduling, wire, stats, ranking)
- [x] M3 API, history, persistence, export
- [x] M4 UI (benchmark, details, conclusions, history, setup) + Playwright e2e
- [x] M5 HA packaging, Makefile, CI, container tests, docs, screenshots
- [x] M6 Review, clean-checkout verify (owner-side items below remain)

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
- Licence: MIT, chosen by the owner 2026-12-09 (`LICENSE`).
- Replay re-asks consent when custom names go to public resolvers.
- Anonymised export masks non-preset names, addresses and ports, own names,
  test zone, answers and error details.
- aarch64 is not built locally (registering QEMU binfmt would change the shared
  host kernel); wheels are verified with `make wheels-check`, CI builds it.

## Test log

(commands and results are appended below)

- 2026-12-09 `cd dnsbench && uv run pytest -q` → 83 passed (wire, plan/scheduler
  virtual clock, stats/ranking, API/service/storage/export with local fixtures).
- 2026-12-09 clean clone of `feat/v0.1.0` (6b7229e), `make setup && make verify`
  → exit 0: ruff/mypy strict/JS check clean; lock fresh; 15/15 wheels for
  aarch64 and x86_64; 132 unit+integration passed; coverage 93 % total,
  engine+stats 97 % (gate 90 %); HA config 7 passed; e2e 8 passed;
  container 2 passed (amd64 image).
- Not run: public smoke (opt-in), aarch64 image run, real Home Assistant.
- Resource check: Extended 2700 lookups 3.4 s, peak RSS 57 MiB, no fd/thread
  leaks after 5 stops; container 41.5 MiB after Standard. Dispatcher CPU for a
  16-server × 150-name × A+AAAA × 3-series plan (14 400 lookups): 0.35 s.
- 2026-12-09 CI on GitHub: first run (d1060ed) failed in e2e (375 px overflow
  from a long IPv6 address with the runner's fonts); fixed in aa163b8, CI green
  (lint/tests, e2e, container amd64 + aarch64 emulated build).
- 2026-12-09 tag `v0.1.0` (aa163b8) and GitHub pre-release published
  (owner approval).
- 2026-12-10 0.1.1 (3524615): Setup inputs were cleared by status polling
  (reported by the owner from a real install). Fixed with an e2e regression
  test. 132 unit/integration, 7 HA config, 9 e2e, 2 container passed; CI green.
  Tag `v0.1.1` and GitHub pre-release published (owner approval).
- 2026-12-10 0.2.0 (a08974d): 1666 built-in names, 11 public providers, button
  for ten popular resolvers. `make verify` exit 0: 133 unit/integration, 7 HA
  config, 12 e2e, 2 container passed; CI green. One real Standard run against
  the ten popular resolvers completed. IPv6 presets not tested (no IPv6 here).
  Tag `v0.2.0` and GitHub pre-release published (owner approval).

## Next action

Open: complete the HA lab test (docs/ha-lab.md) on a real Home Assistant.
