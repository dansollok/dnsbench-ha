# Developer guide

## Layout

```
repository.yaml              Home Assistant app repository
dnsbench/                    the app folder = Docker build context = Python project
  config.yaml Dockerfile     app definition (locally built, no published image)
  requirements.lock          hash-pinned runtime wheels (exported from uv.lock)
  DOCS.md README.md CHANGELOG.md icon.png logo.png translations/en.yaml
  src/dnsbench/
    wire.py                  one logical lookup on the wire (UDP, TCP fallback, timing)
    plan.py                  seeded workload plan (algorithm version 1)
    scheduler.py             clock-free dispatcher + virtual-clock simulation
    stats.py analysis.py     statistics, pairs, recommendation, conclusions
    storage.py               SQLite (schema version, migrations, immutable snapshot)
    service.py               run ownership: thread + loop, writer thread, stop, status
    api.py                   FastAPI routes, IP allowlist, CSRF, security headers
    export.py                CSV/JSON (formula-safe) and anonymisation
    domains.py endpoints.py  input normalisation, presets, built-in list
    web/static/              index.html, app.css, app.js (no build step, no CDN)
    devtools/                fakedns (test DNS server), demo (UI with TEST fixtures)
  tests/                     unit, integration, e2e (Playwright), container
tools/render_images.py       renders icon.png and logo.png from the SVG mark
tools/check_domains.py       opt-in: checks the built-in names on public resolvers
```

Engine, storage, API and UI are separate layers. One process owns the queue;
the same engine runs in tests and in the app.

## Commands

| Command | What it does |
| --- | --- |
| `make setup` | `uv sync --frozen` and Chromium for Playwright |
| `make lint` | ruff format check, ruff lint, mypy `--strict`, JS syntax check |
| `make test` | unit + integration tests; fails below 90 % branch coverage of the engine and statistics |
| `make ha-check` | validates `repository.yaml`, `config.yaml`, translations, images, versions |
| `make lock-check` | `uv.lock` up to date and `requirements.lock` matches it |
| `make wheels-check` | every pinned wheel exists for musllinux aarch64 and x86_64 with matching hashes |
| `make e2e` | Playwright tests through an Ingress-like proxy with a random prefix |
| `make container-test` | builds the native image and tests it on an `--internal` Docker network with fixture DNS containers and a volume (start, DNS, UI, restart, SIGTERM) |
| `make verify` | all of the above; fails if any of them cannot run |
| `make public-smoke` | optional, opt-in: a few lookups against 1.1.1.1, 9.9.9.9 and 8.8.8.8 |
| `make demo` | app on http://127.0.0.1:8765/ with labelled TEST fixtures and fast limits |
| `make lock` | update `uv.lock` and re-export `requirements.lock` |

Requirements: [uv](https://docs.astral.sh/uv/), GNU make, bash, Docker (for
`container-test`). Python 3.13 is installed by uv. Standard tests send no
packets outside 127.0.0.1.

## Local isolation

The dev server and `make demo` bind to 127.0.0.1 and only accept 127.0.0.1.
Tests use temporary data directories. Nothing talks to a production Home
Assistant, router or DNS setting.

## Architecture notes

- `Dispatcher` holds all load rules and is driven by a real clock in
  `service.py` and by a virtual clock in `scheduler.simulate` (tests and the
  time estimate).
- Measurement runs in a dedicated thread with its own asyncio loop. HTTP
  requests are handled on uvicorn's loop; SQLite writes go through a
  single-thread executor. This keeps HTTP and DB work out of packet timing.
- Stop is idempotent: it waits until the runner loop has dropped all pending
  lookups (no new lookup can start), then in-flight lookups are cancelled and
  sockets closed. Finished results are kept.
- On start-up every unfinished run becomes `interrupted`.
- Writes require the per-process CSRF token embedded in the page, a JSON body
  and no cross-site `Sec-Fetch-Site`. CSP forbids inline scripts and styles.

## Adding a database migration

Append a function to `MIGRATIONS` in `storage.py` with the next version
number. Each step runs in its own transaction; never use `executescript`
inside a migration (it commits). Add a test that migrates a database from the
previous version.

## Releasing

See [release-checklist.md](release-checklist.md). Bump the version in
`dnsbench/config.yaml`, `dnsbench/pyproject.toml`,
`dnsbench/src/dnsbench/__init__.py` and `dnsbench/CHANGELOG.md`
(`make ha-check` checks that they agree).
