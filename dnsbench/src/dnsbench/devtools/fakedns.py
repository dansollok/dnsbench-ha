"""Deterministic DNS test server (UDP + TCP) for tests, demos and container checks.

Never used for real resolution. Answers come from documentation ranges
(192.0.2.0/24, 2001:db8::/32). Run standalone with::

    python -m dnsbench.devtools.fakedns --port 5353 --delay-ms 5
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import struct
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, replace
from typing import Any

import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.rrset

MODES = (
    "answer",  # A/AAAA answer (CNAME chain if cname_depth > 0)
    "nodata",  # NOERROR, empty answer
    "nxdomain",
    "servfail",
    "refused",
    "drop",  # never answer
    "wrong_id",  # answer with a different message ID
    "garbage",  # bytes that are not DNS
    "truncate",  # UDP: TC=1 empty answer; TCP: normal answer
    "wrong_question",  # valid answer for another name
    "cname_loop",
    "sinkhole",  # answer 0.0.0.0 / ::
)


@dataclass(frozen=True, slots=True)
class Behavior:
    mode: str = "answer"
    delay_ms: float = 0.0
    ttl: int = 300
    cname_depth: int = 0
    loss_every: int = 0  # drop every Nth query (deterministic loss, 5 = 20 %)


Rule = Callable[[str, str, str], Behavior | None]


@dataclass(slots=True)
class Received:
    transport: str
    qname: str
    qtype: str
    qid: int
    rd: bool


@dataclass
class FakeDNSServer:
    """A small authoritative-looking server with programmable behaviour.

    ``negative_zone`` answers NXDOMAIN below the zone (``wildcard`` makes it
    answer with an address instead). ``rules`` are callables
    ``(qname, qtype, transport) -> Behavior | None`` tried in order.
    """

    host: str = "127.0.0.1"
    port: int = 0
    default: Behavior = field(default_factory=Behavior)
    rules: list[Rule] = field(default_factory=list)
    negative_zone: str | None = None
    wildcard: bool = False
    received: list[Received] = field(default_factory=list)
    _count: int = 0
    _udp: asyncio.DatagramTransport | None = None
    _tcp: asyncio.Server | None = None
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    @property
    def address(self) -> tuple[str, int]:
        return self.host, self.port

    def set_default(self, **changes: object) -> None:
        self.default = replace(self.default, **changes)  # type: ignore[arg-type]

    async def start(self) -> FakeDNSServer:
        loop = asyncio.get_running_loop()
        server = self

        class _Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                server._spawn(server._handle_udp(data, addr))

        self._udp, _ = await loop.create_datagram_endpoint(
            _Proto, local_addr=(self.host, self.port)
        )
        self.port = self._udp.get_extra_info("sockname")[1]
        # TCP on the same port number.
        self._tcp = await asyncio.start_server(self._handle_tcp, self.host, self.port)
        return self

    async def stop(self) -> None:
        if self._udp is not None:
            self._udp.close()
        if self._tcp is not None:
            self._tcp.close()
            with contextlib.suppress(Exception):
                await self._tcp.wait_closed()
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def __aenter__(self) -> FakeDNSServer:
        return await self.start()

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _behavior(self, qname: str, qtype: str, transport: str) -> Behavior:
        for rule in self.rules:
            b = rule(qname, qtype, transport)
            if b is not None:
                return b
        return self.default

    def _respond(self, data: bytes, transport: str) -> tuple[bytes | None, float]:
        try:
            query = dns.message.from_wire(data)
        except Exception:
            return None, 0.0
        q = query.question[0]
        qname = q.name.to_text()
        qtype = dns.rdatatype.to_text(q.rdtype)
        self.received.append(
            Received(transport, qname, qtype, query.id, bool(query.flags & dns.flags.RD))
        )
        self._count += 1
        b = self._behavior(qname, qtype, transport)
        delay = b.delay_ms / 1000
        if b.loss_every and self._count % b.loss_every == 0:
            return None, 0.0
        mode = b.mode
        if self.negative_zone and _below(q.name, self.negative_zone) and mode == "answer":
            mode = "answer" if self.wildcard else "nxdomain"
        resp = dns.message.make_response(query)
        resp.flags |= dns.flags.RA
        if mode == "drop":
            return None, 0.0
        if mode == "garbage":
            return b"\x13\x37not-dns", delay
        if mode == "nxdomain":
            resp.set_rcode(dns.rcode.NXDOMAIN)
        elif mode == "servfail":
            resp.set_rcode(dns.rcode.SERVFAIL)
        elif mode == "refused":
            resp.set_rcode(dns.rcode.REFUSED)
        elif mode == "truncate" and transport == "udp":
            resp.flags |= dns.flags.TC
        elif mode == "nodata":
            pass
        elif mode == "cname_loop":
            resp.answer.append(dns.rrset.from_text(q.name, b.ttl, "IN", "CNAME", "loop.test."))
            resp.answer.append(
                dns.rrset.from_text("loop.test.", b.ttl, "IN", "CNAME", q.name.to_text())
            )
        else:
            name = q.name
            for i in range(b.cname_depth):
                target = dns.name.from_text(f"c{i}.cdn.test.")
                resp.answer.append(
                    dns.rrset.from_text(name, b.ttl, "IN", "CNAME", target.to_text())
                )
                name = target
            if qtype in ("A", "AAAA"):
                if mode == "sinkhole":
                    addr = "0.0.0.0" if qtype == "A" else "::"  # noqa: S104
                else:
                    addr = "192.0.2.10" if qtype == "A" else "2001:db8::10"
                resp.answer.append(dns.rrset.from_text(name, b.ttl, "IN", qtype, addr))
            if mode == "wrong_question":
                other = dns.message.make_query("other.invalid.", q.rdtype)
                other.id = query.id
                resp = dns.message.make_response(other)
        wire = resp.to_wire()
        if mode == "wrong_id":
            wire = struct.pack("!H", (query.id + 1) & 0xFFFF) + wire[2:]
        return wire, delay

    async def _handle_udp(self, data: bytes, addr: tuple[str, int]) -> None:
        wire, delay = self._respond(data, "udp")
        if wire is None:
            return
        if delay:
            await asyncio.sleep(delay)
        if self._udp is not None and not self._udp.is_closing():
            self._udp.sendto(wire, addr)

    async def _handle_tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readexactly(2)
            (n,) = struct.unpack("!H", head)
            data = await reader.readexactly(n)
            wire, delay = self._respond(data, "tcp")
            if wire is None:
                await asyncio.sleep(3)
                return
            if delay:
                await asyncio.sleep(delay)
            writer.write(struct.pack("!H", len(wire)) + wire)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


def _below(name: dns.name.Name, zone: str) -> bool:
    z = dns.name.from_text(zone)
    return bool(name.is_subdomain(z)) and name != z


async def _serve(args: argparse.Namespace) -> None:
    server = FakeDNSServer(
        host=args.host,
        port=args.port,
        default=Behavior(mode=args.mode, delay_ms=args.delay_ms, loss_every=args.loss_every),
        negative_zone=args.negative_zone,
    )
    await server.start()
    print(f"fakedns listening on {server.host}:{server.port} mode={args.mode}", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await server.stop()


def main() -> None:
    p = argparse.ArgumentParser(description="Deterministic DNS test server (test data only)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5353)
    p.add_argument("--delay-ms", type=float, default=0.0)
    p.add_argument("--mode", choices=MODES, default="answer")
    p.add_argument("--loss-every", type=int, default=0)
    p.add_argument("--negative-zone", default=None)
    asyncio.run(_serve(p.parse_args()))


if __name__ == "__main__":
    main()


class FakeDNSThread:
    """Run fake servers on their own event loop in a background thread."""

    def __init__(self, servers: list[FakeDNSServer]) -> None:
        import threading

        self.servers = servers
        self.loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._main, name="fakedns", daemon=True)

    def _main(self) -> None:
        asyncio.set_event_loop(self.loop)

        async def boot() -> None:
            for s in self.servers:
                await s.start()

        self.loop.run_until_complete(boot())
        self._ready.set()
        self.loop.run_forever()

    def __enter__(self) -> FakeDNSThread:
        self._thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("fake DNS servers did not start")
        return self

    def call(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the servers' loop (e.g. to change behaviour)."""
        import concurrent.futures

        fut: concurrent.futures.Future[None] = concurrent.futures.Future()

        def run() -> None:
            try:
                fn()
                fut.set_result(None)
            except Exception as exc:  # pragma: no cover
                fut.set_exception(exc)

        self.loop.call_soon_threadsafe(run)
        fut.result(5)

    def __exit__(self, *exc: object) -> None:
        async def down() -> None:
            for s in self.servers:
                await s.stop()

        asyncio.run_coroutine_threadsafe(down(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(10)
        self.loop.close()
