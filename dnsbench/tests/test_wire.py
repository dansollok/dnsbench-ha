"""DNS on the wire against local fixtures (no external DNS)."""

import socket
import time

import pytest

from dnsbench.devtools.fakedns import Behavior, FakeDNSServer
from dnsbench.wire import extract_answer, lookup, sinkhole_flag


async def test_a_record(fake):
    r = await lookup(fake.host, fake.port, "www.example.test", "A")
    assert r.status == "noerror"
    assert r.answers == ["192.0.2.10"]
    assert r.ttl == 300 and r.record_count == 1
    assert r.transport == "udp" and r.packets_sent == 1 and not r.fallback
    assert r.latency_ms is not None and r.latency_ms > 0
    got = fake.received[0]
    assert (got.transport, got.qname, got.qtype, got.rd) == ("udp", "www.example.test.", "A", True)


async def test_aaaa_record(fake):
    r = await lookup(fake.host, fake.port, "www.example.test.", "AAAA")
    assert r.status == "noerror" and r.answers == ["2001:db8::10"]
    assert fake.received[0].qtype == "AAAA"


async def test_cname_chain_followed(fake):
    fake.set_default(cname_depth=3, ttl=60)
    r = await lookup(fake.host, fake.port, "alias.example.test", "A")
    assert r.status == "noerror" and r.record_count == 1 and r.ttl == 60
    assert "cname" in r.flags


async def test_cname_loop_flagged(fake):
    fake.set_default(mode="cname_loop")
    r = await lookup(fake.host, fake.port, "loop.example.test", "A")
    assert r.status == "nodata" and "cname_loop" in r.flags


@pytest.mark.parametrize(
    ("mode", "status", "rcode"),
    [
        ("nxdomain", "nxdomain", 3),
        ("servfail", "servfail", 2),
        ("refused", "refused", 5),
        ("nodata", "nodata", 0),
    ],
)
async def test_rcodes(fake, mode, status, rcode):
    fake.set_default(mode=mode, delay_ms=3)
    r = await lookup(fake.host, fake.port, "x.example.test", "A")
    assert r.status == status and r.rcode == rcode
    # Latency is kept for error answers (useful for troubleshooting).
    assert r.latency_ms is not None and r.latency_ms >= 3


async def test_negative_zone_and_wildcard():
    async with FakeDNSServer(negative_zone="nx.example.test") as srv:
        r = await lookup(srv.host, srv.port, "abc.nx.example.test", "A")
        assert r.status == "nxdomain"
    async with FakeDNSServer(negative_zone="nx.example.test", wildcard=True) as srv:
        r = await lookup(srv.host, srv.port, "abc.nx.example.test", "A")
        assert r.status == "noerror"


async def test_drop_times_out_without_latency(fake):
    fake.set_default(mode="drop")
    t = time.perf_counter()
    r = await lookup(fake.host, fake.port, "x.example.test", "A", timeout=0.3)
    assert r.status == "timeout" and r.latency_ms is None
    assert 0.25 < time.perf_counter() - t < 1.5
    assert r.elapsed_ms >= 290


async def test_deadline_exceeded_by_slow_answer(fake):
    fake.set_default(delay_ms=500)
    r = await lookup(fake.host, fake.port, "x.example.test", "A", timeout=0.2)
    assert r.status == "timeout" and r.latency_ms is None


async def test_wrong_id_is_ignored(fake):
    fake.set_default(mode="wrong_id")
    r = await lookup(fake.host, fake.port, "x.example.test", "A", timeout=0.3)
    assert r.status == "invalid" and r.invalid_packets == 1 and r.latency_ms is None


async def test_garbage_is_invalid(fake):
    fake.set_default(mode="garbage")
    r = await lookup(fake.host, fake.port, "x.example.test", "A", timeout=0.3)
    assert r.status == "invalid" and r.invalid_packets == 1


async def test_wrong_question_is_invalid(fake):
    fake.set_default(mode="wrong_question")
    r = await lookup(fake.host, fake.port, "x.example.test", "A", timeout=0.3)
    assert r.status == "invalid" and "question" in (r.detail or "")


async def test_truncation_falls_back_to_tcp(fake):
    fake.set_default(mode="truncate")
    r = await lookup(fake.host, fake.port, "big.example.test", "A")
    assert r.status == "noerror" and r.fallback and r.transport == "udp+tcp"
    assert r.packets_sent == 2
    assert [q.transport for q in fake.received] == ["udp", "tcp"]
    assert fake.received[0].qid == fake.received[1].qid


async def test_tcp_fallback_respects_total_deadline():
    def rule(qname, qtype, transport):
        return Behavior(mode="truncate", delay_ms=150 if transport == "tcp" else 100)

    async with FakeDNSServer(rules=[rule]) as srv:
        t = time.perf_counter()
        r = await lookup(srv.host, srv.port, "big.example.test", "A", timeout=0.2)
        assert r.status == "timeout" and r.fallback
        assert time.perf_counter() - t < 0.6


async def test_pure_tcp(fake):
    r = await lookup(fake.host, fake.port, "www.example.test", "A", transport="tcp")
    assert r.status == "noerror" and r.transport == "tcp" and r.packets_sent == 1
    assert fake.received[0].transport == "tcp"


async def test_pure_tcp_garbage(fake):
    fake.set_default(mode="garbage")
    r = await lookup(fake.host, fake.port, "x.example.test", "A", transport="tcp", timeout=0.5)
    assert r.status == "invalid"


async def test_pure_tcp_drop_times_out(fake):
    fake.set_default(mode="drop")
    r = await lookup(fake.host, fake.port, "x.example.test", "A", transport="tcp", timeout=0.3)
    assert r.status == "timeout"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def test_closed_port_is_network_error():
    port = _free_port()
    r = await lookup("127.0.0.1", port, "x.example.test", "A", timeout=0.5)
    assert r.status in {"network_error", "timeout"}
    r2 = await lookup("127.0.0.1", port, "x.example.test", "A", transport="tcp", timeout=0.5)
    assert r2.status == "network_error"


async def test_sinkhole_flag(fake):
    fake.set_default(mode="sinkhole")
    r = await lookup(fake.host, fake.port, "ads.example.test", "A")
    assert r.status == "noerror" and "possible_block" in r.flags
    r6 = await lookup(fake.host, fake.port, "ads.example.test", "AAAA")
    assert "possible_block" in r6.flags


def test_sinkhole_helper():
    assert sinkhole_flag(["127.0.0.1"], "A")
    assert not sinkhole_flag(["192.0.2.1", "not-an-ip"], "A")
    assert not sinkhole_flag(["0.0.0.0"], "MX")


async def test_ipv6_loopback_if_available():
    try:
        srv = FakeDNSServer(host="::1")
        await srv.start()
    except OSError:
        pytest.skip("IPv6 loopback not available")
    try:
        r = await lookup("::1", srv.port, "v6.example.test", "AAAA")
        assert r.status == "noerror"
    finally:
        await srv.stop()


def test_extract_answer_too_long_chain():
    import dns.message
    import dns.rrset

    q = dns.message.make_query("n0.test.", "A")
    resp = dns.message.make_response(q)
    for i in range(20):
        resp.answer.append(dns.rrset.from_text(f"n{i}.test.", 60, "IN", "CNAME", f"n{i + 1}.test."))
    recs, ttl, flags = extract_answer(resp, "n0.test.", "A")
    assert recs == [] and ttl is None and "cname_too_long" in flags
