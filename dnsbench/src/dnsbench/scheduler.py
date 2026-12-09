"""Clock-independent dispatcher that enforces the load limits.

The dispatcher decides *which* lookup may start *when*. It holds no clock and
does no I/O, so the same logic drives the real runner and the virtual-clock
simulation used by tests and by the time estimate.

Rules (all enforced here, whatever the transport):

* at most ``per_server_concurrency`` (1) active lookup per server;
* at most ``global_concurrency`` (8) active lookups overall;
* starts per server spaced by ``1 / per_server_rate`` (0.5 s);
* starts overall spaced by ``1 / global_rate`` (1/12 s);
* a Repeat may start only ``repeat_pause_s`` after its First finished (also
  after a failed First);
* First and Negative lookups start in plan order (this keeps the seeded
  rotation of which server asks first), except that a server that is busy
  with a lookup in flight is skipped, so a slow or dead server only holds back
  its own queue;
* Repeats are exempt from the ordering; among eligible lookups the one earliest
  in the plan order wins.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .plan import Limits, PlannedLookup


class Dispatcher:
    def __init__(self, items: Iterable[PlannedLookup], server_count: int, limits: Limits) -> None:
        self.limits = limits
        self._pending: list[list[PlannedLookup]] = [[] for _ in range(server_count)]
        # Pending First/Negative lookups per server, in plan order.
        self._ordered: list[deque[PlannedLookup]] = [deque() for _ in range(server_count)]
        for it in sorted(items, key=lambda x: x.seq):
            self._pending[it.server].append(it)
            if it.depends_on is None:
                self._ordered[it.server].append(it)
        self._busy = [0] * server_count
        self._server_next = [0.0] * server_count
        self._global_next = 0.0
        self.active = 0
        self._due: dict[int, float] = {}
        self._server_gap = 1.0 / limits.per_server_rate
        self._global_gap = 1.0 / limits.global_rate
        self.started = 0
        self.completed = 0

    @property
    def done(self) -> bool:
        return self.active == 0 and not any(self._pending)

    @property
    def remaining(self) -> int:
        return sum(len(p) for p in self._pending)

    def _order_blocked(self, item: PlannedLookup) -> bool:
        """True if an earlier ordered lookup on an idle server has not started yet.

        An idle server's earliest pending ordered lookup is the head of its
        queue, so comparing queue heads is enough (O(servers)).
        """
        conc = self.limits.per_server_concurrency
        for s, q in enumerate(self._ordered):
            if q and q[0].seq < item.seq and self._busy[s] < conc:
                return True
        return False

    def _eligible_head(self, s: int, now: float) -> PlannedLookup | None:
        for it in self._pending[s]:
            if it.depends_on is None:
                return None if self._order_blocked(it) else it
            due = self._due.get(it.depends_on)
            if due is not None and due <= now:
                return it
        return None

    def ready(self, now: float) -> PlannedLookup | None:
        """The lookup to start now, or None."""
        if self.active >= self.limits.global_concurrency or now < self._global_next:
            return None
        best: PlannedLookup | None = None
        for s, pend in enumerate(self._pending):
            if not pend or self._busy[s] >= self.limits.per_server_concurrency:
                continue
            if now < self._server_next[s]:
                continue
            it = self._eligible_head(s, now)
            if it is not None and (best is None or it.seq < best.seq):
                best = it
        return best

    def start(self, it: PlannedLookup, now: float) -> None:
        self._pending[it.server].remove(it)
        if it.depends_on is None:
            q = self._ordered[it.server]
            if q and q[0] is it:
                q.popleft()
            else:  # pragma: no cover - ordered lookups always start from the head
                q.remove(it)
        self._busy[it.server] += 1
        self.active += 1
        self.started += 1
        self._server_next[it.server] = now + self._server_gap
        self._global_next = now + self._global_gap

    def complete(self, it: PlannedLookup, now: float) -> None:
        self._busy[it.server] -= 1
        self.active -= 1
        self.completed += 1
        if it.series == "first":
            self._due[it.seq] = now + self.limits.repeat_pause_s

    def first_finished_at(self, first_seq: int) -> float | None:
        due = self._due.get(first_seq)
        return None if due is None else due - self.limits.repeat_pause_s

    def next_wakeup(self, now: float) -> float | None:
        """Earliest time a lookup could become ready without any completion."""
        if self.active >= self.limits.global_concurrency:
            return None
        best: float | None = None
        for s, pend in enumerate(self._pending):
            if not pend or self._busy[s] >= self.limits.per_server_concurrency:
                continue
            t_item: float | None = None
            for it in pend:
                if it.depends_on is None:
                    if not self._order_blocked(it):
                        t_item = now
                    break
                due = self._due.get(it.depends_on)
                if due is not None and (t_item is None or due < t_item):
                    t_item = due
            if t_item is None:
                continue
            t = max(t_item, self._server_next[s], self._global_next)
            if best is None or t < best:
                best = t
        return best

    def drop_pending(self) -> int:
        n = self.remaining
        self._pending = [[] for _ in self._pending]
        self._ordered = [deque() for _ in self._ordered]
        return n


@dataclass(slots=True)
class SimEvent:
    item: PlannedLookup
    start: float
    end: float


def simulate(
    items: list[PlannedLookup],
    server_count: int,
    limits: Limits,
    duration: Callable[[PlannedLookup], float],
) -> list[SimEvent]:
    """Run the dispatcher on a virtual clock. ``duration`` gives seconds per lookup."""
    d = Dispatcher(items, server_count, limits)
    now = 0.0
    running: list[tuple[float, int, PlannedLookup, float]] = []
    events: list[SimEvent] = []
    while not d.done:
        while (it := d.ready(now)) is not None:
            d.start(it, now)
            dur = min(max(duration(it), 0.0), limits.timeout_s)
            heapq.heappush(running, (now + dur, it.seq, it, now))
        candidates = []
        if running:
            candidates.append(running[0][0])
        w = d.next_wakeup(now)
        if w is not None and w > now:
            candidates.append(w)
        if not candidates:  # pragma: no cover - defensive, would be a dispatcher bug
            raise RuntimeError("dispatcher stalled")
        now = min(candidates)
        while running and running[0][0] <= now:
            end, _, it, start = heapq.heappop(running)
            d.complete(it, end)
            events.append(SimEvent(it, start, end))
    return events


def estimate_seconds(
    items: list[PlannedLookup], server_count: int, limits: Limits, typical_s: float = 0.04
) -> float:
    if not items:
        return 0.0
    ev = simulate(items, server_count, limits, lambda _it: typical_s)
    return max(e.end for e in ev)
