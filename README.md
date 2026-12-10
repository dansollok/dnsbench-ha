# DNSBench for Home Assistant

DNSBench is a Home Assistant **app** (formerly called add-on) that compares DNS
resolvers from the network your Home Assistant host is on. Add your router,
Pi-hole or Unbound, optionally pick from 11 public DNS providers, press **Run**
and see both speed and stability. The test runs on the server; you can close
the browser while it runs.

![Benchmark view](docs/screenshots/benchmark-light.png)

*All screenshots show deterministic local **test fixtures** (fake DNS servers
with fixed delays on 127.0.0.1), not real measurements.*

> Status: **0.1.0, experimental.** Tested locally (unit, integration, browser
> and container tests). It has not yet been verified on a real Home Assistant
> installation, see [docs/ha-lab.md](docs/ha-lab.md).

## Install

[![Add the DNSBench app repository to your Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdansollok%2Fdnsbench-ha)

The button opens your own Home Assistant and asks to add this repository;
then continue with step 3. Or add it by hand:

1. In Home Assistant open **Settings → Apps → Install app**.
2. Open the menu **⋮ → Repositories**, add
   `https://github.com/dansollok/dnsbench-ha` and close the dialog.
3. Find **DNSBench** in the list, open it and press **Install**. Your Home
   Assistant builds the app locally (amd64 or aarch64); this takes a few
   minutes on small devices.
4. Press **Start**, enable **Show in sidebar** if you like, then **Open Web UI**.

DNSBench is not listed in the Home Assistant Marketplace, and adding it there
by GitHub link does not work: the Marketplace does not install apps. Use the
button or the steps above. See [docs/distribution.md](docs/distribution.md).

## What it measures

| Series | How | Meaning |
| --- | --- | --- |
| First lookup (green) | Each name once per resolver | Realistic mix; the resolver may already have the answer |
| Repeat (red) | Same name and type ~1 s later | Likely cache effect; not a proven cache hit |
| Negative (blue, optional) | Unique non-existent names under **your** test zone | Speed of NXDOMAIN answers |

A resolver is only recommended when the run completed and it answered at
least 98 % of at least 30 lookups. Qualified resolvers are compared on names
they all answered, by median and then p95. Full details:
[docs/methodology.md](docs/methodology.md).

| | |
| --- | --- |
| ![Conclusions](docs/screenshots/conclusions.png) | ![Mobile, dark theme](docs/screenshots/mobile-dark.png) |

## Documentation

- [Methodology](docs/methodology.md): how lookups are planned, timed and ranked
- [Privacy](docs/privacy.md): what is sent where, and what is stored
- [Troubleshooting](docs/troubleshooting.md): interception, IPv6, timeouts and more
- [Developer guide](docs/development.md): architecture, commands, tests
- [Home Assistant lab procedure](docs/ha-lab.md): manual verification on a real install
- [Release checklist](docs/release-checklist.md)
- [App documentation](dnsbench/DOCS.md) (shown in Home Assistant) and
  [changelog](dnsbench/CHANGELOG.md)

## Development quick start

```bash
make setup     # uv sync + Chromium for Playwright
make demo      # UI with TEST fixtures on http://127.0.0.1:8765/
make verify    # lint, types, tests, coverage gate, browser and container tests
```

## Licence

[MIT](LICENSE).
