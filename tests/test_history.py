from statecharts import Session, statechart, state, history, transition, on


def test_shallow_history_restores_last_child():
    """
    Rule: W3C SCXML 3.10. A transition to a shallow history state MUST enter the child of its
      parent that was active when the parent was last left.
    Given: main with children one, two, three and shallow history h (default one); next has
      moved the session from one to two, and pause has left main for paused.
    When: resume targets h.
    Then: the session is in two.
    Kind: standard
    Catches: history that is not recorded on exit, or that always takes its default.
    """
    chart = statechart({"initial": "main"},
        state({"id": "main", "initial": "one"},
            history({"id": "h", "type": "shallow"}, transition({"target": "one"})),
            state({"id": "one"}, on("next", "two"), on("pause", "paused")),
            state({"id": "two"}, on("next", "three"), on("pause", "paused")),
            state({"id": "three"}, on("pause", "paused")),
        ),
        state({"id": "paused"}, on("resume", "h")),
    )
    s = Session(chart)
    s.send("next")  # one -> two
    assert s.in_state("two")
    s.send("pause")
    assert s.in_state("paused")
    s.send("resume")  # history -> two
    assert s.in_state("two")


def test_history_default_when_never_visited():
    """
    Rule: W3C SCXML 3.10. When its parent has never been active, a transition to a history state
      MUST take the history's own default transition.
    Given: the session starts in paused; main has children one and two and shallow history h,
      whose default transition targets two (main's initial is one).
    When: resume targets h.
    Then: the session is in two.
    Kind: standard
    Catches: an unvisited history that enters its parent's initial child instead of its default.
    """
    chart = statechart({"initial": "paused"},
        state({"id": "main", "initial": "one"},
            history({"id": "h", "type": "shallow"}, transition({"target": "two"})),
            state({"id": "one"}),
            state({"id": "two"}),
        ),
        state({"id": "paused"}, on("resume", "h")),
    )
    s = Session(chart)
    assert s.in_state("paused")
    s.send("resume")  # never visited main -> use history default target "two"
    assert s.in_state("two")


def test_deep_history_restores_nested_atomic():
    """
    Rule: W3C SCXML 3.10. A transition to a deep history state MUST enter the atomic descendants
      that were active when its parent was last left, with the states around them.
    Given: main > outer > {x, y}, deep history dh (default outer); go has moved x to y, and
      pause has left main for paused.
    When: resume targets dh.
    Then: the session is in y and in outer.
    Kind: standard
    Catches: deep history that restores only the direct child (entering outer's initial x).
    """
    chart = statechart({"initial": "main"},
        state({"id": "main", "initial": "outer"},
            history({"id": "dh", "type": "deep"}, transition({"target": "outer"})),
            state({"id": "outer", "initial": "x"},
                state({"id": "x"}, on("go", "y")),
                state({"id": "y"}, on("pause", "paused")),
            ),
        ),
        state({"id": "paused"}, on("resume", "dh")),
    )
    s = Session(chart)
    s.send("go")  # x -> y
    assert s.in_state("y")
    s.send("pause")
    assert s.in_state("paused")
    s.send("resume")  # deep history restores y, not the default x
    assert s.in_state("y")
    assert s.in_state("outer")
