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
    """
    Rule: W3C SCXML 6.4, Appendix D. When an invoked child ends, the parent MUST receive
      done.invoke.<id>.
    Given: state a invokes kid, a chart that starts in its final state; done.invoke.kid goes to
      the final b.
    When: the session starts.
    Then: the session has ended (b is its only top-level final).
    Kind: standard
    Catches: a fix for child timers that breaks done.invoke (control arm).
    """
    s, _ = session(*parent_of(statechart({}, final({"id": "d"}))))
    assert not s.running


def test_control_timer_of_the_parent_itself():
    """
    Rule: W3C SCXML 6.2. A delayed send MUST be delivered when its delay has passed, and not
      before.
    Given: state a sent t with a delay of 50 ms (t -> b), on a manual clock.
    When: 49 ms pass, and then 1 ms more.
    Then: the session is in a after 49 ms, and in b after 50 ms.
    Kind: standard
    Catches: a fix for child timers that changes the parent's own timers (control arm).
    """
    s, pass_time = session(state({"id": "a"}, on_entry(Send("t", delay=50)), on("t", "b")), state({"id": "b"}))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert s.in_state("b")


def test_prove_child_timer_fires_on_time():
    """
    Rule: W3C SCXML 6.2, 6.4; fixed in 02902cd. A delayed send of an invoked child MUST be delivered to the
      child when its delay has passed.
    Given: a invokes kid, which ends 50 ms after its timer; done.invoke.kid goes to final b.
    When: 49 ms pass, and then 1 ms more.
    Then: the session is in a after 49 ms, and has ended (in its only top-level final b) after 50 ms.
    Kind: standard
    Catches: a child's delayed sends that are never delivered, because only the parent's queue
      is checked.
    """
    s, pass_time = session(*parent_of(timer_child()))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert not s.running


def test_prove_delayed_send_to_the_parent_arrives_on_time():
    """
    Rule: W3C SCXML 6.2, 6.4; fixed in 02902cd. A delayed send from a child to #_parent MUST reach the parent
      when its delay has passed.
    Given: a invokes kid, which sends t to #_parent with a delay of 50 ms; t goes to final b.
    When: 49 ms pass, and then 1 ms more.
    Then: the session is in a after 49 ms, and has ended (in its only top-level final b) after 50 ms.
    Kind: standard
    Catches: a child's delayed send to its parent lost or delivered at once.
    """
    s, pass_time = session(*parent_of(timer_child(target="#_parent"), event="t"))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert not s.running


def test_prove_timer_of_a_great_grandchild_fires():
    """
    Rule: W3C SCXML 6.2, 6.4; fixed in 02902cd. Timers MUST fire at every depth of invoked children.
    Given: a invokes a chain of three charts (g1, g2, then the timer child), each ending when
      its own child ends; done.invoke.kid goes to final b.
    When: 49 ms pass, and then 1 ms more.
    Then: the session is in a after 49 ms, and has ended (in its only top-level final b) after 50 ms.
    Kind: standard
    Catches: timers checked only one level of children deep.
    """
    s, pass_time = session(*parent_of(timer_child("g1", "g2")))
    pass_time(0.049)
    assert s.in_state("a")
    pass_time(0.001)
    assert not s.running


def test_prove_async_session_wakes_up_for_a_child_timer():
    """
    Rule: src/statecharts/aio.py; fixed in 02902cd. An AsyncSession MUST wake up when a child's timer is due.
    Given: an AsyncSession whose state a invokes a child that ends after a timer of 50 ms.
    When: run() is awaited, with a limit of 1.5 s.
    Then: the session ends in time.
    Kind: project
    Catches: an async loop that sleeps until its own next timer and never sees the child's.
    """
    assert asyncio.run(finishes(statechart({}, *parent_of(timer_child()))))


def test_control_async_session_wakes_up_for_its_own_timer():
    """
    Rule: src/statecharts/aio.py. An AsyncSession MUST wake up when its own timer is due.
    Given: an AsyncSession of the timer chart itself, which ends after 50 ms.
    When: run() is awaited, with a limit of 1.5 s.
    Then: the session ends in time.
    Kind: project
    Catches: a fix for child timers that breaks the session's own timers (control arm).
    """
    assert asyncio.run(finishes(timer_child()))


def test_control_leaving_the_state_ends_the_childs_timers():
    """
    Rule: W3C SCXML 6.4.2. Leaving the invoking state MUST cancel the child, so its pending
      timers never deliver.
    Given: a invokes a child that sends t to #_parent after 50 ms (or a chain through g1);
      leave goes to gone, where t would go to b.
    When: leave is sent, and 1 s passes.
    Then: the session is in gone, for both children.
    Kind: standard
    Catches: a fix that keeps a cancelled child's timers running (control arm).
    """
    for child in (timer_child(target="#_parent"), timer_child("g1")):
        s, pass_time = session(*parent_of(child, event="t"))
        s.send("leave")
        pass_time(1)
        assert s.in_state("gone")


