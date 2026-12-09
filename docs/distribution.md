# Distribution path (M0)

Checked on **2026-12-09** against the official Home Assistant contributor
documentation. The old `developers.home-assistant.io/docs/apps/*` URLs now
redirect (HTTP 301) to `contributors.home-assistant.io/apps/*`. None of the
pages show a "last updated" date, so the check date above is the reference.

## Sources read

| Topic | URL |
| --- | --- |
| App configuration reference | https://contributors.home-assistant.io/apps/reference/configuration/ |
| App repositories | https://contributors.home-assistant.io/apps/guides/repository/ |
| Ingress | https://contributors.home-assistant.io/apps/guides/ingress/ |
| Dockerfile / base images | https://contributors.home-assistant.io/apps/guides/dockerfile/ |
| Presentation (icon, logo, DOCS, CHANGELOG) | https://contributors.home-assistant.io/apps/guides/presentation/ |
| Files and translations | https://contributors.home-assistant.io/apps/reference/files/ |
| Security guide | https://contributors.home-assistant.io/apps/guides/security/ |
| Security rating | https://contributors.home-assistant.io/apps/reference/security-rating/ |
| Testing | https://contributors.home-assistant.io/apps/guides/testing/ |
| Publishing | https://contributors.home-assistant.io/apps/guides/publishing/ |
| Marketplace | https://contributors.home-assistant.io/marketplace/ |
| Marketplace catalog | https://contributors.home-assistant.io/marketplace/guides/catalog/ |
| Base images | https://github.com/home-assistant/docker-base |
| Inspiration: dns-bench | https://github.com/qwerty541/dns-bench |

## Verified requirements for a Home Assistant App

- A Git repository with `repository.yaml` at the root (only `name` is
  required; `url` and `maintainer` are optional). Without a valid file the
  Supervisor ignores the repository. Apps are found in sub-folders at any depth;
  hidden folders and folders named `rootfs` are skipped.
- Each app folder has `config.yaml` with the required keys `name`, `version`
  (quoted string), `slug`, `description` and `arch`.
- Supported `arch` values are `amd64` and `aarch64`. `armhf`, `armv7` and
  `i386` are deprecated (accepted with a warning). We ship `amd64` and
  `aarch64` only.
- Without an `image` key the Supervisor **builds the app on the device** from
  the app folder's `Dockerfile`. That is the path for this first release, so we
  never reference an unpublished image.
- `build.yaml` is deprecated. Since Supervisor 2026.04.0 `BUILD_FROM` is no
  longer passed, so the `Dockerfile` must give `ARG BUILD_FROM` a default or use
  a fixed `FROM`. `BUILD_ARCH` and `BUILD_VERSION` are still passed.
- Base images: `ghcr.io/home-assistant/base-python:<py>-alpine<ver>`, multi-arch
  (amd64 and arm64/aarch64). We pin `3.13-alpine3.24`.
- Ingress: `ingress: true`, listen on `ingress_port` (default 8099), accept
  connections **only from 172.30.32.2**, use relative URLs, and read
  `X-Ingress-Path` if an absolute prefix is needed. User headers
  (`X-Remote-User-*`) can be trusted only with that source restriction and may
  be missing.
- Presentation: `icon.png` (square, 128×128 recommended), `logo.png`
  (about 250×100), `README.md` (shown before install), `DOCS.md`
  (Documentation tab), `CHANGELOG.md` (newest first) and
  `translations/en.yaml` with `configuration` and `network` keys.
- Security rating starts at 5; `ingress: true` gives +2; host networking,
  privileged capabilities, manager/admin API roles and `docker_api` lower it. A
  custom AppArmor profile adds +1. Our configuration (ingress, no ports, no
  host network, no API access, default AppArmor) should rate **7**.

## Decision: install from our own public app repository

Users add `https://github.com/dansollok/dnsbench-ha` under
*Settings → Apps → Install app → ⋮ → Repositories*, then install **DNSBench**.
The Supervisor builds the image locally on the device (amd64 or aarch64).
The publishing guide says locally built apps are slower to install and are
best for early versions; it recommends published images once people use the
app. A later release can add `image: ghcr.io/dansollok/dnsbench-ha-{arch}`
with the `home-assistant/builder` workflow. That needs separate approval
because it publishes images.

## Marketplace and catalog

- From Home Assistant 2026.11 the Marketplace is built in (Settings →
  Marketplace) and reads the HACS catalog (`hacs/default`).
- The Marketplace handles custom integrations, dashboard plugins, themes and
  template macros. The pages do **not** mention Home Assistant Apps or app
  repositories, and say AppDaemon apps and Python scripts are not handled.
- Conclusion: there is **no documented way to list a Home Assistant App in
  the Marketplace catalog**. The correct alternative is the app repository
  above. We do **not** create an empty HACS integration as a workaround, and
  we promise no listing anywhere. If Home Assistant documents app support in
  the catalog later, that needs a new check and the owner's decision.

## dns-bench (qwerty541) as inspiration

- Rust CLI, dual-licensed Apache-2.0 / MIT (files `LICENSE-APACHE`,
  `LICENSE-MIT`). It measures repeated queries for one domain per server
  (`--domain`, `--requests`, `--timeout`, `--protocol udp|tcp`,
  `--name-servers-ip v4|v6`, `--lookup-ip v4|v6`) and prints sorted aggregates
  as a table, JSON, XML or CSV.
- The README documents no per-request raw data, no cancellation API and no
  control over query order/interleaving across servers. Those are core
  requirements here (raw data per lookup, idempotent stop, seeded
  interleaving, rate limits).
- **Decision:** build our own engine in Python (asyncio + dnspython). No code
  is copied from dns-bench; it only informed the parameter names and the idea
  of offering well-known public resolvers. No licence obligations arise.

## Technology

Python 3.13, asyncio, dnspython, FastAPI/Starlette + uvicorn, SQLite (stdlib),
plain HTML/CSS/JS served locally (no CDN). pytest + Playwright for tests.
Dependencies are locked with `uv.lock` and exported to a hash-pinned
`requirements.lock` used by the container build.

## Licence

The repository has no licence. A licence must be chosen by the owner before
publication. Proposal: **MIT** (short, permissive, compatible with all
dependencies: dnspython ISC, FastAPI/Starlette/uvicorn BSD-3/MIT,
pydantic MIT). Recorded in the release checklist as an owner decision.
