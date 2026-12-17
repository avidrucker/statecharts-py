"""<foreach> behavior that the W3C suite does not pin."""
from statecharts import Session, Script, on_entry, state, statechart
from statecharts.elements import Foreach


def test_foreach_index_counts_from_zero():
    """W3C 4.6 leaves the base to the data model; ECMAScript (B.2) and Python count from 0."""
    seen = []
    Session(statechart({"initial": "a"},
        state({"id": "a"}, on_entry(Foreach(
            array=lambda env, data: ["x", "y", "z"], item="item", index="i",
            content=(Script(lambda env, data: seen.append((data["i"], data["item"]))),))))))
    assert seen == [(0, "x"), (1, "y"), (2, "z")]
