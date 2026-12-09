# Changelog

All notable changes to this app. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.1.1] - 2026-12-09

### Fixed

- Text typed in Setup (for example a new server's name or address) was
  cleared after a few seconds, because the page redrew the Setup tab on every
  status poll. Setup is no longer redrawn by polling, and History only when a
  run starts, finishes or changes status.
- Long addresses (for example IPv6 with a port) no longer make the page wider
  than narrow phone screens.

## [0.1.0] - 2026-12-09

First usable release (experimental).

### Added

- Measurement engine: direct UDP DNS queries with TCP fallback on truncation
  within one 2 s deadline, monotonic timing, response validation (source, ID,
  question), CNAME following and RCODE/TTL recording.
- Three series: First lookup, Repeat (paired, cache effect) and optional
  Negative lookups under a test zone you control.
- Seeded, reproducible workloads with balanced server rotation; replay.
- Load limits: one active lookup per server, at most 8 overall, 2/s per
  server and 12/s in total; at most 16 servers and 20 000 lookups per run.
- Statistics (median, nearest-rank p95, mean, min, max, response and success
  rates) and a conservative recommendation with close-race marking.
- Curated list of 244 public domain names (Danish, Nordic, global).
- Web UI through Ingress: benchmark bars, details, conclusions, history,
  comparison, setup, light/dark themes, keyboard and screen-reader support.
- SQLite history under `/data` with retention (30 runs by default) and
  CSV/JSON export, optionally anonymised.
