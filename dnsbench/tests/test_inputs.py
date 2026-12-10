"""Endpoint and domain normalisation."""

import pytest

from dnsbench.domains import (
    REGIONS,
    DomainError,
    builtin_domains,
    normalize_name,
    parse_custom,
    select_pool,
)
from dnsbench.endpoints import (
    PRESETS,
    EndpointError,
    classify,
    endpoint_from_dict,
    format_address,
    make_endpoint,
    parse_address,
    parse_import,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("192.168.1.1", ("192.168.1.1", 53)),
        (" 10.0.0.1:5353 ", ("10.0.0.1", 5353)),
        ("2001:DB8::0001", ("2001:db8::1", 53)),
        ("[2001:db8::1]:5353", ("2001:db8::1", 5353)),
        ("[fd00::53]", ("fd00::53", 53)),
        ("::ffff:192.168.1.1", ("192.168.1.1", 53)),
        ("127.0.0.1", ("127.0.0.1", 53)),
        ("169.254.1.1", ("169.254.1.1", 53)),
    ],
)
def test_parse_address(text, expected):
    assert parse_address(text) == expected


@pytest.mark.parametrize(
    "text, msg",
    [
        ("", "empty"),
        ("router.lan", "not an IP"),
        ("1.2.3.4:x", "invalid port"),
        ("1.2.3.4:0", "out of range"),
        ("[::1]:70000", "out of range"),
        ("224.0.0.1", "multicast"),
        ("0.0.0.0", "unspecified"),
        ("255.255.255.255", "broadcast"),
        ("fe80::1", "link-local"),
        ("fe80::1%eth0", "zone"),
        ("240.0.0.1", "reserved"),
        ("10.0.0.0/24", "not an IP"),
    ],
)
def test_parse_address_rejects(text, msg):
    with pytest.raises(EndpointError, match=msg):
        parse_address(text)


def test_classify_and_format():
    assert classify("127.0.0.1") == "loopback" and classify("::1") == "loopback"
    assert classify("192.168.1.1") == "private" and classify("fd00::1") == "private"
    assert classify("100.64.1.1") == "private"
    assert classify("169.254.3.3") == "link_local"
    assert classify("1.1.1.1") == "public" and classify("2606:4700:4700::1111") == "public"
    assert format_address("2001:db8::1", 5353) == "[2001:db8::1]:5353"
    assert format_address("1.2.3.4", 53) == "1.2.3.4"


def test_make_endpoint_and_dict():
    ep = make_endpoint("[2001:db8::1]:5353", "  My   Unbound  ")
    assert ep.name == "My Unbound" and ep.port == 5353 and ep.family == 6
    assert ep.as_dict()["display"] == "[2001:db8::1]:5353"
    assert make_endpoint("10.0.0.1").name == "10.0.0.1"
    assert make_endpoint("10.0.0.1", port=853).port == 853
    with pytest.raises(EndpointError):
        make_endpoint("10.0.0.1", port=0)
    e2 = endpoint_from_dict({"ip": "10.0.0.2", "port": 53, "name": "x", "preset": "quad9"})
    assert e2.preset == "quad9" and e2.enabled


def test_presets_are_valid_public_unicast():
    seen = set()
    for p in PRESETS:
        for _, ip in p.addresses:
            assert parse_address(ip)[0] == ip and classify(ip) == "public"
            assert ip not in seen
            seen.add(ip)
    assert len({p.key for p in PRESETS}) == len(PRESETS)
    popular = [p for p in PRESETS if p.popular]
    assert len(popular) == 10
    # The button adds the first address, which must be IPv4 (IPv6 is often missing).
    assert all(":" not in p.addresses[0][1] for p in popular)


def test_parse_import_report():
    existing = [make_endpoint("10.0.0.1")]
    rep = parse_import(
        "10.0.0.1\nA, 10.0.0.2\n10.0.0.2:53 # same\nbad\n\n#c\nB,fd00::1\n", existing
    )
    assert [e.display for e in rep.added] == ["10.0.0.2", "fd00::1"]
    assert rep.duplicates == ["10.0.0.1", "10.0.0.2"]
    assert rep.invalid == [{"line": 4, "text": "bad", "error": "not an IP address: 'bad'"}]


@pytest.mark.parametrize(
    "raw, norm",
    [
        ("Example.COM.", "example.com"),
        ("bücher.example", "xn--bcher-kva.example"),
        ("a-b.c-d.example", "a-b.c-d.example"),
        ("  www.dr.dk ", "www.dr.dk"),
    ],
)
def test_normalize_name(raw, norm):
    assert normalize_name(raw) == norm


@pytest.mark.parametrize(
    "raw, msg",
    [
        ("", "empty"),
        ("a b.com", "whitespace"),
        ("https://x.com/", "URL"),
        ("localhost", "two labels"),
        ("-a.com", "hyphen"),
        ("a_b.com", "U\\+005F"),
        ("1.2.3.4", "IP address"),
        ("a" * 64 + ".com", "too long"),
        (".".join(["a" * 60] * 5), "too long"),
        ("xn--a.com", "IDNA"),
    ],
)
def test_normalize_rejects(raw, msg):
    with pytest.raises(DomainError, match=msg):
        normalize_name(raw)


def test_parse_custom_limits_and_report():
    rep = parse_custom("a.com\nA.com.\n# x\nbad name\n" + "b.com\n")
    assert [d.name for d in rep.domains] == ["a.com", "b.com"] and rep.duplicates == 1
    assert rep.invalid[0]["line"] == 4
    many = parse_custom("\n".join(f"n{i}.com" for i in range(5100)))
    assert len(many.domains) == 5000 and many.invalid[-1]["error"] == "too many lines"


def test_builtin_list_is_curated_and_large_enough():
    names = builtin_domains()
    assert len(names) >= 1500 and len({d.name for d in names}) == len(names)
    assert {d.region for d in names} == set(REGIONS)
    assert min(sum(d.region == r for d in names) for r in REGIONS) >= 300
    pool = select_pool(["dk"], parse_custom("dr.dk\nmine.example\n").domains)
    assert pool[-1].name == "mine.example" and sum(d.name == "dr.dk" for d in pool) == 1
    assert [d.name for d in select_pool(None, [], use_builtin=False)] == []
