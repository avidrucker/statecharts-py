"""Event data that is falsy, and generated send ids.

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
from statecharts import (
    Cancel, ManualClock, MemoryEventQueue, Raise, Script, Send, Session, data_model, final, handle, invoke, on,
    on_entry, parallel, state, statechart,
)
from statecharts.elements import Foreach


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


def two_sends(which, **first):
    """Sends twice from one element, in a loop, then cancels one of the two by the id it was given."""
    log, ids = [], []
    s, pass_time = session(data_model({"i": None}), state({"id": "a"},
        on_entry(Foreach(array=lambda env, data: [1, 2], item="n", content=(
            Send("x", delay=100, data=lambda env, data: {"n": data["n"]}, id_location=None if first else "i", **first),
            Script(lambda env, data: ids.append(data["i"])))),
            Cancel(sendid_expr=lambda env, data: which(ids))),
        handle("x", lambda env, data: log.append(data["_event"]["data"]["n"]))))
    pass_time(1)
    return log, ids


def test_control_cancelling_an_unknown_id_changes_nothing():
    """
    Rule: W3C SCXML 6.3. A <cancel> with a sendid that matches no pending send MUST NOT cancel
      any send.
    Given: a <foreach> of 2 that sends x after 100 ms with data n = 1 and n = 2.
    When: <cancel> runs with sendid "other", and the clock passes 1 s.
    Then: x arrives twice, with n = 1 and n = 2.
    Kind: standard
    Catches: a fix for 853f282 that cancels sends it was not asked to (control arm).
    """
    assert two_sends(lambda ids: "other")[0] == [1, 2]


def test_control_an_explicit_id_is_shared_by_both_sends():
    """
    Rule: src/statecharts/event_queue.py, MemoryEventQueue.cancel: a <cancel> MUST cancel every
      pending send with its sendid, so two sends with the explicit id "same" are both cancelled.
    Given: the same <foreach>, where each send has id "same".
    When: <cancel> runs with sendid "same", and the clock passes 1 s.
    Then: x never arrives.
    Kind: project
    Catches: cancel that removes only the first pending send with an id (control arm).
    """
    assert two_sends(lambda ids: "same", id="same")[0] == []


@each("k,left", [(0, [2]), (1, [1])])
def test_prove_cancelling_one_send_keeps_the_other(k, left):
    """
    Rule: W3C SCXML 6.2; fixed in 853f282. For a <send> with idlocation, the processor MUST
      generate a new id each time the send runs, and cancelling one id MUST leave the others.
    Given: the same <foreach>, where each send stores a generated id in i.
    When: <cancel> runs with the first id (case 0), or the second (case 1), and 1 s passes.
    Then: the two ids differ; only n = 2 arrives in case 0, only n = 1 in case 1.
    Kind: standard
    Catches: one id generated per <send> element instead of per run, so cancel removes both.
    """
    log, ids = two_sends(lambda ids: ids[k])
    assert log == left and len(set(ids)) == 2


def test_prove_ids_stay_unique_over_many_entries_and_sessions():
    """
    Rule: W3C SCXML 6.2; fixed in 853f282. Generated send ids MUST be unique across entries
      of a state and across sessions.
    Given: 20 sessions, each entering state a 21 times, and each entry sending x with idlocation.
    When: the ids are collected.
    Then: there are 420 ids, all different.
    Kind: standard
    Catches: ids built from a per-session counter or the state id alone, which repeat.
    """
    ids = []
    for _ in range(20):
        s, _ = session(data_model({"i": None}), state({"id": "a"}, on("again", "a"),
            on_entry(Send("x", delay=1000, id_location="i"), Script(lambda env, data: ids.append(data["i"])))))
        for _ in range(20):
            s.send("again")
    assert len(ids) == 420 and len(set(ids)) == 420


def delivered(value):
    """`value` through raise, send (data and content), donedata of a state, and done.invoke."""
    log = []
    f = lambda env, data: value  # noqa: E731
    events = ("raised", "sent", "content", "done.state.x", "done.invoke.kid")
    session(parallel({"id": "p"},
        state({"id": "w"}, *[note_data(log, e) for e in events],
              on_entry(Raise("raised", data=f), Send("sent", data=f), Send("content", content=f)),
              invoke({"id": "kid", "content": statechart({}, final({"id": "kf", "donedata": f}))})),
        state({"id": "x"}, final({"id": "xf", "donedata": f}))))
    return log


@each("value", [1, True, "a", [0], {"k": 0}, None])
def test_control_other_values_arrive(value):
    """
    Rule: W3C SCXML 5.10.1: _event.data MUST hold the data that the event was sent with. With
      None as the data, _event.data is {} (src/statecharts/algorithm.py, _resolve).
    Given: the values 1, True, "a", [0], {"k": 0} and None (one run each).
    When: the value travels by <raise>, <send> data, <send> content, <donedata> of a final in a
      compound state, and <donedata> of an invoked child's final.
    Then: each of the 5 events carries the value, or {} for None.
    Kind: standard
    Catches: a fix for 853f282 that changes non-falsy data (control arm).
    """
    got = delivered(value)
    assert len(got) == 5 and all(g == value or (value is None and g == {}) for g in got)


@each("value", [False, 0, "", [], 0.0])
def test_prove_falsy_values_arrive_unchanged(value):
    """
    Rule: W3C SCXML 5.10.1; fixed in 853f282. _event.data MUST hold falsy data as it was sent,
      with the same type: False, 0, "", [], 0.0.
    Given: each of those values (one run each).
    When: it travels by the same 5 routes.
    Then: each of the 5 events carries the value, with its type.
    Kind: standard
    Catches: `data or {}`, which turns falsy data into {}.
    """
    got = delivered(value)
    assert got == [value] * 5 and {type(g) for g in got} == {type(value)}
