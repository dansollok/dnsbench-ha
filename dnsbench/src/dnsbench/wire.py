"""One logical DNS lookup on the wire.

A lookup sends a recursive query straight to one endpoint, bypassing the system
resolver. UDP is the default; a truncated (TC=1) UDP answer is retried once over
TCP inside the same overall deadline. There are no hidden retries.

Timing uses ``time.perf_counter_ns`` (monotonic, high resolution) from just
before the first packet is sent until a validated answer has been received.
Socket creation, queueing, throttling, database and UI work are outside it. For
pure TCP the connection set-up is part of the lookup, as a fresh connection is
opened for every lookup.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import struct
import time
from dataclasses import dataclass, field

import dns.exception
import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdataclass
import dns.rdatatype
import dns.rrset

DEFAULT_TIMEOUT_S = 2.0
MAX_CNAME_CHAIN = 16
EDNS_PAYLOAD = 1232

# Statuses that mean "a matching DNS response was received".
RESPONSE_STATUSES = frozenset(
    {"noerror", "nodata", "nxdomain", "servfail", "refused", "rcode_other"}
)
ALL_STATUSES = RESPONSE_STATUSES | {"timeout", "network_error", "invalid"}

_SINKHOLE_V4 = (ipaddress.ip_network("0.0.0.0/32"), ipaddress.ip_network("127.0.0.0/8"))
_SINKHOLE_V6 = (ipaddress.ip_network("::/128"), ipaddress.ip_network("::1/128"))


@dataclass(slots=True)
class WireResult:
    """Outcome of one logical lookup, before series-specific interpretation."""

    status: str
    latency_ms: float | None  # None when no matching answer arrived
    elapsed_ms: float  # total wall time spent, also for failures
    rcode: int | None = None
    ttl: int | None = None
    record_count: int = 0
    transport: str = "udp"  # udp, tcp or udp+tcp
    fallback: bool = False
    packets_sent: int = 0
    invalid_packets: int = 0
    flags: list[str] = field(default_factory=list)
    detail: str | None = None
    answers: list[str] = field(default_factory=list)


class _Invalid(Exception):
    """A packet that does not answer our question."""


def build_query(qname: str, rdtype: str) -> dns.message.QueryMessage:
    """Build a recursive query with the same EDNS settings for every endpoint."""
    q = dns.message.make_query(
        dns.name.from_text(qname),
        dns.rdatatype.from_text(rdtype),
        use_edns=0,
        payload=EDNS_PAYLOAD,
        want_dnssec=False,
    )
    q.flags |= dns.flags.RD
    return q


def _check_header(data: bytes, qid: int) -> int:
    if len(data) < 12:
        raise _Invalid("short packet")
    pid, flags = struct.unpack("!HH", data[:4])
    if pid != qid:
        raise _Invalid("wrong id")
    if not flags & dns.flags.QR:
        raise _Invalid("not a response")
    return int(flags)


def _parse(data: bytes, query: dns.message.Message) -> dns.message.Message:
    try:
        resp = dns.message.from_wire(data, ignore_trailing=True)
    except (dns.exception.DNSException, ValueError, IndexError, struct.error) as exc:
        raise _Invalid(f"unparsable: {type(exc).__name__}") from exc
    if not query.is_response(resp):
        raise _Invalid("question mismatch")
    return resp


def _same_endpoint(addr: tuple[object, ...], ip: str, port: int) -> bool:
    try:
        return ipaddress.ip_address(str(addr[0])) == ipaddress.ip_address(ip) and addr[1] == port
    except ValueError:
        return False


def _find(
    resp: dns.message.Message, name: dns.name.Name, rdtype: dns.rdatatype.RdataType
) -> dns.rrset.RRset | None:
    for rrset in resp.answer:
        if rrset.name == name and rrset.rdtype == rdtype and rrset.rdclass == dns.rdataclass.IN:
            return rrset
    return None


def extract_answer(
    resp: dns.message.Message, qname: str, rdtype: str
) -> tuple[list[str], int | None, list[str]]:
    """Follow CNAMEs in the answer section and return (records, ttl, flags)."""
    flags: list[str] = []
    want = dns.rdatatype.from_text(rdtype)
    name = dns.name.from_text(qname)
    seen: set[dns.name.Name] = set()
    for _ in range(MAX_CNAME_CHAIN + 1):
        seen.add(name)
        rrset = _find(resp, name, want)
        if rrset is not None and len(rrset) > 0:
            return [r.to_text() for r in rrset], int(rrset.ttl), flags
        cname = _find(resp, name, dns.rdatatype.CNAME)
        if cname is None or len(cname) == 0:
            return [], None, flags
        if "cname" not in flags:
            flags.append("cname")
        name = cname[0].target
        if name in seen:
            flags.append("cname_loop")
            return [], None, flags
    flags.append("cname_too_long")
    return [], None, flags


def sinkhole_flag(records: list[str], rdtype: str) -> bool:
    """True when an address answer looks like a typical blocking answer."""
    nets = _SINKHOLE_V4 if rdtype == "A" else _SINKHOLE_V6 if rdtype == "AAAA" else ()
    for rec in records:
        try:
            ip = ipaddress.ip_address(rec)
        except ValueError:
            continue
        if any(ip in n for n in nets):
            return True
    return False


def _status_for(rcode: int, records: list[str]) -> str:
    if rcode == dns.rcode.NOERROR:
        return "noerror" if records else "nodata"
    if rcode == dns.rcode.NXDOMAIN:
        return "nxdomain"
    if rcode == dns.rcode.SERVFAIL:
        return "servfail"
    if rcode == dns.rcode.REFUSED:
        return "refused"
    return "rcode_other"


def _ms(t0: int, t1: int) -> float:
    return (t1 - t0) / 1_000_000


def _finish(
    res: WireResult, resp: dns.message.Message, qname: str, rdtype: str, t0: int, t1: int
) -> WireResult:
    rcode = resp.rcode()
    records, ttl, flags = extract_answer(resp, qname, rdtype)
    res.rcode = rcode
    res.latency_ms = _ms(t0, t1)
    res.elapsed_ms = res.latency_ms
    res.record_count = len(records)
    res.ttl = ttl
    res.answers = records[:8]
    res.flags.extend(flags)
    if sinkhole_flag(records, rdtype):
        res.flags.append("possible_block")
    res.status = _status_for(rcode, records)
    return res


async def _tcp_exchange(
    ip: str, port: int, wire: bytes, query: dns.message.Message, deadline: int
) -> tuple[bytes, int]:
    def remaining() -> float:
        return (deadline - time.perf_counter_ns()) / 1e9

    if remaining() <= 0:
        raise TimeoutError
    reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), remaining())
    try:
        writer.write(struct.pack("!H", len(wire)) + wire)
        await asyncio.wait_for(writer.drain(), max(remaining(), 0.0))
        head = await asyncio.wait_for(reader.readexactly(2), max(remaining(), 0.0))
        (length,) = struct.unpack("!H", head)
        data = await asyncio.wait_for(reader.readexactly(length), max(remaining(), 0.0))
        return data, time.perf_counter_ns()
    finally:
        writer.close()
        with contextlib.suppress(TimeoutError, OSError):
            await asyncio.wait_for(writer.wait_closed(), 0.2)


async def _do_tcp(
    res: WireResult,
    ip: str,
    port: int,
    qname: str,
    rdtype: str,
    query: dns.message.Message,
    wire: bytes,
    t0: int,
    deadline: int,
) -> WireResult:
    res.packets_sent += 1
    try:
        data, t1 = await _tcp_exchange(ip, port, wire, query, deadline)
    except (TimeoutError, asyncio.IncompleteReadError) as exc:
        if isinstance(exc, asyncio.IncompleteReadError):
            res.status = "network_error"
            res.detail = "tcp connection closed"
        else:
            res.status = "timeout"
        res.elapsed_ms = _ms(t0, time.perf_counter_ns())
        return res
    except OSError as exc:
        res.status = "network_error"
        res.detail = f"tcp: {exc.strerror or type(exc).__name__}"
        res.elapsed_ms = _ms(t0, time.perf_counter_ns())
        return res
    try:
        _check_header(data, query.id)
        resp = _parse(data, query)
    except _Invalid as exc:
        res.invalid_packets += 1
        res.status = "invalid"
        res.detail = f"tcp: {exc}"
        res.elapsed_ms = _ms(t0, t1)
        return res
    return _finish(res, resp, qname, rdtype, t0, t1)


async def lookup(
    ip: str,
    port: int,
    qname: str,
    rdtype: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_S,  # noqa: ASYNC109 - one shared deadline for UDP+TCP
    transport: str = "udp",
) -> WireResult:
    """Perform one logical lookup and return a validated result.

    Never raises for network or protocol problems; they become statuses.
    ``asyncio.CancelledError`` propagates (and sockets are closed) on stop.
    """
    query = build_query(qname, rdtype)
    wire = query.to_wire()
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET

    if transport == "tcp":
        res = WireResult(status="timeout", latency_ms=None, elapsed_ms=0.0, transport="tcp")
        t0 = time.perf_counter_ns()
        return await _do_tcp(res, ip, port, qname, rdtype, query, wire, t0, t0 + int(timeout * 1e9))

    res = WireResult(status="timeout", latency_ms=None, elapsed_ms=0.0, transport="udp")
    loop = asyncio.get_running_loop()
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        try:
            sock.connect((ip, port))
        except OSError as exc:
            res.status = "network_error"
            res.detail = f"udp connect: {exc.strerror or type(exc).__name__}"
            return res
        t0 = time.perf_counter_ns()
        deadline = t0 + int(timeout * 1e9)
        try:
            await loop.sock_sendall(sock, wire)
        except OSError as exc:
            res.status = "network_error"
            res.detail = f"udp send: {exc.strerror or type(exc).__name__}"
            res.elapsed_ms = _ms(t0, time.perf_counter_ns())
            return res
        res.packets_sent = 1
        while True:
            remaining = (deadline - time.perf_counter_ns()) / 1e9
            if remaining <= 0:
                break
            try:
                data, addr = await asyncio.wait_for(loop.sock_recvfrom(sock, 65535), remaining)
            except TimeoutError:
                break
            except OSError as exc:  # e.g. ICMP port unreachable on a connected socket
                res.status = "network_error"
                res.detail = f"udp: {exc.strerror or type(exc).__name__}"
                res.elapsed_ms = _ms(t0, time.perf_counter_ns())
                return res
            t1 = time.perf_counter_ns()
            if not _same_endpoint(addr, ip, port):
                res.invalid_packets += 1
                continue
            try:
                hflags = _check_header(data, query.id)
            except _Invalid as exc:
                res.invalid_packets += 1
                res.detail = str(exc)
                continue
            if hflags & dns.flags.TC:
                res.transport = "udp+tcp"
                res.fallback = True
                sock.close()
                return await _do_tcp(res, ip, port, qname, rdtype, query, wire, t0, deadline)
            try:
                resp = _parse(data, query)
            except _Invalid as exc:
                res.invalid_packets += 1
                res.detail = str(exc)
                continue
            return _finish(res, resp, qname, rdtype, t0, t1)
        res.elapsed_ms = _ms(t0, time.perf_counter_ns())
        res.status = "invalid" if res.invalid_packets else "timeout"
        return res
    finally:
        sock.close()
