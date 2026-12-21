from statecharts import (
    Session,
    statechart,
    state,
    transition,
    on,
    send_after,
    ManualClock,
    MemoryEventQueue,
    make_chart,
    make_env,
)


def build():
    chart = make_chart(statechart({"initial": "idle"},
        state({"id": "idle"}, on("begin", "waiting")),
        state({"id": "waiting"},
            *send_after({"id": "to", "event": "expired", "delay": 1000}),
            on("expired", "done"),
            on("cancel", "idle"),
        ),
        state({"id": "done"}),
    ))
    clock = ManualClock()
    env = make_env(chart, event_queue=MemoryEventQueue(clock=clock))
    return Session(chart, env=env), clock


def test_delayed_event_fires_after_delay():
    """
    Rule: W3C SCXML 6.2. A <send> with a delay MUST NOT deliver its event before the delay
      has passed, and MUST deliver it after.
    Given: a session in waiting, which sent expired with a delay of 1000 ms, on a manual clock.
    When: the clock is at 500 ms and then at 1100 ms, with an event processed at each.
    Then: the session is still in waiting at 500 ms and in done at 1100 ms.
    Kind: standard
    Catches: a delay read in the wrong unit, or a delayed event delivered at once or never.
    """
    s, clock = build()
    s.send("begin")
    assert s.in_state("waiting")
    clock.advance(0.5)  # not yet due
    s.send("noop")
    assert s.in_state("waiting")
    clock.advance(0.6)  # now past 1000ms
    s.send("noop")  # any step drains due delayed events
    assert s.in_state("done")


def test_delayed_event_cancelled_on_exit():
    """
    Rule: src/statecharts/convenience.py, send_after: an event sent with send_after MUST be
      cancelled when its state is left, so it is never delivered.
    Given: a session in waiting, which sent expired with a delay of 1000 ms.
    When: cancel moves the session to idle, and then the clock passes 2000 ms.
    Then: the session is still in idle; expired was not delivered.
    Kind: project
    Catches: send_after without the cancel on exit, or a cancel that leaves the timer queued.
    """
    s, clock = build()
    s.send("begin")
    s.send("cancel")  # exits "waiting" -> cancels the pending send
    assert s.in_state("idle")
    clock.advance(2.0)
    s.send("noop")
    assert s.in_state("idle")  # expired never delivered
