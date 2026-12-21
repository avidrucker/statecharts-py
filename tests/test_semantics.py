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
    """
    Rule: W3C SCXML 3.10, 3.4. A transition to the deep history of one region MUST restore that
      region's atomic states and enter the parallel's other regions by their defaults.
    Given: parallel p with region a (deep history ha; a1 > a1x, a1y; a2) and region b (b1, b2);
      deep has moved a1x to a1y, b-go has moved b1 to b2, and leave has exited p for paused.
    When: resume targets ha.
    Then: the configuration is {p, a, a1, a1y, b, b1}.
    Kind: standard
    Catches: region b restored too, region a reset to a1x, or states left over from before.
    """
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
    """
    Rule: W3C SCXML Appendix D microstep. Transition content runs before the target is entered,
      so its error.execution MUST be queued before the done.state event that entering a
      <final> raises.
    Given: outer > work, final fin; complete goes from work to fin, and its content raises;
      error.execution and done.state.outer are recorded.
    When: complete is sent.
    Then: the session is in fin, both events are recorded, and error.execution comes first.
    Kind: standard
    Catches: done.state queued before the error of the transition content.
    """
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
    """
    Rule: W3C SCXML 5.10, 4.9; docs/reference/behavior-register.md rows 1 and 2. An <assign> to
      a system variable MUST raise error.execution, and the rest of its block MUST NOT run.
    Given: state a, whose onentry assigns _sessionid = "hacked" and then logs
      "after-bad-assign"; error.execution is logged.
    When: the session starts.
    Then: the log has "error.execution" and not "after-bad-assign".
    Kind: standard
    Catches: writes to system variables allowed, or the block going on after the error.
    """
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
    """
    Rule: W3C SCXML 5.3; docs/reference/behavior-register.md row 5. With late binding, a
      <data> MUST exist with no value (None) until its state is entered; with early binding it
      MUST have its value from the start.
    Given: s1 (go -> s2) and s2, which declares late_var = 42; one session with late binding
      and one with the default, early.
    When: the late session is checked, then go is sent; the early session is checked.
    Then: late: late_var is present and None, then 42 after go; early: late_var is 42 at
      the start.
    Kind: standard
    Catches: late binding that sets values at the start, or leaves the name undeclared.
    """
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
    """
    Rule: W3C SCXML 6.2.4; docs/reference/behavior-register.md row 3. A <send> to an unknown
      session MUST raise error.communication, after the block has run; it MUST NOT stop the
      rest of the block.
    Given: state a, whose onentry sends hello to #_scxml_nonexistent and then logs
      "sibling-ran"; error.communication is logged.
    When: the session starts.
    Then: the configuration is {a}; the log has "sibling-ran" and then "error.communication".
    Kind: standard
    Catches: the send aborting the block, or the error not raised.
    """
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
    """
    Rule: W3C SCXML 5.10, Appendix C.1; docs/reference/behavior-register.md row 4. _ioprocessors
      MUST hold an entry for the SCXML event processor, whose location is the session's id.
    Given: state a, whose onentry records _ioprocessors; the session id is the default "".
    When: the session starts.
    Then: _ioprocessors is a dict whose
      "http://www.w3.org/TR/scxml/#SCXMLEventProcessor" entry has location "".
    Kind: standard
    Catches: _ioprocessors missing from the data, or without the SCXML processor's entry.
    """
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
    """
    Rule: W3C SCXML 3.13, Appendix D. The content of transitions taken together MUST run in
      document order, not in the order they were selected.
    Given: parallel p with its own targetless transition on e written first, then region r1
      (its own transition on e) and region r2 (none, so it selects p's).
    When: e is sent.
    Then: the content ran as ["ancestor", "r1"].
    Kind: standard
    Catches: content run in selection order, where r1 comes first.
    """
    assert _content_order(_ancestor, _leaf("r1", "r1"), _leaf("r2")) == ["ancestor", "r1"]


