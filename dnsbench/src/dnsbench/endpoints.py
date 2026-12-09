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


# Verified 2026-12-09 against the providers' own documentation (see docs/methodology.md).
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
