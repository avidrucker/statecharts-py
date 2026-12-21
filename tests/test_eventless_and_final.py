from statecharts import (
    Session,
    statechart,
    state,
    final,
    transition,
    on,
    on_entry,
    handle,
    choice,
    Script,
)
from statecharts import ops


def test_eventless_transition_settles_in_macrostep():
    """
    Rule: W3C SCXML 3.13. After a transition, the processor MUST take enabled eventless
      transitions, in the same macrostep, before it processes the next event.
    Given: a in which go targets b; b assigns via = "b" on entry and has an eventless
      transition to c.
    When: go is sent.
    Then: the session is in c, and via is "b".
    Kind: standard
    Catches: eventless transitions that wait for the next event, or entry content of b skipped.
    """
    chart = statechart({"initial": "a"},
        state({"id": "a"}, on("go", "b")),
        state({"id": "b"},
            on_entry(Script(lambda env, data: [ops.assign("via", "b")])),
            transition({"target": "c"}),  # eventless: immediately move on
        ),
        state({"id": "c"}),
    )
    s = Session(chart)
    s.send("go")
    assert s.in_state("c")
    assert s.data["via"] == "b"


def test_choice_decision_state():
    """
    Rule: src/statecharts/convenience.py, choice: a choice state MUST take the first clause whose
      condition holds, in the order given, and its last target when none holds.
    Given: choice check with score >= 50 -> approved, score > 0 -> review, else rejected; one
      session with score 0, one with score 75.
    When: submit is sent to each.
    Then: the first session is in rejected; the second is in approved.
    Kind: project
    Catches: clauses tried in another order, or the fallback taken when a condition holds.
    """
    chart = statechart({"initial": "start"},
        state({"id": "start"},
            on_entry(Script(lambda env, data: [ops.assign("score", data.get("score", 0))])),
            on("submit", "check"),
        ),
        choice({"id": "check"},
            lambda env, data: data.get("score", 0) >= 50, "approved",
            lambda env, data: data.get("score", 0) > 0, "review",
            "rejected",
        ),
        state({"id": "approved"}),
        state({"id": "review"}),
        state({"id": "rejected"}),
    )
    s = Session(chart)
    s.send("submit")
    assert s.in_state("rejected")  # score 0 -> else

    s3 = Session(chart)
    s3.wm = s3.wm.replace(datamodel={"score": 75})
    s3.send("submit")
    assert s3.in_state("approved")


def test_top_level_final_stops_machine():
    """
    Rule: W3C SCXML 3.7, Appendix D. Entering a top-level <final> MUST end the session; after
      that the processor MUST NOT process events.
    Given: a session in run, where finish targets the top-level final done.
    When: finish is sent, and then anything.
    Then: running is False and final_state is "done" after finish; after anything,
      final_state is still "done" and the configuration is empty.
    Kind: standard
    Catches: a session that keeps running after its final state, or acts on later events.
    """
    chart = statechart({"initial": "run"},
        state({"id": "run"}, on("finish", "done")),
        final({"id": "done"}),
    )
    s = Session(chart)
    assert s.running
    s.send("finish")
    assert s.wm.final_state == "done"
    assert not s.running
    # further events are ignored
    s.send("anything")
    assert s.wm.final_state == "done" and not s.configuration


def test_done_state_event_for_compound():
    """
    Rule: W3C SCXML 3.7. Entering a <final> child of a compound state MUST raise
      done.state.<that state>.
    Given: outer with children work and final fin, and a transition on done.state.outer to
      after; the session is in work.
    When: complete moves work to fin.
    Then: the session is in after.
    Kind: standard
    Catches: done.state not raised, or raised with another state's id.
    """
    chart = statechart({"initial": "outer"},
        state({"id": "outer", "initial": "work"},
            state({"id": "work"}, on("complete", "fin")),
            final({"id": "fin"}),
            transition({"event": "done.state.outer", "target": "after"}),
        ),
        state({"id": "after"}),
    )
    s = Session(chart)
    s.send("complete")
    assert s.in_state("after")
