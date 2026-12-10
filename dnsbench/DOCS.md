# DNSBench

DNSBench measures how fast and how reliably DNS resolvers answer **from your
Home Assistant host**. It never changes any DNS setting.

## Getting started

1. Open **DNSBench** in the sidebar.
2. Go to **Setup** and add your own resolvers, for example your router
   (`192.168.1.1`), a Pi-hole or Unbound (`192.168.1.53`, or
   `[fd00::53]:5353` for IPv6 with a port). You can import one per line.
3. Optionally add public resolvers (Cloudflare, Google, Quad9, OpenDNS, AdGuard and
   more, or ten popular ones with one button). Each entry
   shows its filtering profile. Nothing is added for you.
4. Pick a profile and press **Run**. The start dialog lists every address that
   will receive queries, the number of lookups and the estimated time.
5. Watch the bars fill in. You may close the browser; the run continues.

| Profile | Names | Lookups with 4 servers and A |
| --- | --- | --- |
| Quick | 10 | 80 (indicative only, no winner) |
| Standard | 50 | 400 |
| Extended | 150 | 1 200 |

## Reading the result

Each resolver gets one row with three thin bars on a shared axis that starts at
0 ms. **Shorter is faster.**

- **First lookup (green)**: each name is asked once per resolver. The
  resolver may already have the answer cached from normal use.
- **Repeat (red)**: the same name again about one second later. Usually a
  cache effect; DNSBench does not claim a certain cache hit.
- **Negative (blue, optional)**: unique, non-existent names under a test zone
  you control. Off unless you enter such a zone.

Errors are shown next to the bars (timeouts, SERVFAIL, NODATA …). Use the
**Value** menu for median, p95 or mean and **Scale** for a fixed axis; values
beyond a fixed scale are marked.

**Conclusions** names a winner only when the run completed, a resolver had at
least 30 lookups and at least 98 % success, and at least two such resolvers
answered at least 30 of the same names. A fast resolver that drops answers is
not recommended and the page says why. Differences smaller than
max(1 ms, 5 % of the best median) are marked as a close race.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `log_level` | `info` | `debug`, `info`, `warning` or `error`. |

Everything else (servers, names, record types, transport, negative test zone,
how many runs to keep) is set in the app's **Setup** tab and stored in `/data`.

## Things to know

- Results describe the network path of the Home Assistant host. Other devices
  may see different results.
- `127.0.0.1` and `::1` are the app's own container, not the host.
- Some routers and ISPs intercept all traffic to port 53. Then every resolver
  answers through the same box and they all look alike.
- A local resolver that forwards to a public one shares that upstream's
  cache: First lookups may be fast because the upstream already knew the
  answer.
- Your own domain names are only sent to public resolvers after you confirm
  it for that run.

## Privacy

No telemetry, no external downloads, no access to Home Assistant data. Queries
go only to the addresses you selected. Exports can be anonymised.

## Help

Open an issue at https://github.com/dansollok/dnsbench-ha/issues and attach an
**anonymised** export if possible.

## Licence

MIT. See the `LICENSE` file in the repository.
