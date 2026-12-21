from statecharts import Session, statechart, state, on_entry, transition, on, handle, Script
from statecharts import ops


def test_initial_configuration():
    """
    Rule: W3C SCXML 3.2. A session MUST start in the state named by the chart's initial
      attribute, and be running.
    Given: a chart with initial idle and states idle and working.
    When: the session starts.
    Then: the session is in idle, not in working, and running is True.
    Kind: standard
    Catches: the initial attribute ignored, or a session that does not start running.
    """
    chart = statechart({"initial": "idle"},
        state({"id": "idle"}, on("start", "working")),
        state({"id": "working"}, on("done", "idle")),
    )
    s = Session(chart)
    assert s.in_state("idle")
    assert not s.in_state("working")
    assert s.running


def test_default_initial_is_first_child():
    """
    Rule: W3C SCXML 3.2. Without an initial attribute, a session MUST start in the first child
      state in document order.
    Given: a chart with no initial and states a, then b.
    When: the session starts.
    Then: the session is in a.
    Kind: standard
    Catches: a default initial state other than the first child.
    """
    chart = statechart({},
        state({"id": "a"}, on("go", "b")),
        state({"id": "b"}),
    )
    s = Session(chart)
    assert s.in_state("a")


def test_simple_transition():
    """
    Rule: W3C SCXML 3.5, 3.13. An event MUST take the transition of the active state that
      matches it, to its target.
    Given: idle (start -> working) and working (done -> idle); the session is in idle.
    When: start is sent, and then done.
    Then: the session is in working after start, and in idle after done.
    Kind: standard
    Catches: a transition not taken, or taken to the wrong target.
    """
    chart = statechart({"initial": "idle"},
        state({"id": "idle"}, on("start", "working")),
        state({"id": "working"}, on("done", "idle")),
    )
    s = Session(chart)
    s.send("start")
    assert s.in_state("working")
    s.send("done")
    assert s.in_state("idle")


def test_unmatched_event_is_noop():
    """
    Rule: W3C SCXML 3.13. An event that no transition matches MUST leave the configuration
      as it is.
    Given: a session in idle, which has a transition on start only.
    When: nope is sent.
    Then: the session is still in idle.
    Kind: standard
    Catches: an unmatched event that takes some transition anyway.
    """
    chart = statechart({"initial": "idle"}, state({"id": "idle"}, on("start", "go")), state({"id": "go"}))
    s = Session(chart)
    s.send("nope")
    assert s.in_state("idle")


def test_compound_entry_enters_child():
    """
    Rule: W3C SCXML 3.3. Entering a compound state MUST enter the child named by its initial
      attribute, and no other child.
    Given: outer with initial inner2 and children inner1, inner2.
    When: the session starts.
    Then: the session is in outer and inner2, and not in inner1.
    Kind: standard
    Catches: a compound state entered by its first child despite its initial attribute.
    """
    chart = statechart({"initial": "outer"},
        state({"id": "outer", "initial": "inner2"},
            state({"id": "inner1"}),
            state({"id": "inner2"}),
        ),
    )
    s = Session(chart)
    assert s.in_state("outer")
    assert s.in_state("inner2")
    assert not s.in_state("inner1")


def test_parent_internal_transition_applies_to_children():
    """
    Rule: W3C SCXML 3.5, 3.13. A targetless transition of a compound state MUST be taken from
      whichever child is active, and MUST NOT exit any state.
    Given: editing (initial form) with a targetless toggle that flips help; children form
      (validate -> validating) and validating.
    When: toggle is sent, then validate, then toggle again.
    Then: after the first toggle help is True and the session is in editing and form; after
      validate it is in validating; after the second toggle help is False and the session is
      still in validating.
    Kind: standard
    Catches: a targetless transition that exits and re-enters, or that is only found from
      the first child.
    """
    def flip(env, data):
        return [ops.assign("help", not data.get("help", False))]

    chart = statechart({"initial": "editing"},
        state({"id": "editing", "initial": "form"},
            transition({"event": "toggle", "type": "internal"}, Script(flip)),
            state({"id": "form"}, on("validate", "validating")),
            state({"id": "validating"}, on("ok", "form")),
        ),
    )
    s = Session(chart)
    assert s.in_state("form")
    s.send("toggle")
    assert s.data["help"] is True
    # internal transition did not exit the child
    assert s.in_state("form") and s.in_state("editing")
    s.send("validate")
    assert s.in_state("validating")
    s.send("toggle")  # still works from a different child
    assert s.data["help"] is False
    assert s.in_state("validating")


def test_assign_and_handle_mutate_data():
    """
    Rule: src/statecharts/convenience.py, handle: a handle transition MUST run its expression
      and MUST NOT leave its state; ops.assign MUST set the data.
    Given: state c with handle inc, which assigns n = n + 1 (n absent counts as 0).
    When: inc is sent 3 times.
    Then: n is 3 and the session is still in c.
    Kind: project
    Catches: assignments that are lost between events, or handle exiting its state.
    """
    chart = statechart({"initial": "c"},
        state({"id": "c"},
            handle("inc", lambda env, data: [ops.assign("n", data.get("n", 0) + 1)]),
        ),
    )
    s = Session(chart)
    s.send("inc").send("inc").send("inc")
    assert s.data["n"] == 3
    assert s.in_state("c")  # targetless: never left


def test_top_level_data_is_set_when_the_session_starts():
    """
    Rule: W3C SCXML 5.2, 5.3. With early binding, top-level <data> MUST have its initial value
      when the session starts.
    Given: a chart with top-level data count = 0 and states a, b.
    When: the session starts.
    Then: count is 0.
    Kind: standard
    Catches: top-level data not initialized until some state is entered.
    """
    from statecharts import data_model
    chart = statechart({"initial": "a"},
        data_model({"count": 0}),
        state({"id": "a"}, on("go", "b")),
        state({"id": "b"}),
    )
    s = Session(chart)
    assert s.data["count"] == 0
