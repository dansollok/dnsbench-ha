# Troubleshooting

**Every resolver looks almost identical, even public ones far away.**
Your router or ISP probably intercepts port 53 and answers itself (DNS
interception). Check your router for "DNS rebind/redirect/intercept" options,
or compare with a resolver you know is reachable only directly. DNSBench can
only measure the path it is given.

**All public resolvers time out but the router works.**
Outbound port 53 may be blocked by your firewall or ISP. Results then show
timeouts; nothing is wrong with the app.

**IPv6 endpoints fail with "network error".**
The Home Assistant host or the app's Docker network may have no IPv6 route.
AAAA *records* can still be measured over IPv4: tick AAAA in Setup and use IPv4
endpoints.

**`127.0.0.1` does not reach the resolver on my Home Assistant host.**
Inside the app, loopback is the app's own container. Use the host's LAN
address instead (for example `192.168.1.10`).

**Many NODATA answers for AAAA.**
Normal: many names have no IPv6 address. NODATA is shown separately and does
not count as a success, so AAAA rankings often have no winner.

**"Not ranked" for a fast resolver.**
It answered fewer than 98 % of the lookups or had fewer than 30 attempts. The
Conclusions tab shows the exact numbers.

**No overall winner after a Quick run.**
By design: 10 names are too few. Use Standard or Extended.

**Negative lookups show "unexpected answers".**
Your test zone answers non-existent names (wildcard record) or your resolver
synthesises answers. Use a zone without wildcard records.

**The page says "Missing or invalid CSRF token".**
The app was restarted while the page was open. Reload the page.

**"Forbidden" when opening the app port directly.**
Expected: the app only accepts requests from the Home Assistant Ingress proxy.
Use **Open Web UI** or the sidebar entry.

**A run shows "interrupted".**
The app was stopped or restarted during the run (update, restart, backup).
Results up to that point are kept. Start a new run or replay it.

**Logs.** Settings → Apps → DNSBench → Log. Set the `log_level` option to
`debug` to also log every HTTP request.
