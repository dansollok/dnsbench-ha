"""DNS endpoints: parsing, normalisation, de-duplication and presets.

Endpoints are plain IP addresses with an optional port. No host names (they would
need a resolver to find the resolver), no subnet scanning.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
from dataclasses import asdict, dataclass

MAX_NAME_LEN = 64
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class EndpointError(ValueError):
    pass


@dataclass(slots=True)
class Endpoint:
    id: str
    name: str
    ip: str
    port: int = 53
    enabled: bool = True
    preset: str | None = None  # provider key for built-in presets

    @property
    def key(self) -> tuple[str, int]:
        return self.ip, self.port

    @property
    def family(self) -> int:
        return 6 if ":" in self.ip else 4

    @property
    def display(self) -> str:
        return format_address(self.ip, self.port)

    @property
    def scope(self) -> str:
        return classify(self.ip)

    def as_dict(self) -> dict[str, object]:
        d = asdict(self)
        d.update(display=self.display, scope=self.scope, family=self.family)
        return d


def new_id() -> str:
    return secrets.token_hex(6)


def format_address(ip: str, port: int = 53) -> str:
    if port == 53:
        return ip
    return f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"


def classify(ip: str) -> str:
    """Return loopback, private, link_local or public."""
    addr = ipaddress.ip_address(ip)
    if addr.is_loopback:
        return "loopback"
    if addr.is_link_local:
        return "link_local"
    if addr.is_private or (addr.version == 4 and addr in _CGNAT):
        return "private"
    return "public"


def normalize_ip(text: str) -> str:
    try:
        addr = ipaddress.ip_address(text.strip())
    except ValueError as exc:
        raise EndpointError(f"not an IP address: {text.strip()!r}") from exc
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr.scope_id:
            raise EndpointError("IPv6 zone/scope ids (%iface) are not supported")
    if addr.is_multicast:
        raise EndpointError("multicast addresses are not DNS endpoints")
    if addr.is_unspecified:
        raise EndpointError("the unspecified address is not a DNS endpoint")
    if addr.version == 4 and addr == ipaddress.IPv4Address("255.255.255.255"):
        raise EndpointError("broadcast address is not a DNS endpoint")
    if addr.version == 6 and addr.is_link_local:
        raise EndpointError("IPv6 link-local needs an interface; use a global or ULA address")
    if addr.is_reserved and addr.version == 4:
        raise EndpointError("reserved address range")
    return addr.compressed


_BRACKET = re.compile(r"^\[([^\]]+)\](?::(\d+))?$")


def parse_address(text: str) -> tuple[str, int]:
    """Parse ``1.2.3.4``, ``1.2.3.4:5353``, ``2001:db8::1`` or ``[2001:db8::1]:5353``."""
    t = text.strip()
    if not t:
        raise EndpointError("empty address")
    port = 53
    m = _BRACKET.match(t)
    if m:
        host = m.group(1)
        if m.group(2):
            port = int(m.group(2))
    elif t.count(":") == 1:
        host, _, p = t.partition(":")
        if not p.isdigit():
            raise EndpointError(f"invalid port in {t!r}")
        port = int(p)
    else:
        host = t
    if not 1 <= port <= 65535:
        raise EndpointError(f"port out of range: {port}")
    return normalize_ip(host), port


def clean_name(name: str, fallback: str) -> str:
    n = " ".join(name.split())[:MAX_NAME_LEN]
    return n or fallback


def make_endpoint(address: str, name: str = "", port: int | None = None, **kw: object) -> Endpoint:
    ip, parsed_port = parse_address(address)
    if port is not None:
        if not 1 <= int(port) <= 65535:
            raise EndpointError(f"port out of range: {port}")
        parsed_port = int(port)
    return Endpoint(
        id=str(kw.pop("id", None) or new_id()),
        name=clean_name(name, format_address(ip, parsed_port)),
        ip=ip,
        port=parsed_port,
        **kw,  # type: ignore[arg-type]
    )


@dataclass(slots=True)
class ImportReport:
    added: list[Endpoint]
    duplicates: list[str]
    invalid: list[dict[str, object]]


def parse_import(text: str, existing: list[Endpoint]) -> ImportReport:
    """One endpoint per line: ``address`` or ``name, address``. ``#`` starts a comment."""
    seen = {e.key for e in existing}
    added: list[Endpoint] = []
    dups: list[str] = []
    invalid: list[dict[str, object]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name, sep, addr = line.rpartition(",")
        if not sep:
            name, addr = "", line
        try:
            ep = make_endpoint(addr, name.strip())
        except EndpointError as exc:
            invalid.append({"line": lineno, "text": raw.strip()[:120], "error": str(exc)})
            continue
        if ep.key in seen:
            dups.append(ep.display)
            continue
        seen.add(ep.key)
        added.append(ep)
    return ImportReport(added, dups, invalid)


@dataclass(frozen=True, slots=True)
class Preset:
    key: str
    provider: str
    profile: str
    source: str
    addresses: tuple[tuple[str, str], ...]  # (label, ip)
    popular: bool = False


# Addresses verified 2026-12-10 against the `source` page of each provider. Only
# services that answer plain DNS on port 53 belong here (UncensoredDNS,
# for example, turned it off in 2022). `popular` marks the ten presets
# that the "Add popular resolvers" button adds, one IPv4 address each.
PRESETS: tuple[Preset, ...] = (
    Preset(
        "cloudflare",
        "Cloudflare",
        "No content filtering; DNSSEC validation; no ECS",
        "https://developers.cloudflare.com/1.1.1.1/ip-addresses/",
        (
            ("Cloudflare 1.1.1.1", "1.1.1.1"),
            ("Cloudflare 1.0.0.1", "1.0.0.1"),
            ("Cloudflare IPv6 primary", "2606:4700:4700::1111"),
            ("Cloudflare IPv6 secondary", "2606:4700:4700::1001"),
        ),
        popular=True,
    ),
    Preset(
        "google",
        "Google Public DNS",
        "No filtering (rare security/legal exceptions); DNSSEC validation; sends ECS",
        "https://developers.google.com/speed/public-dns/docs/using",
        (
            ("Google 8.8.8.8", "8.8.8.8"),
            ("Google 8.8.4.4", "8.8.4.4"),
            ("Google IPv6 primary", "2001:4860:4860::8888"),
            ("Google IPv6 secondary", "2001:4860:4860::8844"),
        ),
        popular=True,
    ),
    Preset(
        "quad9",
        "Quad9",
        "Blocks malicious domains; DNSSEC validation; no ECS",
        "https://quad9.net/service/service-addresses-and-features/",
        (
            ("Quad9 9.9.9.9", "9.9.9.9"),
            ("Quad9 149.112.112.112", "149.112.112.112"),
            ("Quad9 IPv6 primary", "2620:fe::fe"),
            ("Quad9 IPv6 secondary", "2620:fe::9"),
        ),
        popular=True,
    ),
    Preset(
        "opendns",
        "OpenDNS (Cisco Umbrella)",
        "Blocks phishing and malware domains",
        "https://umbrella.cisco.com/products/recursive-dns-services",
        (
            ("OpenDNS 208.67.222.222", "208.67.222.222"),
            ("OpenDNS 208.67.220.220", "208.67.220.220"),
            ("OpenDNS IPv6 primary", "2620:119:35::35"),
            ("OpenDNS IPv6 secondary", "2620:119:53::53"),
        ),
        popular=True,
    ),
    Preset(
        "adguard",
        "AdGuard DNS",
        "Blocks ads and trackers",
        "https://adguard-dns.io/en/public-dns.html",
        (
            ("AdGuard 94.140.14.14", "94.140.14.14"),
            ("AdGuard 94.140.15.15", "94.140.15.15"),
            ("AdGuard IPv6 primary", "2a10:50c0::ad1:ff"),
            ("AdGuard IPv6 secondary", "2a10:50c0::ad2:ff"),
        ),
        popular=True,
    ),
    Preset(
        "cleanbrowsing",
        "CleanBrowsing Security Filter",
        "Blocks malware, phishing and cryptomining",
        "https://cleanbrowsing.org/learn/configure-free-filtering",
        (
            ("CleanBrowsing 185.228.168.9", "185.228.168.9"),
            ("CleanBrowsing 185.228.169.9", "185.228.169.9"),
        ),
        popular=True,
    ),
    Preset(
        "controld",
        "Control D",
        "Unfiltered",
        "https://docs.controld.com/docs/free-dns",
        (
            ("Control D 76.76.2.0", "76.76.2.0"),
            ("Control D 76.76.10.0", "76.76.10.0"),
            ("Control D IPv6 primary", "2606:1a40::"),
            ("Control D IPv6 secondary", "2606:1a40:1::"),
        ),
        popular=True,
    ),
    Preset(
        "dns4eu",
        "DNS4EU Protective",
        "EU service; blocks fraudulent and malicious domains",
        "https://joindns4.eu/for-public",
        (
            ("DNS4EU 86.54.11.1", "86.54.11.1"),
            ("DNS4EU 86.54.11.201", "86.54.11.201"),
            ("DNS4EU IPv6 primary", "2a13:1001::86:54:11:1"),
            ("DNS4EU IPv6 secondary", "2a13:1001::86:54:11:201"),
        ),
        popular=True,
    ),
    Preset(
        "gcore",
        "Gcore Public DNS",
        "General-purpose public resolver",
        "https://gcore.com/public-dns",
        (
            ("Gcore 95.85.95.85", "95.85.95.85"),
            ("Gcore 2.56.220.2", "2.56.220.2"),
            ("Gcore IPv6 primary", "2a03:90c0:999d::1"),
            ("Gcore IPv6 secondary", "2a03:90c0:9992::1"),
        ),
        popular=True,
    ),
    Preset(
        "dnssb",
        "DNS.SB",
        "General-purpose public resolver",
        "https://dns.sb/guide/",
        (
            ("DNS.SB 185.222.222.222", "185.222.222.222"),
            ("DNS.SB 45.11.45.11", "45.11.45.11"),
            ("DNS.SB IPv6 primary", "2a09::"),
            ("DNS.SB IPv6 secondary", "2a11::"),
        ),
        popular=True,
    ),
    Preset(
        "dnswatch",
        "DNS.WATCH",
        "No logging and DNSSEC validation, according to the provider",
        "https://dns.watch/",
        (
            ("DNS.WATCH 84.200.69.80", "84.200.69.80"),
            ("DNS.WATCH 84.200.70.40", "84.200.70.40"),
            ("DNS.WATCH IPv6 primary", "2001:1608:10:25::1c04:b12f"),
            ("DNS.WATCH IPv6 secondary", "2001:1608:10:25::9249:d69b"),
        ),
    ),
    Preset(
        "cloudflare-malware",
        "Cloudflare for Families (malware)",
        "Variant of Cloudflare that blocks malware and phishing",
        "https://developers.cloudflare.com/1.1.1.1/ip-addresses/",
        (
            ("Cloudflare malware 1.1.1.2", "1.1.1.2"),
            ("Cloudflare malware 1.0.0.2", "1.0.0.2"),
            ("Cloudflare malware IPv6 primary", "2606:4700:4700::1112"),
            ("Cloudflare malware IPv6 secondary", "2606:4700:4700::1002"),
        ),
    ),
    Preset(
        "quad9-unsecured",
        "Quad9 unsecured",
        "Variant of Quad9 without malware blocking; DNSSEC validation",
        "https://quad9.net/service/service-addresses-and-features/",
        (
            ("Quad9 unsecured 9.9.9.10", "9.9.9.10"),
            ("Quad9 unsecured 149.112.112.10", "149.112.112.10"),
            ("Quad9 unsecured IPv6 primary", "2620:fe::10"),
            ("Quad9 unsecured IPv6 secondary", "2620:fe::fe:10"),
        ),
    ),
    Preset(
        "adguard-unfiltered",
        "AdGuard DNS non-filtering",
        "Variant of AdGuard DNS without blocking",
        "https://adguard-dns.io/en/public-dns.html",
        (
            ("AdGuard unfiltered 94.140.14.140", "94.140.14.140"),
            ("AdGuard unfiltered 94.140.14.141", "94.140.14.141"),
            ("AdGuard unfiltered IPv6 primary", "2a10:50c0::1:ff"),
            ("AdGuard unfiltered IPv6 secondary", "2a10:50c0::2:ff"),
        ),
    ),
    Preset(
        "controld-malware",
        "Control D malware",
        "Variant of Control D that blocks malware",
        "https://docs.controld.com/docs/free-dns",
        (
            ("Control D malware 76.76.2.1", "76.76.2.1"),
            ("Control D malware 76.76.10.1", "76.76.10.1"),
            ("Control D malware IPv6 primary", "2606:1a40::1"),
            ("Control D malware IPv6 secondary", "2606:1a40:1::1"),
        ),
    ),
    Preset(
        "dns4eu-unfiltered",
        "DNS4EU Unfiltered",
        "Variant of DNS4EU without protective blocking (court-ordered blocks may apply)",
        "https://joindns4.eu/for-public",
        (
            ("DNS4EU unfiltered 86.54.11.100", "86.54.11.100"),
            ("DNS4EU unfiltered 86.54.11.200", "86.54.11.200"),
            ("DNS4EU unfiltered IPv6 primary", "2a13:1001::86:54:11:100"),
            ("DNS4EU unfiltered IPv6 secondary", "2a13:1001::86:54:11:200"),
        ),
    ),
)

PRESET_BY_KEY = {p.key: p for p in PRESETS}
PRESET_IPS = {ip: p for p in PRESETS for _, ip in p.addresses}


def presets_as_dicts() -> list[dict[str, object]]:
    return [
        {
            "key": p.key,
            "provider": p.provider,
            "profile": p.profile,
            "source": p.source,
            "popular": p.popular,
            "addresses": [{"name": n, "ip": ip} for n, ip in p.addresses],
        }
        for p in PRESETS
    ]


def endpoint_from_dict(d: dict[str, object]) -> Endpoint:
    ep = make_endpoint(
        str(d.get("ip", "")),
        str(d.get("name", "") or ""),
        port=int(d.get("port", 53) or 53),  # type: ignore[call-overload]
        id=str(d.get("id") or new_id()),
        enabled=bool(d.get("enabled", True)),
        preset=(str(d["preset"]) if d.get("preset") else None),
    )
    return ep