def test_document_order_counts_a_transition_where_it_is_written():
    """
    Rule: W3C SCXML 3.13. A transition MUST take its place in document order where it is
      written, even after a child state of its own state.
    Given: parallel p with regions r1 and r2 and its own transition on e, written in three
      places: after r1, between r1 and r2 (with r2 acting), and last (with r2 acting).
    When: e is sent in each.
    Then: the orders are ["r1", "ancestor"], ["ancestor", "r2"] and ["r2", "ancestor"].
    Kind: standard
    Catches: a state's transitions all ordered before (or after) its children.
    """
    assert _content_order(_leaf("r1", "r1"), _ancestor, _leaf("r2")) == ["r1", "ancestor"]
    assert _content_order(_leaf("r1"), _ancestor, _leaf("r2", "r2")) == ["ancestor", "r2"]
    assert _content_order(_leaf("r1"), _leaf("r2", "r2"), _ancestor) == ["r2", "ancestor"]


def test_document_order_is_kept_by_the_scxml_loader():
    """
    Rule: W3C SCXML 3.13. The SCXML loader MUST keep the document order of transitions written
      after child states.
    Given: SCXML: parallel p with r1, then r2 (with a transition on e appending "r2 "), then
      p's own transition on e appending "p "; ECMAScript data model.
    When: e is sent.
    Then: T is "r2 p ".
    Kind: standard
    Catches: a loader that moves a state's transitions before its children.
    """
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
    """
    Rule: W3C SCXML 5.9.1, 4.3. A condition that raises MUST count as false and MUST raise
      error.execution; the <if> MUST go on to the next branch, and the block MUST go on.
    Given: an <if> whose first condition raises, with an <else>; with an <elseif> (true) and
      an <else>; and with no other branch; then a note "after"; error.execution is logged.
    When: the session starts with each.
    Then: the logs are ["else", "after", "error"], ["elseif", "after", "error"] and
      ["after", "error"].
    Kind: standard
    Catches: a failing condition that aborts the block, or counts as true.
    """
    yes = lambda env, data: True  # noqa: E731
    assert _run_if((_boom, "then"), (None, "else")) == ["else", "after", "error"]
    assert _run_if((_boom, "then"), (yes, "elseif"), (None, "else")) == ["elseif", "after", "error"]
    assert _run_if((_boom, "then")) == ["after", "error"]


def test_error_inside_an_if_branch_still_aborts_the_block():
    """
    Rule: W3C SCXML 4.9. An error in the content of an <if> branch MUST stop the rest of the
      branch and of the enclosing block.
    Given: an <if> whose one branch runs content that raises, then notes "rest of branch";
      after the <if>, a note "after"; error.execution is logged.
    When: the session starts.
    Then: the log is ["error"].
    Kind: standard
    Catches: an error inside a branch that stops only the branch.
    """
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
    """
    Rule: W3C SCXML 3.13, Appendix D: transition content MUST run in document order; this test
      shows that the order is observable, through raised events and through data.
    Given: parallel p where p's own transition and region r1's both act on e, with p's written
      first or last; in one chart they raise from-ancestor and from-region (the first raised
      decides A or B); in the other they set x = x * 2 and x = x + 1 from 3, and x == 7 leads
      to A, x == 8 to B.
    When: e is sent in each.
    Then: with p's first the session is in A, with p's last in B, in both charts.
    Kind: standard
    Catches: content run in any order other than document order.
    """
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
    """
    Rule: W3C SCXML Appendix D microstep: the order of transition content MUST NOT change the
      states that the step itself enters; only later steps can differ.
    Given: parallel root with regions a, b, c (each with a transition on e from {name}1 to
      {name}2 that writes x) and root's own transition on e, which writes x; all 24 orders.
    When: e is sent in each.
    Then: every run ends in {root, idle, a, a2, b, b2, c, c2}, and x differs between runs.
    Kind: standard
    Catches: content that affects the exit or entry sets of its own step.
    """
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
    """
    Rule: W3C SCXML 3.6. The content of the chart's own <initial> transition MUST run once,
      before its target is entered, and MUST NOT run when the target is entered again later.
    Given: a chart with <initial> targeting b and noting "initial"; b notes "enter b" and has
      again -> b.
    When: the session starts, and again is sent.
    Then: after start the session is in b and the log is ["initial", "enter b"]; after again
      it is ["initial", "enter b", "enter b"].
    Kind: standard
    Catches: the top-level <initial> content skipped, run after entry, or run on re-entry.
    """
    log = []
    s = Session(statechart({},
        initial("b", _note(log, "initial")),
        state({"id": "a"}),
        state({"id": "b"}, on_entry(_note(log, "enter b")), on("again", "b"))))
    assert s.in_state("b")
    assert log == ["initial", "enter b"]
    s.send("again")
    assert log == ["initial", "enter b", "enter b"]
