"""Clocks, delays, and what goes first when a timer is overdue.

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
import asyncio
import os
import tempfile
import time
from unittest import mock

from statecharts import (
    AsyncSession, ChartRegistry, DurableRuntime, ManualClock, MemoryEventQueue, Script, Send, Session, SqliteStore, final,
    handle, on, on_entry, state, statechart,
)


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


def note(log, x):
    return Script(lambda env, data: log.append(x))


def session(*children, **kw):
    """A session on a manual clock. Returns (session, pass_time)."""
    clock = ManualClock()
    s = Session(statechart({}, *children), event_queue=MemoryEventQueue(clock=clock), **kw)

    def pass_time(seconds):
        clock.advance(seconds)
        s._drain_delayed()
    return s, pass_time


def stored_timer(path, clock=None):
    reg = ChartRegistry().register("m", statechart({}, state({"id": "a"}, on_entry(Send("t", delay=60_000)), on("t", "b")),
                                                   state({"id": "b"})))
    return DurableRuntime(SqliteStore(path, **({"clock": clock} if clock else {})), reg)


def test_control_stored_timer_with_an_explicit_clock():
    """
    Rule: docs/guide/durability.md, Clocks: a stored timer MUST fire when the store's clock
      reaches its due time, and MUST NOT fire before.
    Given: a SQLite store where state a sent t with a delay of 60 s, started at clock 1000 s.
    When: tick runs at clock 1059 s, and then at 1060 s.
    Then: tick delivers 0 events at 1059 s and 1 at 1060 s.
    Kind: project
    Catches: a reboot fix that breaks timers with an explicit clock (control arm).
    """
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "db")
        stored_timer(p, ManualClock(1000)).start("m", "s")
        assert stored_timer(p, ManualClock(1059)).tick() == 0
        assert stored_timer(p, ManualClock(1060)).tick() == 1


def test_prove_stored_timer_survives_a_reboot():
    """
    Rule: docs/guide/durability.md, Clocks; fixed in e3d0c47. Stores MUST keep due times in
      wall-clock time, so a timer fires on time after a reboot sets the monotonic clock back.
    Given: a timer of 60 s stored at monotonic 500,000 s and wall 1.8e9 s.
    When: tick runs at monotonic 30 s with wall 1.8e9 + 59 s, then with wall 1.8e9 + 61 s.
    Then: tick delivers 0 events, then 1.
    Kind: regression
    Catches: due times stored on the monotonic clock, which wait for days after a reboot.
    """
    def tick(path, monotonic, wall, start=False):
        with mock.patch("time.monotonic", lambda: monotonic), mock.patch("time.time", lambda: wall):
            runtime = stored_timer(path)
            return runtime.start("m", "s") if start else runtime.tick()

    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "db")
        tick(p, 500_000.0, 1.8e9, start=True)
        assert tick(p, 30.0, 1.8e9 + 59) == 0
        assert tick(p, 30.0, 1.8e9 + 61) == 1


def test_control_in_memory_timers_ignore_wall_clock_changes():
    """
    Rule: src/statecharts/event_queue.py: timers in memory MUST use the monotonic clock, so a
      change to the system time MUST NOT fire them.
    Given: a session in memory whose state a sent t with a delay of 60 s.
    When: the wall clock is set to 9e9 s and due timers are delivered.
    Then: the session is still in a.
    Kind: project
    Catches: a reboot fix that moves in-memory timers to the wall clock (control arm).
    """
    s = Session(statechart({}, state({"id": "a"}, on_entry(Send("t", delay=60_000)), on("t", "b")), state({"id": "b"})))
    with mock.patch("time.time", lambda: 9e9):
        s._drain_delayed()
    assert s.in_state("a")


def test_control_timer_that_is_not_due_waits():
    """
    Rule: W3C SCXML 6.2. A delayed event MUST NOT be delivered before its delay.
    Given: state a sent t with a delay of 1 s; t and e are each logged; no time has passed.
    When: e is sent.
    Then: the log is ["e"].
    Kind: standard
    Catches: a fix for overdue timers that delivers timers early (control arm).
    """
    log = []
    s, _ = session(state({"id": "a"}, on_entry(Send("t", delay=1000)), *[handle(e, lambda env, d, e=e: log.append(e)) for e in ("t", "e")]))
    s.send("e")
    assert log == ["e"]


def test_prove_overdue_timer_goes_before_a_new_event():
    """
    Rule: W3C SCXML 6.2, Appendix D; fixed in e3d0c47. A delayed event enters the external
      queue when its delay ends, so it MUST be processed before an event sent after that.
    Given: state a sent t with a delay of 1 s; 2 s have passed.
    When: e is sent.
    Then: the log is ["t", "e"].
    Kind: standard
    Catches: due timers delivered only after the new event.
    """
    log = []
    s, _ = session(state({"id": "a"}, on_entry(Send("t", delay=1000)), *[handle(e, lambda env, d, e=e: log.append(e)) for e in ("t", "e")]))
    s.env.event_queue.clock.advance(2)
    s.send("e")
    assert log == ["t", "e"]


def test_prove_a_late_event_cannot_undo_a_timeout():
    """
    Rule: W3C SCXML 6.2, Appendix D; fixed in e3d0c47. A timeout that came due before an
      event MUST be processed first, so the event cannot undo it.
    Given: waiting sent timeout with a delay of 1 s (-> failed); ok goes to done; 5 s passed.
    When: ok is sent.
    Then: the session is in failed.
    Kind: standard
    Catches: an overdue timeout processed after the late event, which then wins.
    """
    s, _ = session(state({"id": "waiting"}, on_entry(Send("timeout", delay=1000)), on("timeout", "failed"), on("ok", "done")),
                   state({"id": "done"}), state({"id": "failed"}))
    s.env.event_queue.clock.advance(5)
    s.send("ok")
    assert s.in_state("failed")


async def busy_then_event(busy_ms):
    """The event loop is blocked for `busy_ms`, and then an event arrives. The timer is due after 50 ms."""
    log = []
    s = AsyncSession(statechart({}, state({"id": "a"}, on_entry(Send("t", delay=50)),
        handle("t", lambda env, d: log.append("t")), on("e", "b")), state({"id": "b"}, on_entry(note(log, "e")), on("t", "f"), on("stop", "f")),
        final({"id": "f"})))
    task = asyncio.ensure_future(s.run())
    await asyncio.sleep(0.005)
    time.sleep(busy_ms / 1000)
    await s.send("e")
    await s.send("stop")
    await asyncio.wait_for(task, 1)
    return log


def test_control_async_event_before_the_timer_is_due():
    """
    Rule: W3C SCXML 6.2. In an AsyncSession, an event sent before a timer is due MUST be
      processed first.
    Given: an AsyncSession whose state a sent t with a delay of 50 ms; the event loop is
      blocked for 1 ms.
    When: e and then stop are sent.
    Then: the log is ["e"].
    Kind: standard
    Catches: an async fix that delivers timers before they are due (control arm).
    """
    assert asyncio.run(busy_then_event(1)) == ["e"]


def test_prove_async_overdue_timer_goes_before_a_new_event():
    """
    Rule: W3C SCXML 6.2, Appendix D; fixed in e3d0c47. In an AsyncSession, a timer that came
      due while the event loop was blocked MUST be processed before an event sent after it.
    Given: the same, but the event loop is blocked for 80 ms.
    When: e and then stop are sent.
    Then: the log is ["t", "e"].
    Kind: standard
    Catches: an async loop that takes the queued event before checking due timers.
    """
    assert asyncio.run(busy_then_event(80)) == ["t", "e"]


def test_prove_overdue_timer_that_ends_the_session():
    """
    Rule: W3C SCXML 6.2, Appendix D; fixed in e3d0c47. An overdue timer that ends the session
      MUST be processed before the new event, which then has no effect.
    Given: state a sent t with a delay of 10 ms (t -> final f; e -> b); 1 s has passed.
    When: e is sent.
    Then: the session has ended (f is its only top-level final) and the configuration is empty.
    Kind: standard
    Catches: the new event processed first, so the session ends up in b.
    """
    s, _ = session(state({"id": "a"}, on_entry(Send("t", delay=10)), on("t", "f"), on("e", "b")), state({"id": "b"}), final({"id": "f"}))
    s.env.event_queue.clock.advance(1)
    s.send("e")
    assert (s.running, s.configuration) == (False, frozenset())


def delay(spec):
    from statecharts.algorithm import _parse_delay
    return _parse_delay(spec)


@each("spec,ms", [("1s", 1000), ("1.5s", 1500), (".5s", 500), ("100ms", 100), (250, 250), (None, 0)])
def test_control_round_delays(spec, ms):
    """
    Rule: W3C SCXML 6.2.2 (CSS2 time values); src/statecharts/algorithm.py, _parse_delay: a
      delay MUST be read in seconds ("s") or milliseconds ("ms"), a number MUST count as ms,
      and None MUST count as 0.
    Given: "1s", "1.5s", ".5s", "100ms", 250 and None.
    When: each is parsed.
    Then: they give 1000, 1500, 500, 100, 250 and 0 ms.
    Kind: standard
    Catches: a precision fix that breaks the units (control arm).
    """
    assert delay(spec) == ms


def test_prove_every_millisecond_is_exact():
    """
    Rule: W3C SCXML 6.2.2; src/statecharts/algorithm.py, _parse_delay: a delay in seconds with
      three decimals MUST give the exact number of milliseconds.
    Given: every value from "0.000s" to "19.999s".
    When: each is parsed.
    Then: each gives its own millisecond count, with none off by one.
    Kind: standard
    Catches: int(float(s) * 1000), which truncates 187 of these values, the first being
      "1.001s" to 1000 ms.
    """
    wrong = [ms for ms in range(0, 20_000) if delay(f"{ms / 1000:.3f}s") != ms]
    assert not wrong, f"{len(wrong)} wrong, e.g. {wrong[:5]}"
