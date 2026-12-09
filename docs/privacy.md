# Privacy

## What leaves your network

- DNS queries go **only** to the endpoint addresses you selected for a run. The
  start dialog lists every destination before anything is sent.
- The built-in names are public services. **Your own names** are sent to the
  selected endpoints too. If any selected endpoint is public, the app refuses to
  start until you confirm this for that run.
- Endpoints you add yourself that are public (not one of the presets) get a
  warning, because they receive every test name.
- Negative lookups use labels under a zone you control; nothing is generated
  under other people's domains.

## What the app never does

- No telemetry, analytics or update checks. The only dependency with a
  telemetry-sounding name, `opentelemetry-api` (pulled in by FastAPI), is the
  API package only: without an SDK and exporter it does nothing and sends
  nothing.
- No downloads at run time. The domain list ships with the app.
- No access to Home Assistant data: no Home Assistant or Supervisor API access,
  no reading of browser history or Home Assistant logs.
- No changes to DNS settings of Home Assistant, your router or anything else.
- No open host ports. The UI is only reachable through Home Assistant Ingress;
  the app accepts connections from the Ingress proxy (172.30.32.2) only.

## What is stored

In the app's `/data` folder (part of Home Assistant backups):

- settings: your endpoints, own names and options;
- for each run: an immutable configuration snapshot (endpoints, the actual
  names and order, seed, limits) and one row per lookup (timestamps, latency,
  status, RCODE, TTL, up to eight answer records).

The 30 newest finished runs are kept by default (adjustable). Deleting a run
removes its raw data.

## Exports

CSV and JSON exports contain everything above for one run. The **anonymised**
export replaces your own endpoint names and addresses (presets stay), your own
domain names and your test zone with placeholders, and drops answer records
and error details. Timings are kept.
