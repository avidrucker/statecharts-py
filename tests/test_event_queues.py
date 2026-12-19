"""Queues other than the default one (#46).

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
import asyncio
import time

from statecharts import AsyncSession, Event, MemoryEventQueue, Send, final, on, on_entry, state, statechart


def each(names, cases):
    """Run a test once for each case: pytest's parametrize, without needing pytest (RULES E1)."""
    names = names.split(",")

    def wrap(test):
        def run(**outer):
            for case in cases:
                args = dict(zip(names, case if len(names) > 1 else (case,)), **outer)
                try:
                    test(**args)
                except Exception as exc:
                    raise AssertionError(f"{args}: {exc!r}") from exc
        run.__name__, run.__doc__ = test.__name__, test.__doc__
        return run
    return wrap


async def finishes(chart, **kw):
    s = AsyncSession(chart, **kw)
    try:
        await asyncio.wait_for(s.run(), 1.5)
    except asyncio.TimeoutError:
        return False
    return not s.running


def timer_chart(delay=50):
    """Ends after `delay` ms."""
    return statechart({}, state({"id": "c"}, on_entry(Send("t", delay=delay)), on("t", "d")), final({"id": "d"}))


class OtherQueue:
    """Follows the EventQueue protocol, with names of its own inside."""

    def __init__(self):
        self.items = []

    def send(self, event, *, delay=0, sendid=None):
        self.items.append((time.monotonic() + delay / 1000, event, sendid))

    def cancel(self, sendid):
        self.items = [i for i in self.items if i[2] != sendid]

    def tick(self, now=None):
        now = time.monotonic()
        due = [i for i in self.items if i[0] <= now]
        self.items = [i for i in self.items if i[0] > now]
        return [i[1] for i in due]


class OtherQueueWithHook(OtherQueue):
    reads = 0

    def tick(self, now=None):
        self.reads += 1
        return super().tick(now)

    def time_to_next(self):
        return max(0.0, min(i[0] for i in self.items) - time.monotonic()) if self.items else None


def test_control_the_default_queue():
    """
    Rule: src/statecharts/aio.py: an AsyncSession with the default queue MUST deliver a delayed
      <send> and end.
    Given: a chart that sends t to itself with a delay of 50 ms and ends on t.
    When: run() is awaited, with a limit of 1.5 s.
    Then: the session ends in time.
    Kind: project
    Catches: a change for #46 that breaks the default queue (control arm).
    """
    assert asyncio.run(finishes(timer_chart()))


@each("queue", [OtherQueue, OtherQueueWithHook])
def test_prove_delayed_sends_fire_with_another_queue(queue):
    """
    Rule: #46: an AsyncSession MUST deliver delayed sends with any queue that follows the
      EventQueue protocol (send, cancel, tick), whether or not it has time_to_next.
    Given: the same chart, with OtherQueue, and then with OtherQueueWithHook.
    When: run() is awaited, with a limit of 1.5 s.
    Then: the session ends in time with each queue.
    Kind: regression
    Catches: an async loop that reads the default queue's private fields, so another queue's
      timers never fire.
    """
    assert asyncio.run(finishes(timer_chart(), event_queue=queue()))


def test_prove_a_queue_with_the_hook_is_not_polled():
    """
    Rule: #46: when the queue has time_to_next, an AsyncSession MUST sleep until the next event
      is due instead of polling the queue.
    Given: a chart that ends after a delayed send of 300 ms, on OtherQueueWithHook, which
      counts its tick calls.
    When: run() is awaited.
    Then: the session ends, and tick was called fewer than 8 times.
    Kind: regression
    Catches: an async loop that polls the queue on a short fixed interval.
    """
    q = OtherQueueWithHook()
    assert asyncio.run(finishes(timer_chart(delay=300), event_queue=q)) and q.reads < 8


def test_prove_the_default_queue_tells_the_time_to_the_next_event():
    """
    Rule: #46; src/statecharts/event_queue.py, time_to_next: MemoryEventQueue.time_to_next MUST
      return the seconds until the earliest pending event, or None when none is pending.
    Given: an empty MemoryEventQueue.
    When: x is sent with a delay of 5000 ms and y with a delay of 1000 ms.
    Then: time_to_next is None before the sends, and between 0.5 and 1 after them.
    Kind: regression
    Catches: time_to_next that returns the latest event's time, or not None for an empty queue.
    """
    q = MemoryEventQueue()
    assert q.time_to_next() is None
    q.send(Event("x"), delay=5000)
    q.send(Event("y"), delay=1000)
    assert 0.5 < q.time_to_next() <= 1