def test_prove_a_restarted_child_does_not_get_the_old_childs_timer():
    """
    Rule: W3C SCXML 6.4.2; fixed in 02902cd. A child started again on re-entry MUST NOT receive the timer
      of the child it replaces.
    Given: a invokes kid, which ends 50 ms after it starts; again re-enters a.
    When: 30 ms pass, again is sent, 30 ms pass, and 20 ms more.
    Then: the session is in a at 60 ms (when the first child would have ended), and in b at
      80 ms (when the second does).
    Kind: standard
    Catches: timers keyed by invoke id, so the new child receives the old child's timer.
    """
    s, pass_time = session(state({"id": "a"}, invoke({"id": "kid", "content": timer_child()}),
                                 on("again", "a"), on("done.invoke.kid", "b")), state({"id": "b"}))
    pass_time(0.030)
    s.send("again")
    pass_time(0.030)     # the first child would be done now
    assert s.in_state("a")
    pass_time(0.020)
    assert s.in_state("b")


def test_prove_child_and_parent_can_use_the_same_send_id():
    """
    Rule: W3C SCXML 6.3 (IRP test 207); fixed in 02902cd. A <cancel> MUST cancel only sends of its own
      session, even when another session uses the same send id.
    Given: state a sent mine with id x and invokes a child that sent t with id x after 50 ms;
      cancel runs <cancel sendid="x">; done.invoke.kid goes to b.
    When: cancel is sent, and 1 s passes.
    Then: the session is in b (the child's timer still fired).
    Kind: standard
    Catches: send ids shared between sessions, so the parent cancels the child's timer.
    """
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
    """
    Rule: W3C SCXML 6.3; fixed in 02902cd. A child's <cancel> MUST cancel its own send with that id, and
      MUST NOT cancel the parent's.
    Given: the parent sent mine with id x after 10 ms; its child sent t1 (id x, 10 ms) and t2
      (id y, 20 ms) and then cancelled x; t2 ends the child.
    When: 1 s passes.
    Then: the session is in b, and the log is ["mine"] (no "t1").
    Kind: standard
    Catches: a cancel that reaches the parent's queue, or misses the child's own send.
    """
    log = []
    child = statechart({}, state({"id": "c"}, on_entry(Send("t1", delay=10, id="x"), Send("t2", delay=20, id="y"), Cancel("x")),
                                 handle("t1", lambda env, data: log.append("t1")), on("t2", "d")), final({"id": "d"}))
    s, pass_time = session(state({"id": "a"}, on_entry(Send("mine", delay=10, id="x")), invoke({"id": "kid", "content": child}),
                                 handle("mine", lambda env, data: log.append("mine")), on("done.invoke.kid", "b")), state({"id": "b"}))
    pass_time(1)
    assert s.in_state("b") and log == ["mine"]


def test_prove_random_timers_in_nested_children_fire_in_order_of_time():
    """
    Rule: W3C SCXML 6.2, 6.4; fixed in 02902cd. Timers of all sessions in a tree MUST fire in order of their
      due times.
    Given: 300 random trees (seed 1216) of up to 4 levels, each chart sending t to itself 1 to
      3 times with random delays under 400 ms; each t is recorded with its delay and chart.
    When: the clock advances by random steps of 1, 10 or 50 ms up to 400 ms.
    Then: the recorded delays are in ascending order, and every timer fired exactly once.
    Kind: standard
    Catches: timers of children fired out of order or lost, at any depth.
    """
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
    """
    Rule: W3C SCXML 6.4, 3.9. A child that ends by itself MUST run its exit actions once.
    Given: a invokes kid with autoforward; kid's state c logs "c" on exit and ends on end.
    When: end is sent (forwarded to kid).
    Then: the log is ["c"], and the parent is in b.
    Kind: standard
    Catches: a fix for cancelled children that breaks children ending by themselves (control
      arm).
    """
    log = []
    s, _ = session(state({"id": "a"}, invoke({"id": "kid", "content": exiting_child(log), "autoforward": True}),
                         on("done.invoke.kid", "b")), state({"id": "b"}))
    s.send("end")
    assert log == ["c"] and s.in_state("b")


