# Methodology

This page describes exactly what DNSBench 0.1.0 does (algorithm version 1).

## Where the measurement happens

All queries are sent by the app container on the Home Assistant host. The
result describes **that host's network path** to each resolver: the Docker
bridge of the Supervisor, the host's network interface, your LAN, your router
and beyond. Phones and laptops on Wi-Fi may see different numbers.

DNSBench sends queries **directly** to each selected IP address. It does not
use the system resolver, the Supervisor's DNS plugin or any client cache.

Things that can change the meaning of the result:

- **DNS interception.** Some routers and ISPs redirect all traffic to port 53
  to their own resolver. Then "Cloudflare" and "Google" are both answered by
  that box and look alike. Hints: near-identical latency for every public
  resolver, or answers that differ from what the provider would give.
- **Shared upstream cache.** A Pi-hole or router that forwards to, say,
  1.1.1.1 shares Cloudflare's cache. A First lookup through the Pi-hole can be
  fast because Cloudflare already knew the answer.
- **Local forwarding.** A local resolver adds its own processing and cache.
  Repeat timings through it mostly show its local cache.
- **Loopback.** `127.0.0.1` and `::1` are the app's container, not the host.

## Servers and names

- Endpoints are IP addresses (IPv4 or IPv6) with an optional port, normalised
  and de-duplicated by (address, port). IPv6 with a port is written
  `[2001:db8::1]:5353`. Multicast, unspecified, broadcast, reserved and IPv6
  link-local addresses are refused. There is no subnet scanning.
- Presets: Cloudflare, Google, Quad9, OpenDNS, AdGuard DNS, CleanBrowsing,
  Control D, DNS4EU, Gcore, DNS.SB and DNS.WATCH, plus variants of five of them
  with the opposite filtering. Addresses, filtering and the provider page they
  were verified on (2026-12-10) are in `dnsbench/src/dnsbench/endpoints.py`.
  Only services that answer plain DNS on port 53 are included. Nothing is
  added automatically; one button adds ten popular resolvers.
- Resolvers that filter answer some names with a block address or NXDOMAIN.
  Compare speed, but remember that they do not do the same job.
- The built-in list has 1666 hand-picked names (429 Danish, 359 Nordic, 878
  global). Two Standard runs on the full list share only one or two of their 50
  names on average, so repeated runs are not just measuring a cache your
  earlier run filled. Every name had an A record on eleven public resolvers on
  2026-12-10 (`tools/check_domains.py`). The list is in `dnsbench/src/dnsbench/data/domains.txt`, with its origin noted in
  the file. Your own names are normalised (trim, lower case, IDNA/UTS-46,
  label ≤ 63 and name ≤ 253 characters), de-duplicated, and invalid lines are
  reported with a reason.

## Workload plan (seeded, reproducible)

1. A new run gets a new random seed (52 bits). `random.Random(seed)` drives
   everything below.
2. A permutation of the servers is drawn.
3. Names are drawn **without replacement** from the selected pool: Quick 10,
   Standard 50, Extended 150. If the pool is too small you are offered an
   explicitly smaller test.
4. For the i-th name the server order is the permutation rotated by `i mod S`,
   so over S names every server is asked first exactly once.
5. Per name: First lookups (per type, servers in rotated order), then Repeat
   lookups, then Negative lookups if enabled.
6. Negative labels are `dnsbench-<seed>-<i>-<type>.<your zone>`: unique per
   name and type, identical for every server.

Every server receives exactly the same questions. The run stores the seed, the
algorithm version, the actual name list and order, and an immutable snapshot
of the configuration. **Replay** reuses all of it; caches and network
conditions may have changed since. Logical lookups =
names × types × servers × (2, or 3 with Negative). Limits: 16 servers and
20 000 lookups per run.

## Scheduling and load limits

A single dispatcher (no clock, no I/O, also used by the tests with a virtual
clock) decides what may start:

