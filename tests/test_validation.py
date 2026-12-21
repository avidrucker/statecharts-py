"""Chart construction validates that all targets resolve (fail fast, clear message)."""
from statecharts import statechart, state, parallel, final, history, transition, on, make_chart


def _expect_value_error(build, needle):
    try:
        build()
    except ValueError as e:
        assert needle in str(e), f"message {str(e)!r} missing {needle!r}"
        return
    raise AssertionError(f"expected ValueError mentioning {needle!r}")


def test_unknown_transition_target_rejected():
    """
    Rule: src/statecharts/chart.py, Chart._validate: make_chart MUST raise ValueError naming a
      transition target that is no state of the chart.
    Given: a chart whose transition on go targets NOPE.
    When: make_chart builds it.
    Then: ValueError is raised, and its message contains "NOPE".
    Kind: project
    Catches: a dangling target accepted at build time, which then fails only when taken.
    """
    _expect_value_error(
        lambda: make_chart(statechart({"initial": "a"},
            state({"id": "a"}, on("go", "NOPE")))),
        "NOPE",
    )


def test_unknown_initial_target_rejected():
    """
    Rule: src/statecharts/chart.py, Chart._validate: make_chart MUST raise ValueError naming an
      initial target that is no state of the chart.
    Given: a chart with initial "ghost" and one state a.
    When: make_chart builds it.
    Then: ValueError is raised, and its message contains "ghost".
    Kind: project
    Catches: initial targets left unchecked.
    """
    _expect_value_error(
        lambda: make_chart(statechart({"initial": "ghost"},
            state({"id": "a"}))),
        "ghost",
    )


def test_unknown_history_default_rejected():
    """
    Rule: src/statecharts/chart.py, Chart._validate: make_chart MUST raise ValueError naming a
      history default target that is no state of the chart.
    Given: shallow history h whose default transition targets missing.
    When: make_chart builds it.
    Then: ValueError is raised, and its message contains "missing".
    Kind: project
    Catches: history defaults left unchecked.
    """
    _expect_value_error(
        lambda: make_chart(statechart({"initial": "m"},
            state({"id": "m", "initial": "one"},
                history({"id": "h", "type": "shallow"}, transition({"target": "missing"})),
                state({"id": "one"})))),
        "missing",
    )


def test_duplicate_id_still_rejected():
    """
    Rule: W3C SCXML 3.14; src/statecharts/chart.py, Chart._index: state ids MUST be unique, and
      make_chart MUST raise ValueError for a repeated one.
    Given: a chart with two states with id a.
    When: make_chart builds it.
    Then: ValueError is raised, and its message contains "Duplicate".
    Kind: project
    Catches: a second state that silently replaces the first in the index.
    """
    _expect_value_error(
        lambda: make_chart(statechart({"initial": "a"},
            state({"id": "a"}), state({"id": "a"}))),
        "Duplicate",
    )


def test_valid_chart_builds_fine():
    # a well-formed chart with every construct must NOT raise
    """
    Rule: src/statecharts/chart.py, Chart._validate: make_chart MUST accept a chart whose
      targets all exist, including targets in parallel regions, history and a final state.
    Given: parallel p with regions r1 (with history h, states x and y) and r2, and final f.
    When: make_chart builds it.
    Then: no error is raised, and chart.node("x") is found.
    Kind: project
    Catches: validation that rejects valid charts (control arm of this file's other tests).
    """
    chart = make_chart(statechart({"initial": "p"},
        parallel({"id": "p"},
            state({"id": "r1", "initial": "x"},
                history({"id": "h"}, transition({"target": "x"})),
                state({"id": "x"}, on("go", "y")),
                state({"id": "y"}, on("back", "h"))),
            state({"id": "r2", "initial": "m"},
                state({"id": "m"}, on("done", "f"))),
        ),
        final({"id": "f"}),
    ))
    assert chart.node("x") is not None
