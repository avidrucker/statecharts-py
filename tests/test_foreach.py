"""<foreach> behavior that the W3C suite does not pin."""
from statecharts import Session, Script, on_entry, state, statechart
from statecharts.elements import Foreach


def test_foreach_index_counts_from_zero():
    """
    Rule: W3C SCXML 4.6 leaves the first index to the data model. The Python data model
      MUST count from 0, as ECMAScript arrays do (W3C SCXML B.2).
    Given: a chart whose entry runs <foreach> over ["x", "y", "z"] with item and index.
    When: the session starts.
    Then: the loop body sees (0, "x"), (1, "y"), (2, "z"), in that order.
    Kind: standard
    Catches: an index that starts at 1, or a loop that skips or repeats an item.
    """
    seen = []
    Session(statechart({"initial": "a"},
        state({"id": "a"}, on_entry(Foreach(
            array=lambda env, data: ["x", "y", "z"], item="item", index="i",
            content=(Script(lambda env, data: seen.append((data["i"], data["item"]))),))))))
    assert seen == [(0, "x"), (1, "y"), (2, "z")]
