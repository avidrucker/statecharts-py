"""Edge-case semantics the W3C IRP suite leaves *implicit* (issue #3).

Each test pins a behavior that is intended and defensible but not obviously covered
elsewhere — including two features this port supports that upstream
``fulcrologic/statecharts`` deliberately does not (system-variable enforcement, late
binding). See docs/research/improvement-areas.md (RQ2/RQ3).

Observation trick: a ``Script`` whose lambda appends to a closure list and returns no
ops lets us record *which* executable-content items ran, and in what order, without
touching the data model (the ``Assign`` element requires declared locations; the
``ops``/``Script`` path does not).
"""
from statecharts import (
    Session,
    statechart,
    state,
    parallel,
    history,
    final,
    transition,
    on,
    on_entry,
    handle,
    Script,
    Assign,
    Send,
    data_model,
    initial,
)
from statecharts import ops
from statecharts.elements import If, Raise


def _boom(env, data):
    raise RuntimeError("boom")


def _note(log, tag):
    """A Script that records `tag` into closure list `log` and emits no ops."""
    return Script(lambda env, data, _l=log, _t=tag: (_l.append(_t), [])[1])


def _recorder(log, tag):
    """A targetless `handle` fn that records `tag` when its event is processed."""
    return lambda env, data, _l=log, _t=tag: (_l.append(_t), [])[1]


# ---------------------------------------------------------------------------
# Gap 1 — deep history INSIDE a parallel region, crossed by a full exit/re-entry
# ---------------------------------------------------------------------------


def test_deep_history_inside_parallel_region_crossing():
    """Exiting a whole parallel then re-entering via one region's deep history
    restores that region's nested atomic, leaves the *other* region at its default,
    and re-activates both regions."""
    chart = statechart({"initial": "p"},
        parallel({"id": "p"},
            state({"id": "a", "initial": "a1"},
                history({"id": "ha", "type": "deep"}, transition({"target": "a1"})),
                state({"id": "a1", "initial": "a1x"},
                    state({"id": "a1x"}, on("deep", "a1y")),
                    state({"id": "a1y"}),
                ),
                state({"id": "a2"}),
            ),
            state({"id": "b", "initial": "b1"},
                state({"id": "b1"}, on("b-go", "b2")),
                state({"id": "b2"}),
            ),
        ),
        transition({"event": "leave", "target": "paused"}),  # exits the whole parallel
        state({"id": "paused"}, on("resume", "ha")),          # re-enter via region a history
    )
    s = Session(chart)
    s.send("deep")    # region a: a1x -> a1y (deep)
    s.send("b-go")    # region b: b1 -> b2
    assert s.in_state("a1y") and s.in_state("b2")

    s.send("leave")
    assert s.configuration == frozenset({"paused"})

    s.send("resume")  # re-enter targeting region a's deep history
    # Pin the FULL configuration: region a restored to its historical deep atomic
    # (a1y, not a1x), region b back to its default (b1, not b2, since history covered
    # only region a), both regions + the parallel active, and no stale states.
    assert s.configuration == frozenset({"p", "a", "a1", "a1y", "b", "b1"})


# ---------------------------------------------------------------------------
# Gap 2 — error.execution is delivered BEFORE done.state.* (W3C §3.13 order)
# ---------------------------------------------------------------------------


def test_error_execution_precedes_done_state_event():
    """When executable content on the transition into a compound state's final child
    raises, the resulting error.execution must be queued *before* the done.state.*
    event that the final entry generates."""
    order = []
    chart = statechart({"initial": "outer"},
        state({"id": "outer", "initial": "work"},
            state({"id": "work"},
                transition({"event": "complete", "target": "fin"}, Script(_boom)),
            ),
            final({"id": "fin"}),
        ),
        handle("error.execution", _recorder(order, "error.execution")),
        handle("done.state.outer", _recorder(order, "done.state.outer")),
    )
    s = Session(chart)
    s.send("complete")
    assert s.in_state("fin")  # the completion actually happened
    assert "error.execution" in order and "done.state.outer" in order
    assert order.index("error.execution") < order.index("done.state.outer"), order


# ---------------------------------------------------------------------------
# Gap 3 — assigning to a system variable raises error.execution and aborts the block
# ---------------------------------------------------------------------------


def test_system_variable_write_raises_and_aborts_block():
    """A `<assign>` to a system variable (`_sessionid`) raises error.execution
    (upstream does NOT enforce this) and, under the strict-by-default block
    semantics, the sibling content after it does not run."""
    log = []
    chart = statechart({"initial": "a"},
        state({"id": "a"},
            on_entry(
                Assign("_sessionid", "hacked"),  # illegal write -> error.execution
                _note(log, "after-bad-assign"),  # must be skipped (block aborts)
            ),
        ),
        handle("error.execution", _recorder(log, "error.execution")),
    )
    s = Session(chart)
    # The observable contract: the illegal write raises error.execution and, under
    # strict-by-default block semantics, aborts the rest of the block. (We do NOT
    # assert `_sessionid` "stays uncorrupted": it lives in env.extra and the read
    # view hard-overrides it from there — a datamodel write could never surface, so
    # such an assertion could never fail. Both assertions below CAN fail: swap the
    # bad assign for a legal declared one and error.execution vanishes / the sibling
    # runs.)
    assert "error.execution" in log
    assert "after-bad-assign" not in log, log


