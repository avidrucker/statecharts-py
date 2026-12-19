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
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "db")
        stored_timer(p, ManualClock(1000)).start("m", "s")
        assert stored_timer(p, ManualClock(1059)).tick() == 0
        assert stored_timer(p, ManualClock(1060)).tick() == 1


def test_prove_stored_timer_survives_a_reboot():
    """A reboot sets the monotonic clock back; the wall clock moves on."""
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
    """In memory the monotonic clock is right: setting the system time must not fire timers."""
    s = Session(statechart({}, state({"id": "a"}, on_entry(Send("t", delay=60_000)), on("t", "b")), state({"id": "b"})))
    with mock.patch("time.time", lambda: 9e9):
        s._drain_delayed()
    assert s.in_state("a")


def test_control_timer_that_is_not_due_waits():
    log = []
    s, _ = session(state({"id": "a"}, on_entry(Send("t", delay=1000)), *[handle(e, lambda env, d, e=e: log.append(e)) for e in ("t", "e")]))
    s.send("e")
    assert log == ["e"]


def test_prove_overdue_timer_goes_before_a_new_event():
    log = []
    s, _ = session(state({"id": "a"}, on_entry(Send("t", delay=1000)), *[handle(e, lambda env, d, e=e: log.append(e)) for e in ("t", "e")]))
    s.env.event_queue.clock.advance(2)
    s.send("e")
    assert log == ["t", "e"]


def test_prove_a_late_event_cannot_undo_a_timeout():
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
    assert asyncio.run(busy_then_event(1)) == ["e"]


def test_prove_async_overdue_timer_goes_before_a_new_event():
    assert asyncio.run(busy_then_event(80)) == ["t", "e"]


def test_prove_overdue_timer_that_ends_the_session():
    s, _ = session(state({"id": "a"}, on_entry(Send("t", delay=10)), on("t", "f"), on("e", "b")), state({"id": "b"}), final({"id": "f"}))
    s.env.event_queue.clock.advance(1)
    s.send("e")
    assert (s.configuration, s.wm.final_state) == (frozenset(), "f")


def delay(spec):
    from statecharts.algorithm import _parse_delay
    return _parse_delay(spec)


@each("spec,ms", [("1s", 1000), ("1.5s", 1500), (".5s", 500), ("100ms", 100), (250, 250), (None, 0)])
def test_control_round_delays(spec, ms):
    assert delay(spec) == ms


def test_prove_every_millisecond_is_exact():
    wrong = [ms for ms in range(0, 20_000) if delay(f"{ms / 1000:.3f}s") != ms]
    assert not wrong, f"{len(wrong)} wrong, e.g. {wrong[:5]}"
