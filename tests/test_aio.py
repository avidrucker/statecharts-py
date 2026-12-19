import asyncio

from statecharts import (
    AsyncSession, statechart, state, on, on_entry, transition, send_after, Send, OnEntry,
)


def run(coro):
    return asyncio.run(coro)


def test_async_processes_external_events():
    """
    Rule: src/statecharts/aio.py: AsyncSession.run MUST process each event given to send, in
      the order sent.
    Given: an AsyncSession in idle, with run() started as a task.
    When: start is sent, and 20 ms later stop.
    Then: the session is in working 20 ms after start, and in idle 20 ms after stop.
    Kind: project
    Catches: an async loop that never takes events from its queue, or takes them out of order.
    """
    chart = statechart({"initial": "idle"},
        state({"id": "idle"}, on("start", "working")),
        state({"id": "working"}, on("stop", "idle")),
    )

    async def scenario():
        s = AsyncSession(chart)
        task = asyncio.create_task(s.run())
        await s.send("start")
        await asyncio.sleep(0.02)
        assert s.in_state("working")
        await s.send("stop")
        await asyncio.sleep(0.02)
        assert s.in_state("idle")
        task.cancel()

    run(scenario())


def test_async_delayed_send_fires_in_real_time():
    # 60ms delayed self-event drives idle -> done
    """
    Rule: src/statecharts/aio.py: AsyncSession MUST deliver a delayed <send> when its delay has
      passed in wall-clock time, without any further event to wake it.
    Given: an AsyncSession whose state idle sends tick to itself with a delay of 60 ms on entry.
    When: run() runs with no other event.
    Then: the session is in idle at 20 ms and in done at 100 ms.
    Kind: project
    Catches: an async loop that does not wake up for a timer, or delivers it at once.
    """
    chart = statechart({"initial": "idle"},
        state({"id": "idle"},
            on_entry(Send("tick", delay=60)),
            on("tick", "done"),
        ),
        state({"id": "done"}),
    )

    async def scenario():
        s = AsyncSession(chart)
        task = asyncio.create_task(s.run())
        await asyncio.sleep(0.02)
        assert s.in_state("idle")  # not yet
        await asyncio.sleep(0.08)  # past 60ms
        assert s.in_state("done")
        task.cancel()

    run(scenario())


def test_async_run_returns_when_machine_finishes():
    """
    Rule: src/statecharts/aio.py; W3C SCXML Appendix D: when the session reaches a top-level
      <final>, AsyncSession.run MUST return its working memory.
    Given: an AsyncSession that reaches final fin after a delayed send of 30 ms.
    When: run() is awaited, with a limit of 1 s.
    Then: it returns in time, with running False and final_state "fin".
    Kind: project
    Catches: an async loop that keeps waiting after the session has ended.
    """
    from statecharts import final
    chart = statechart({"initial": "go"},
        state({"id": "go"}, on_entry(Send("end", delay=30)), on("end", "fin")),
        final({"id": "fin"}),
    )

    async def scenario():
        s = AsyncSession(chart)
        wm = await asyncio.wait_for(s.run(), timeout=1.0)
        assert not wm.running
        assert wm.final_state == "fin"

    run(scenario())


def test_async_configuration_is_the_active_states():
    """
    Rule: src/statecharts/aio.py: AsyncSession.configuration MUST be the set of active states.
    Given: an AsyncSession of a chart with compound p, whose child a is its initial state.
    When: configuration is read, before and after go moves a to b.
    Then: frozenset({"p", "a"}), then frozenset({"p", "b"}).
    Kind: project
    Catches: a configuration property that returns None or a stale value.
    """
    chart = statechart({"initial": "p"},
        state({"id": "p", "initial": "a"},
            state({"id": "a"}, on("go", "b")),
            state({"id": "b"})),
    )

    async def scenario():
        s = AsyncSession(chart)
        before = s.configuration
        task = asyncio.create_task(s.run())
        await s.send("go")
        await asyncio.sleep(0.02)
        task.cancel()
        return before, s.configuration

    assert run(scenario()) == (frozenset({"p", "a"}), frozenset({"p", "b"}))
