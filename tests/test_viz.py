from statecharts import (
    statechart, state, parallel, final, history, transition, on, to_mermaid, to_dot,
)


def sample():
    return statechart({"initial": "idle"},
        state({"id": "idle"}, on("start", "work")),
        state({"id": "work", "initial": "a"},
            state({"id": "a"}, on("next", "b")),
            state({"id": "b"}, on("finish", "done")),
        ),
        final({"id": "done"}),
    )


def test_mermaid_basic_structure():
    """
    Rule: src/statecharts/viz.py: to_mermaid MUST emit a Mermaid stateDiagram-v2 with the
      initial arrow, one edge per transition labeled with its event, a block per compound
      state, and an arrow from each final state to [*].
    Given: idle -> work (start); work > a -> b (next), b -> done (finish); done is final.
    When: to_mermaid renders it.
    Then: the text starts with "stateDiagram-v2" and contains "[*] --> idle",
      "idle --> work : start", "state work {", "a --> b : next" and "done --> [*]".
    Kind: project
    Catches: missing edges, labels or nesting, or a final state not marked as an end.
    """
    out = to_mermaid(sample())
    assert out.startswith("stateDiagram-v2")
    assert "[*] --> idle" in out
    assert "idle --> work : start" in out
    assert "state work {" in out
    assert "a --> b : next" in out
    # transition into a final also points the final to [*]
    assert "done --> [*]" in out


def test_mermaid_parallel_uses_divider():
    """
    Rule: src/statecharts/viz.py: to_mermaid MUST render a parallel state as a block whose
      regions are separated by "--".
    Given: parallel p with regions r1 and r2.
    When: to_mermaid renders it.
    Then: the text contains "state p {" and "--".
    Kind: project
    Catches: regions drawn as plain children, which Mermaid shows as one region.
    """
    chart = statechart({"initial": "p"},
        parallel({"id": "p"},
            state({"id": "r1", "initial": "x"}, state({"id": "x"})),
            state({"id": "r2", "initial": "y"}, state({"id": "y"})),
        ),
    )
    out = to_mermaid(chart)
    assert "state p {" in out
    assert "--" in out  # region divider


def test_mermaid_history_rendered():
    """
    Rule: src/statecharts/viz.py: to_mermaid MUST show history states.
    Given: compound m with shallow history h and child one.
    When: to_mermaid renders it.
    Then: the text contains "history".
    Kind: project
    Catches: history states left out of the diagram.
    """
    chart = statechart({"initial": "m"},
        state({"id": "m", "initial": "one"},
            history({"id": "h", "type": "shallow"}, transition({"target": "one"})),
            state({"id": "one"}),
        ),
    )
    out = to_mermaid(chart)
    assert "history" in out


def test_dot_basic_structure():
    """
    Rule: src/statecharts/viz.py: to_dot MUST emit a Graphviz digraph with a cluster per compound
      state, one edge per transition, and final states drawn as double circles.
    Given: the same chart as test_mermaid_basic_structure.
    When: to_dot renders it.
    Then: the text starts with "digraph statechart {", contains "subgraph cluster_work {",
      "idle -> work" and "shape=doublecircle", and ends with "}".
    Kind: project
    Catches: missing clusters or edges, or output that is not one closed digraph.
    """
    out = to_dot(sample())
    assert out.startswith("digraph statechart {")
    assert "subgraph cluster_work {" in out
    assert "idle -> work" in out
    assert "shape=doublecircle" in out  # the final state
    assert out.rstrip().endswith("}")


def test_safe_ids_for_dotted_names():
    # auto-generated / dotted ids must be sanitized to valid identifiers
    """
    Rule: src/statecharts/viz.py, _safe: ids MUST be written with every character other than
      letters, digits and "_" replaced by "_", so Mermaid can parse them.
    Given: a state with id "a.b.c" and a transition go to d.
    When: to_mermaid renders it.
    Then: the text contains "a_b_c" and not "a.b.c -->".
    Kind: project
    Catches: raw ids with dots in edges, which Mermaid cannot parse.
    """
    chart = statechart({},
        state({"id": "a.b.c"}, on("go", "d")),
        state({"id": "d"}),
    )
    out = to_mermaid(chart)
    assert "a_b_c" in out
    assert "a.b.c -->" not in out  # raw dotted id should not leak into an edge


def test_mermaid_points_at_the_default_initial_state():
    """
    Rule: W3C SCXML 3.3; src/statecharts/viz.py: when a compound state or a region has no
      initial attribute, its first child is its initial state, and to_mermaid MUST draw the
      initial arrow to that child.
    Given: a with child x, and parallel p with region r and child y; once with initial set to
      the first child, once without.
    When: to_mermaid renders each.
    Then: the [*] lines are "[*] --> a", "[*] --> x" and "[*] --> y", and both renderings are
      identical.
    Kind: project
    Catches: no initial arrow drawn when the initial is implicit.
    """
    def lines(opts):
        nested = statechart({}, state({"id": "a", **opts("x")}, state({"id": "x"})),
                            parallel({"id": "p"}, state({"id": "r", **opts("y")}, state({"id": "y"}))))
        return to_mermaid(nested).splitlines()
    given = lines(lambda first: {"initial": first})
    assert [x.strip() for x in given if "[*]" in x] == ["[*] --> a", "[*] --> x", "[*] --> y"]
    assert lines(lambda first: {}) == given