# ---------------------------------------------------------------------------
# Gap 4 — late binding: a <data> is undefined until its owning state is entered
# ---------------------------------------------------------------------------


def test_late_binding_defers_data_until_entry():
    """With `_binding="late"`, a declared variable exists but is None until its
    owning state is entered; early binding (the default) assigns it at init."""
    chart = statechart({"initial": "s1"},
        state({"id": "s1"}, on("go", "s2")),
        state({"id": "s2"}, data_model({"late_var": 42})),
    )
    # late binding
    s = Session(chart, extra={"_binding": "late"})
    assert "late_var" in s.data and s.data["late_var"] is None
    s.send("go")
    assert s.data["late_var"] == 42

    # early binding (default) assigns immediately, before s2 is ever entered
    early = Session(chart)
    assert early.data.get("late_var") == 42


# ---------------------------------------------------------------------------
# Gap 5 — error.communication is async and does NOT abort the surrounding block
# ---------------------------------------------------------------------------


def test_error_communication_is_async_and_non_aborting():
    """A `<send>` to a well-formed but unknown session raises error.communication
    (unlike error.execution) *without* aborting the block: sibling content after the
    failing send still runs, and the error event is delivered."""
    log = []
    chart = statechart({"initial": "a"},
        state({"id": "a"},
            on_entry(
                Send(event="hello", target="#_scxml_nonexistent"),  # unknown session
                _note(log, "sibling-ran"),                          # must still run
            ),
        ),
        handle("error.communication", _recorder(log, "error.communication")),
    )
    s = Session(chart)
    assert s.configuration == frozenset({"a"})  # entry completed, machine settled in a
    assert "sibling-ran" in log, log            # block was NOT aborted
    assert "error.communication" in log, log    # error still delivered
    # ordering: the sibling runs during the block; the error is delivered afterward
    assert log.index("sibling-ran") < log.index("error.communication"), log


# ---------------------------------------------------------------------------
# Gap 6 — the _ioprocessors system variable is populated (upstream doesn't expose it)
# ---------------------------------------------------------------------------


def test_ioprocessors_system_variable_populated():
    """`_ioprocessors` is exposed in the data view with the SCXML event-processor
    entry (upstream `fulcrologic/statecharts` does not expose it at all)."""
    seen = {}
    chart = statechart({"initial": "a"},
        state({"id": "a"},
            on_entry(Script(lambda env, data: (seen.update(io=data.get("_ioprocessors")), [])[1])),
        ),
    )
    Session(chart)
    io = seen["io"]
    assert isinstance(io, dict)
    entry = io["http://www.w3.org/TR/scxml/#SCXMLEventProcessor"]
    # location tracks the session id (default session id is "")
    assert entry["location"] == ""


# ---------------------------------------------------------------------------
# Content of transitions taken together runs in document order (W3C 3.13)
# ---------------------------------------------------------------------------


def _content_order(*p_children):
    """Send `e` to a parallel `p` and return the order in which content ran."""
    log = []
    children = [c(log) if callable(c) else c for c in p_children]
    s = Session(statechart({}, parallel({"id": "p"}, *children)))
    s.send("e")
    return log


def _leaf(sid, tag=None):
    """A region; with a `tag`, it handles `e` itself."""
    return lambda log: state({"id": sid}, *([handle("e", _recorder(log, tag))] if tag else []))


def _ancestor(log):
    return handle("e", _recorder(log, "ancestor"))


def test_transition_content_runs_in_document_order_not_selection_order():
    """Region r1 selects its own transition first and r2 then selects the one on the
    ancestor, but the ancestor's comes first in the document."""
    assert _content_order(_ancestor, _leaf("r1", "r1"), _leaf("r2")) == ["ancestor", "r1"]


def test_document_order_counts_a_transition_where_it_is_written():
    """A transition written after a child state comes after that child's transitions."""
    assert _content_order(_leaf("r1", "r1"), _ancestor, _leaf("r2")) == ["r1", "ancestor"]
    assert _content_order(_leaf("r1"), _ancestor, _leaf("r2", "r2")) == ["ancestor", "r2"]
    assert _content_order(_leaf("r1"), _leaf("r2", "r2"), _ancestor) == ["r2", "ancestor"]