- at most **1** active lookup per server and **8** overall;
- at most **2** starts per second per server and **12** per second overall;
- First and Negative lookups start in plan order, but a server that is busy
  with a lookup in flight is skipped, so a slow or dead server holds back only
  its own queue;
- a Repeat may start **1 s** after its own First lookup finished (also after a
  failed First). The actual gap is recorded.

Only one run can be active. Nothing runs automatically at start-up.

## One lookup on the wire

- A recursive query (RD=1) with EDNS0 (payload 1232, no DO bit), the same for
  every server.
- UDP by default. A truncated answer (TC=1) is retried once over TCP **within
  the same 2 s deadline**; it counts as one logical lookup with the total time
  and is marked as a fallback. There are no hidden retries. With TCP selected,
  every lookup opens a new connection and the set-up time is included.
- Timing: `time.perf_counter_ns()` (monotonic, high resolution) from just
  before the first packet is sent until a validated answer is received. Queue
  time, throttling, database and UI work are outside the measurement. The UTC
  wall-clock start time is stored separately. The measurement runs in its own
  thread and event loop; database writes go through a separate writer thread.
- Validation: source address and port, message ID, QR flag and question must
  match. Other packets are counted as invalid and ignored until the deadline.
- The answer section is followed through CNAMEs (at most 16, loops are
  flagged). RCODE, TTL of the relevant RRset, record count, transport, fallback
  and packet count are stored. Different valid CDN addresses are all accepted.
- Answers of `0.0.0.0`, `::` or loopback are flagged as "possible block"
  without guessing why.

Statuses: `noerror` (with data), `nodata`, `nxdomain`, `servfail`, `refused`,
`rcode_other`, `timeout`, `network_error`, `invalid`.

## Statistics

Per endpoint, series and type: planned, attempted, usable, errors, NODATA,
timeouts, response %, success %, min, median, mean, p95 and max.

- **Response %** counts matching DNS responses of any RCODE, including SERVFAIL.
- **Success** means NOERROR with relevant data for First and Repeat, and the
  expected NXDOMAIN for Negative. NODATA is shown separately and can be
  legitimate for AAAA.
- Only successful lookups feed the latency distribution. Timeouts never get a
  latency value (no zeroes). Error answers keep their latency for
  troubleshooting.
- Median: mean of the two middle values for an even count. p95: nearest rank,
  the value at rank ⌈0.95·n⌉. For 1…20 ms that gives median 10.5 and p95 19.
  Computed at full precision. Fewer than 20 observations are marked.
- Empty series show a dash.
- **Cache effect**: First and Repeat form pairs. The median of the paired
  differences (First − Repeat) over complete pairs (both successful) is shown,
  with the number of pairs, pairs after a failed First and TTL-0 answers.

## Recommendation

Default basis: **First lookup, type A** (or the selected positive type).

1. The run must be completed.
2. A resolver qualifies with **≥ 30 attempts** and **≥ 98 % success**.
   Excluded resolvers are listed with the reason.
3. Qualified resolvers are compared on the names **all** of them answered
   successfully (at least 30), by median and then p95. This comparison basis
   is shown separately from the overall measurements.
4. With fewer than two qualified resolvers, or fewer than 30 common names,
   there is no overall winner. Quick runs are indicative only.
5. Differences below **max(1 ms, 5 % of the best median)** are marked as a
   close race. That is a practical threshold, not a significance test.

A resolver that is fast but loses answers can never win: a 2 ms server with
20 % loss is excluded in favour of a stable 20 ms one (tested).

Speed is one factor. Filtering, privacy policy and DNSSEC validation may
matter more for your choice.

## Negative lookups

Only under a zone **you** control, entered in Setup, without wildcard records.
DNSBench never generates random names under other people's zones. Results can
be affected by negative caching (RFC 2308) and by DNSSEC aggressive negative
caching (RFC 8198). Wildcard or synthesised answers and unexpected RCODEs are
flagged.