def test_prove_child_runs_exit_actions_when_its_state_is_left():
    """
    Rule: W3C SCXML 6.4.2, Appendix D exitStates; fixed in 02902cd. When the invoking state is left, its
      onexit MUST run, then the child MUST be cancelled and run its exit actions, before the
      target is entered; events from the cancelled child MUST be ignored.
    Given: a logs "a" on exit and invokes a child that logs "c" on exit and sends bye to
      #_parent; b logs "b" on entry and records bye.
    When: go moves a to b.
    Then: the log is ["a", "c", "b"], with no bye.
    Kind: standard
    Catches: a cancelled child that skips its exit actions, or whose events still arrive.
    """
    log = []
    s, _ = session(state({"id": "a"}, on_exit(note(log, "a")), invoke({"content": exiting_child(log)}), on("go", "b")),
                   state({"id": "b"}, on_entry(note(log, "b")), note_data(log, "bye")))
    s.send("go")
    assert log == ["a", "c", "b"]   # and no "bye": W3C 6.4.3 ignores what a cancelled child sends


def test_prove_child_runs_exit_actions_when_the_parent_ends():
    """
    Rule: W3C SCXML Appendix D exitInterpreter; fixed in 02902cd. When the session ends, its children MUST
      be cancelled and run their exit actions.
    Given: parallel p: region x invokes a child that logs "c" on exit; region y goes to the
      top-level final f on go.
    When: go is sent.
    Then: the log is ["c"], and the session is not running.
    Kind: standard
    Catches: children dropped without exit actions when the parent ends.
    """
    log = []
    s, _ = session(parallel({"id": "p"}, state({"id": "x"}, invoke({"content": exiting_child(log)})), state({"id": "y"}, on("go", "f"))),
                   final({"id": "f"}))
    s.send("go")
    assert log == ["c"] and not s.running


def test_prove_parent_ends_while_the_invoking_state_is_active():
    """
    Rule: W3C SCXML 6.4.2; fixed in 02902cd. Cancelling a child MUST cancel its own children too, which run
      their exit actions.
    Given: g invokes a middle chart, which invokes the child that logs "c" on exit.
    When: go moves g to h.
    Then: the log is ["c"].
    Kind: standard
    Catches: cancellation that stops at the first level of children.
    """
    log = []
    child = exiting_child(log)
    grandparent, _ = session(state({"id": "g"}, invoke({"content": statechart({}, state({"id": "m"}, invoke({"content": child})))}),
                                   on("go", "h")), state({"id": "h"}))
    grandparent.send("go")
    assert log == ["c"]


def test_prove_a_child_exits_before_its_own_child_is_cancelled():
    """
    Rule: W3C SCXML Appendix D exitStates; fixed in 02902cd. When a child is cancelled, its states MUST run
      their onexit first, and then cancel their own invocations.
    Given: a invokes child, which logs "child" on exit and invokes grandchild, which logs
      "grandchild" on exit.
    When: go moves a to b.
    Then: the log is ["child", "grandchild"].
    Kind: standard
    Catches: invocations cancelled before the onexit of their state.
    """
    log = []
    s, _ = session(state({"id": "a"}, invoke({"content": exiting_child(log, "child", exiting_child(log, "grandchild"))}), on("go", "b")),
                   state({"id": "b"}))
    s.send("go")
    assert log == ["child", "grandchild"]  # SCXML: exit actions of a state, then its invocations


def test_control_a_finished_child_does_not_exit_twice():
    """
    Rule: W3C SCXML 6.4. A child that has ended MUST NOT run its exit actions again when its
      invoking state is left.
    Given: a invokes kid with autoforward; kid has already ended on end, logging "c".
    When: go moves a to b.
    Then: the log is ["c"].
    Kind: standard
    Catches: a fix that cancels finished children again (control arm).
    """
    log = []
    s, _ = session(state({"id": "a"}, invoke({"id": "kid", "content": exiting_child(log), "autoforward": True}), on("go", "b")),
                   state({"id": "b"}))
    s.send("end")
    s.send("go")
    assert log == ["c"]


def test_prove_a_child_session_in_old_memory_is_left_alone():
    """
    Rule: #45; fixed in 02902cd: process_event MUST NOT change the child sessions in the working memory it
      was given.
    Given: a invokes kid with autoforward; kid is in c1 and goes to c2 on e.
    When: process_event processes e.
    Then: the new memory's kid is in c2; the old memory's kid is still in c1.
    Kind: regression
    Catches: child working memory changed in place.
    """
    ch = make_chart(statechart({}, state({"id": "a"}, invoke({"id": "kid", "autoforward": True, "content":
        statechart({}, state({"id": "c1"}, on("e", "c2")), state({"id": "c2"}))}))))
    env = make_env(ch)
    old = initialize(env)
    new = process_event(env, old, "e")
    assert new.invocations["kid"].wm.configuration == {"c2"}
    assert old.invocations["kid"].wm.configuration == {"c1"}