def test_document_order_is_kept_by_the_scxml_loader():
    from statecharts.ecma import EcmaExecutionModel
    from statecharts.scxml import load_string

    def record(tag):
        return f"""<transition event="e"><assign location="T" expr="T + '{tag} '"/></transition>"""

    root, _ = load_string(
        "<scxml><datamodel><data id='T' expr=\"''\"/></datamodel><parallel id='p'>"
        f"<state id='r1'/><state id='r2'>{record('r2')}</state>{record('p')}</parallel></scxml>")
    s = Session(root, execution_model=EcmaExecutionModel())
    s.send("e")
    assert s.data["T"] == "r2 p "


# ---------------------------------------------------------------------------
# A failing condition counts as false (W3C 5.9.1), in <if> as in a transition
# ---------------------------------------------------------------------------


def _run_if(*branches):
    log = []
    chart = statechart({},
        state({"id": "a"},
            on_entry(If(tuple((cond, (_note(log, tag),)) for cond, tag in branches)),
                     _note(log, "after")),
            handle("error.execution", _recorder(log, "error"))))
    Session(chart)
    return log


def test_failing_if_condition_counts_as_false_and_does_not_abort_the_block():
    yes = lambda env, data: True  # noqa: E731
    assert _run_if((_boom, "then"), (None, "else")) == ["else", "after", "error"]
    assert _run_if((_boom, "then"), (yes, "elseif"), (None, "else")) == ["elseif", "after", "error"]
    assert _run_if((_boom, "then")) == ["after", "error"]


def test_error_inside_an_if_branch_still_aborts_the_block():
    log = []
    Session(statechart({},
        state({"id": "a"},
            on_entry(If(((None, (Script(_boom), _note(log, "rest of branch"))),)), _note(log, "after")),
            handle("error.execution", _recorder(log, "error")))))
    assert log == ["error"]


# ---------------------------------------------------------------------------
# What the order of simultaneous transition content can and cannot change
# ---------------------------------------------------------------------------


def _reached(ancestor, region, ancestor_first, *exits):
    """The state reached when an ancestor and a region both act on `e`. The ancestor's
    transition is written first or last."""
    on_ancestor = transition({"event": "e"}, ancestor)
    r1 = state({"id": "r1"}, transition({"event": "e"}, region))
    parts = [on_ancestor, r1] if ancestor_first else [r1, on_ancestor]
    s = Session(statechart({}, data_model({"x": 3}),
        parallel({"id": "p"}, *parts, state({"id": "r2"}), *exits),
        state({"id": "A"}), state({"id": "B"})))
    s.send("e")
    return s.configuration


def _write(f):
    return Script(lambda env, data: [ops.assign("x", f(data["x"]))])


def test_order_of_content_can_decide_which_state_is_reached():
    by_event = [_reached(Raise("from-ancestor"), Raise("from-region"), first,
                         on("from-ancestor", "A"), on("from-region", "B"))
                for first in (True, False)]
    assert by_event == [{"A"}, {"B"}]
    # 3 * 2 + 1 = 7, (3 + 1) * 2 = 8
    by_data = [_reached(_write(lambda x: x * 2), _write(lambda x: x + 1), first,
                        transition({"cond": lambda env, data: data["x"] == 7, "target": "A"}),
                        transition({"cond": lambda env, data: data["x"] == 8, "target": "B"}))
               for first in (True, False)]
    assert by_data == [{"A"}, {"B"}]


def test_order_of_content_does_not_change_the_step_itself():
    """The step that runs the content lands in the same states for every order. Only
    later steps can differ, through data and events. Covers all 24 orders of 4 contents."""
    from itertools import permutations

    writes = {"p": lambda x: x * 2, "a": lambda x: x + 1, "b": lambda x: x * 3, "c": lambda x: x - 5}
    configurations, results = set(), set()
    for order in permutations(writes):
        # Nothing reacts to x, so the macrostep is this one step.
        parts = [
            transition({"event": "e"}, _write(writes["p"])) if name == "p" else
            state({"id": name},
                state({"id": f"{name}1"},
                    transition({"event": "e", "target": f"{name}2"}, _write(writes[name]))),
                state({"id": f"{name}2"}))
            for name in order]
        s = Session(statechart({}, data_model({"x": 3}),
            parallel({"id": "root"}, *parts, state({"id": "idle"}))))
        s.send("e")
        configurations.add(s.configuration)
        results.add(s.data["x"])
    assert configurations == {frozenset({"root", "idle", "a", "a2", "b", "b2", "c", "c2"})}
    assert len(results) > 1, "the contents commute, so this test would prove nothing"


def test_content_of_the_charts_own_initial_transition_runs():
    """As for a compound state: the content runs once, before the target is entered."""
    log = []
    s = Session(statechart({},
        initial("b", _note(log, "initial")),
        state({"id": "a"}),
        state({"id": "b"}, on_entry(_note(log, "enter b")), on("again", "b"))))
    assert s.in_state("b")
    assert log == ["initial", "enter b"]
    s.send("again")
    assert log == ["initial", "enter b", "enter b"]
