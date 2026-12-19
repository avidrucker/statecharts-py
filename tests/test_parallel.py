from statecharts import Session, statechart, state, parallel, final, transition, on


def make_parallel_chart():
    return statechart({"initial": "p"},
        parallel({"id": "p"},
            state({"id": "a", "initial": "a1"},
                state({"id": "a1"}, on("a-go", "a2")),
                state({"id": "a2"}),
            ),
            state({"id": "b", "initial": "b1"},
                state({"id": "b1"}, on("b-go", "b2")),
                state({"id": "b2"}),
            ),
        ),
    )


def test_parallel_enters_all_regions():
    """
    Rule: W3C SCXML 3.4. Entering a <parallel> state MUST enter every child region, each by its
      own initial state.
    Given: parallel p with regions a (initial a1) and b (initial b1).
    When: the session starts.
    Then: the session is in p, a, a1, b and b1.
    Kind: standard
    Catches: a parallel state entered like a compound one, with only its first region.
    """
    s = Session(make_parallel_chart())
    assert s.in_state("p")
    assert s.in_state("a") and s.in_state("a1")
    assert s.in_state("b") and s.in_state("b1")


def test_parallel_regions_independent():
    """
    Rule: W3C SCXML 3.4, 3.13. An event MUST change only the regions that have a transition
      for it; the other regions MUST keep their states.
    Given: the same chart, in a1 and b1.
    When: a-go is sent, and then b-go.
    Then: after a-go the session is in a2 and b1; after b-go it is in a2 and b2.
    Kind: standard
    Catches: a transition in one region that exits or re-enters the other region.
    """
    s = Session(make_parallel_chart())
    s.send("a-go")
    assert s.in_state("a2")
    assert s.in_state("b1")  # b region untouched
    s.send("b-go")
    assert s.in_state("a2") and s.in_state("b2")


def test_parallel_done_event_when_all_regions_final():
    """
    Rule: W3C SCXML 3.4, 3.7. done.state.<parallel> MUST be raised when every region is in a
      final state, and MUST NOT be raised while one region is not.
    Given: parallel p with regions a and b, each with a final state; done.state.p targets
      alldone.
    When: a-fin is sent, and then b-fin.
    Then: the session is not in alldone after a-fin, and is in alldone after b-fin.
    Kind: standard
    Catches: done.state.p raised when the first region finishes, or never.
    """
    chart = statechart({"initial": "p"},
        parallel({"id": "p"},
            state({"id": "a", "initial": "a1"},
                state({"id": "a1"}, on("a-fin", "af")),
                final({"id": "af"}),
            ),
            state({"id": "b", "initial": "b1"},
                state({"id": "b1"}, on("b-fin", "bf")),
                final({"id": "bf"}),
            ),
        ),
        transition({"event": "done.state.p", "target": "alldone"}),
        state({"id": "alldone"}),
    )
    s = Session(chart)
    s.send("a-fin")
    assert not s.in_state("alldone")  # only one region final
    s.send("b-fin")
    assert s.in_state("alldone")  # done.state.p fired -> moved on


def test_conflicting_transitions_resolved_by_document_order():
    """
    Rule: W3C SCXML 3.13, Appendix D removeConflictingTransitions. When two selected
      transitions exit the same states, the processor MUST keep only the first in document
      order.
    Given: parallel p with regions r1 (state r1a, e -> out1) and r2 (state r2a, e -> out2);
      both transitions exit p.
    When: e is sent.
    Then: the configuration is {out1}.
    Kind: standard
    Catches: both transitions taken, or the later one kept (including a wrong cached exit set,
      #8).
    """
    chart = statechart({"initial": "p"},
        parallel({"id": "p"},
            state({"id": "r1", "initial": "r1a"},
                state({"id": "r1a"}, on("e", "out1")),  # exits the whole parallel
            ),
            state({"id": "r2", "initial": "r2a"},
                state({"id": "r2a"}, on("e", "out2")),  # also exits the whole parallel
            ),
        ),
        state({"id": "out1"}),
        state({"id": "out2"}),
    )
    s = Session(chart)
    s.send("e")
    # document order: r1's transition precedes r2's, so r1 wins and r2 is preempted.
    assert s.configuration == frozenset({"out1"}), s.configuration


def test_exit_set_clears_all_active_descendants_of_domain():
    """
    Rule: W3C SCXML 3.13, Appendix D computeExitSet. A transition MUST exit every active
      descendant of its domain, at every depth.
    Given: app > work > w_outer > w_inner, where reset in w_inner targets app, and bg in app
      targets done.
    When: reset is sent, and then bg.
    Then: the configuration is {app, work, w_outer, w_inner} after reset, and {done} after bg.
    Kind: standard
    Catches: an exit set that misses deeper descendants, which then stay active after bg
      (#14).
    """
    chart = statechart({"initial": "app"},
        state({"id": "app", "initial": "work"},
            state({"id": "work", "initial": "w_outer"},
                state({"id": "w_outer", "initial": "w_inner"},
                    state({"id": "w_inner"}, on("reset", "app")),  # exits `work` subtree
                ),
            ),
            on("bg", "done"),
        ),
        state({"id": "done"}),
    )
    s = Session(chart)
    assert s.configuration == frozenset({"app", "work", "w_outer", "w_inner"})
    s.send("reset")  # domain is `app`; every descendant exits, re-enter app->work->...
    assert s.configuration == frozenset({"app", "work", "w_outer", "w_inner"})
    s.send("bg")
    assert s.configuration == frozenset({"done"})


def test_conflicting_transitions_descendant_source_preempts_ancestor():
    """
    Rule: W3C SCXML 3.13, Appendix D removeConflictingTransitions. When a selected transition
      of a state conflicts with an earlier one of its ancestor, the processor MUST keep the
      descendant's and remove the ancestor's.
    Given: parallel B with its own transition e -> OUT, then region r2 (state C, no
      transition) and region r1 (state A, e -> INNER).
    When: e is sent.
    Then: the session is in INNER and not in OUT.
    Kind: standard
    Catches: a removal that keeps the first transition kept instead of the descendant's.
    """
    chart = statechart({"initial": "B"},
        parallel({"id": "B"},
            transition({"event": "e", "target": "OUT"}),        # parallel's own transition
            state({"id": "r2", "initial": "C"},
                state({"id": "C"}),                              # no transition on e -> selects B's
            ),
            state({"id": "r1", "initial": "A"},
                state({"id": "A"}, on("e", "INNER")),            # descendant source
            ),
        ),
        state({"id": "INNER"}),
        state({"id": "OUT"}),
    )
    s = Session(chart)
    s.send("e")
    # the descendant (A's) transition wins; the ancestor (B's) is removed -> INNER, not OUT
    assert s.in_state("INNER") and not s.in_state("OUT"), s.configuration
