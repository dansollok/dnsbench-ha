# Home Assistant lab procedure

No authorised Home Assistant test installation was available while building
0.1.0, so the app has **not yet been verified on Home Assistant**. The
proxy-based browser tests check relative URLs under a changing Ingress prefix;
they do not prove an installation. Run this procedure on a **test**
installation (for example a Home Assistant OS VM), not on your production
system.

Requirements: Home Assistant OS or Supervised with the app store, amd64 or
aarch64, internet access for the build (base image and Python wheels).

| # | Step | Expected result |
| --- | --- | --- |
| 1 | Settings → Apps → Install app → ⋮ → Repositories → add `https://github.com/dansollok/dnsbench-ha` (or a branch: `…#feat/v0.1.0`) | Repository "DNSBench apps" appears; no error in Settings → System → Logs → Supervisor |
| 2 | Open **DNSBench**, check the Info tab | Version 0.1.0, stage experimental, architectures include yours, security rating **7** |
| 3 | Install | Build finishes (a few minutes on a Raspberry Pi); Supervisor log shows a local build, no image pull |
| 4 | Start, enable "Show in sidebar" | Log tab shows `DNSBench 0.1.0 listening on 0.0.0.0:8099 … allowed clients: 172.30.32.2` |
| 5 | Open Web UI and the sidebar panel | Page loads under `/api/hassio_ingress/<token>/`, empty state "No DNS servers yet", no browser console errors |
| 6 | Try `http://<host>:8099/` from another machine | Connection refused (no host port is published) |
| 7 | Setup: add the router's LAN IP and Cloudflare 1.1.1.1; Run Standard | Start dialog lists both destinations and ~400 lookups; progress updates every second |
| 8 | Close the browser tab mid-run, reopen the panel | The run is still progressing |
| 9 | Let it finish | Benchmark sorted, Conclusions shows a winner or the reason for none |
| 10 | Restart the app | History still lists the run |
| 11 | Start a run, then restart the app during it | After restart the run is `interrupted`, partial results kept; log shows a clean shutdown |
| 12 | Upgrade test: install from the branch, bump the version in a fork, "Check for updates" → Update | Update builds; history and settings survive |
| 13 | Export JSON and CSV, and anonymised versions | Files download; anonymised file hides your router IP |
| 14 | Create a backup, uninstall, restore | Settings and history restored |
| 15 | Check Settings → System → Logs (Supervisor and Core) | No errors or warnings caused by DNSBench |

Record the Home Assistant OS, Core and Supervisor versions, the architecture
and each step's result in the release notes. Only after this passes should the
release be called "HA-verified".
