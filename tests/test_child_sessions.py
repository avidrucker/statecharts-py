"""Timers, exit actions and working memory of invoked charts.

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
import asyncio
import random

from statecharts import (
    AsyncSession, Cancel, ManualClock, MemoryEventQueue, Script, Send, Session, final, handle, initialize, invoke,
    make_chart, make_env, on, on_entry, on_exit, parallel, process_event, state, statechart, transition,
)


def note(log, x):
    return Script(lambda env, data: log.append(x))


def note_data(log, event):
    return handle(event, lambda env, data: log.append(data["_event"]["data"]))


def session(*children, **kw):
    """A session on a manual clock. Returns (session, pass_time)."""
    clock = ManualClock()
    s = Session(statechart({}, *children), event_queue=MemoryEventQueue(clock=clock), **kw)

    def pass_time(seconds):
        clock.advance(seconds)
        s._drain_delayed()
    return s, pass_time


async def finishes(chart, **kw):
    s = AsyncSession(chart, **kw)
    try:
        await asyncio.wait_for(s.run(), 1.5)
    except asyncio.TimeoutError:
        return False
    return not s.running


def timer_child(*path, delay=50, target=None):
    """Waits `delay` ms, then ends, or sends `t` to `target`. `path` nests it in more children."""
    if path:
        return statechart({}, state({"id": "m"}, invoke({"id": path[0], "content": timer_child(*path[1:], delay=delay)}),
                                    on(f"done.invoke.{path[0]}", "mf")), final({"id": "mf"}))
    kw = {"target": target} if target else {}
    return statechart({}, state({"id": "c"}, on_entry(Send("t", delay=delay, **kw)), on("t", "d")), final({"id": "d"}))


def parent_of(child, event="done.invoke.kid"):
    return (state({"id": "a"}, invoke({"id": "kid", "content": child}), on(event, "b"), on("leave", "gone")),
            final({"id": "b"}), state({"id": "gone"}, on(event, "b")))


def test_control_child_that_ends_at_once():
    s, _ = session(*parent_of(statechart({}, final({"id": "d"}))))
    assert s.wm.final_state == "b"


def test_control_timer_of_the_parent_itself():
    s, pass_time = session(state({"id": "a"}, on_entry(Send("t", delay=50)), on("t", "b")), state({"id": "b"}))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert s.in_state("b")


def test_prove_child_timer_fires_on_time():
    s, pass_time = session(*parent_of(timer_child()))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert s.wm.final_state == "b"


def test_prove_delayed_send_to_the_parent_arrives_on_time():
    s, pass_time = session(*parent_of(timer_child(target="#_parent"), event="t"))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert s.wm.final_state == "b"


def test_prove_timer_of_a_great_grandchild_fires():
    s, pass_time = session(*parent_of(timer_child("g1", "g2")))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert s.wm.final_state == "b"


def test_prove_async_session_wakes_up_for_a_child_timer():
    assert asyncio.run(finishes(statechart({}, *parent_of(timer_child()))))


def test_control_async_session_wakes_up_for_its_own_timer():
    assert asyncio.run(finishes(timer_child()))


def test_control_leaving_the_state_ends_the_childs_timers():
    for child in (timer_child(target="#_parent"), timer_child("g1")):
        s, pass_time = session(*parent_of(child, event="t"))
        s.send("leave")
        pass_time(1)
        assert s.in_state("gone")


def test_prove_a_restarted_child_does_not_get_the_old_childs_timer():
    s, pass_time = session(state({"id": "a"}, invoke({"id": "kid", "content": timer_child()}),
                                 on("again", "a"), on("done.invoke.kid", "b")), state({"id": "b"}))
    pass_time(0.030)
    s.send("again")
    pass_time(0.030)     # the first child would be done now
    assert s.in_state("a")
    pass_time(0.020)
    assert s.in_state("b")


def test_prove_child_and_parent_can_use_the_same_send_id():
    """W3C test 207: cancelling a send id must not reach into another session."""
    child = statechart({}, state({"id": "c"}, on_entry(Send("t", delay=50, id="x")), on("t", "d")), final({"id": "d"}))
    s, pass_time = session(
        state({"id": "a"}, on_entry(Send("mine", delay=40, id="x")), invoke({"id": "kid", "content": child}),
              handle("mine", lambda env, data: None), on("done.invoke.kid", "b"),
              transition({"event": "cancel"}, Cancel("x"))),
        state({"id": "b"}))
    s.send("cancel")
    pass_time(1)
    assert s.in_state("b")


def test_prove_child_can_cancel_its_own_timer_only():
    log = []
    child = statechart({}, state({"id": "c"}, on_entry(Send("t1", delay=10, id="x"), Send("t2", delay=20, id="y"), Cancel("x")),
                                 handle("t1", lambda env, data: log.append("t1")), on("t2", "d")), final({"id": "d"}))
    s, pass_time = session(state({"id": "a"}, on_entry(Send("mine", delay=10, id="x")), invoke({"id": "kid", "content": child}),
                                 handle("mine", lambda env, data: log.append("mine")), on("done.invoke.kid", "b")), state({"id": "b"}))
    pass_time(1)
    assert s.in_state("b") and log == ["mine"]


def test_prove_random_timers_in_nested_children_fire_in_order_of_time():
    """300 random trees of child charts. The model is simple: every timer reports to the root at its own time."""
    rnd = random.Random(1216)
    for _ in range(300):
        fired, want = [], []

        def build(depth, start=[0]):
            name = f"n{start[0]}"
            start[0] += 1
            delays = rnd.sample(range(1, 400), rnd.randint(1, 3))
            want.extend((d, name) for d in delays)
            kids = [invoke({"id": f"k{i}", "content": build(depth - 1)}) for i in range(rnd.randint(0, 2))] if depth else []
            return statechart({}, state({"id": "s"},
                on_entry(*[Send("t", delay=d, data={"d": d}) for d in delays]), *kids,
                handle("t", lambda env, data, n=name: fired.append((data["_event"]["data"]["d"], n)))))
        clock = ManualClock()
        s = Session(build(3), event_queue=MemoryEventQueue(clock=clock))
        while clock.now() < 0.4:
            clock.advance(rnd.choice([0.001, 0.01, 0.05]))
            s._drain_delayed()
        assert [d for d, _ in fired] == sorted(d for d, _ in want)
        assert sorted(fired) == sorted(want)


def exiting_child(log, name="c", inner=None):
    kids = [invoke({"id": "inner", "content": inner})] if inner else []
    return statechart({}, state({"id": "c"}, on_exit(note(log, name), Send("bye", target="#_parent")), *kids,
                                on("end", "f")), final({"id": "f"}))


def test_control_child_that_ends_by_itself():
    log = []
    s, _ = session(state({"id": "a"}, invoke({"id": "kid", "content": exiting_child(log), "autoforward": True}),
                         on("done.invoke.kid", "b")), state({"id": "b"}))
    s.send("end")
    assert log == ["c"] and s.in_state("b")


def test_prove_child_runs_exit_actions_when_its_state_is_left():
    log = []
    s, _ = session(state({"id": "a"}, on_exit(note(log, "a")), invoke({"content": exiting_child(log)}), on("go", "b")),
                   state({"id": "b"}, on_entry(note(log, "b")), note_data(log, "bye")))
    s.send("go")
    assert log == ["a", "c", "b"]   # and no "bye": W3C 6.4.3 ignores what a cancelled child sends


def test_prove_child_runs_exit_actions_when_the_parent_ends():
    log = []
    s, _ = session(parallel({"id": "p"}, state({"id": "x"}, invoke({"content": exiting_child(log)})), state({"id": "y"}, on("go", "f"))),
                   final({"id": "f"}))
    s.send("go")
    assert log == ["c"] and not s.running


def test_prove_parent_ends_while_the_invoking_state_is_active():
    log = []
    child = exiting_child(log)
    grandparent, _ = session(state({"id": "g"}, invoke({"content": statechart({}, state({"id": "m"}, invoke({"content": child})))}),
                                   on("go", "h")), state({"id": "h"}))
    grandparent.send("go")
    assert log == ["c"]


def test_prove_grandchildren_stop_before_children():
    log = []
    s, _ = session(state({"id": "a"}, invoke({"content": exiting_child(log, "child", exiting_child(log, "grandchild"))}), on("go", "b")),
                   state({"id": "b"}))
    s.send("go")
    assert log == ["child", "grandchild"]  # SCXML: exit actions of a state, then its invocations


def test_control_a_finished_child_does_not_exit_twice():
    log = []
    s, _ = session(state({"id": "a"}, invoke({"id": "kid", "content": exiting_child(log), "autoforward": True}), on("go", "b")),
                   state({"id": "b"}))
    s.send("end")
    s.send("go")
    assert log == ["c"]


def test_prove_a_child_session_in_old_memory_is_left_alone():
    ch = make_chart(statechart({}, state({"id": "a"}, invoke({"id": "kid", "autoforward": True, "content":
        statechart({}, state({"id": "c1"}, on("e", "c2")), state({"id": "c2"}))}))))
    env = make_env(ch)
    old = initialize(env)
    new = process_event(env, old, "e")
    assert new.invocations["kid"].wm.configuration == {"c2"}
    assert old.invocations["kid"].wm.configuration == {"c1"}
