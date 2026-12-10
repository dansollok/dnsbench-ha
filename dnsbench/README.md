# DNSBench

Compare DNS resolvers from the network your Home Assistant host lives on.

Add your router, Pi-hole or Unbound, pick public resolvers if you like
(Cloudflare, Google, Quad9, OpenDNS and more), press **Run** and see both **speed** and
**stability**: first lookups, repeated lookups (cache effect) and, if you have
a test zone, negative answers. The test runs on the server, so you can close
the browser while it runs.

- Opens in the Home Assistant sidebar through Ingress; no ports are opened.
- Real DNS packets straight to each resolver; your DNS settings are never changed.
- Recommendation only for resolvers that answered at least 98 % of lookups.
- History, replay, comparison and CSV/JSON export. No telemetry.

See the **Documentation** tab after installing for details.
