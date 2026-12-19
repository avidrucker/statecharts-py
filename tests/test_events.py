from statecharts import event_matches
from statecharts import Session, statechart, state, transition, on


def test_event_prefix_matching():
    """
    Rule: W3C SCXML 3.12.1. A descriptor MUST match an event whose name equals it or starts with
      it followed by "."; "*" MUST match every event; "error.*" MUST match as "error" does.
      A transition with no descriptor (None) MUST NOT match any event.
    Given: the descriptors error, error.network, error.network.timeout, *, error.* and None.
    When: each is matched against event names.
    Then: error, error.network and error.network.timeout match error.network.timeout;
      error.network does not match error.disk; * matches anything.at.all; error.* matches
      error.network; error.network.timeout does not match error.network; None matches nothing.
    Kind: standard
    Catches: matching on a plain string prefix (so error.net would match error.network), a
      longer descriptor that matches a shorter event, or "*" not matching.
    """
    assert event_matches("error", "error.network.timeout")
    assert event_matches("error.network", "error.network.timeout")
    assert event_matches("error.network.timeout", "error.network.timeout")
    assert not event_matches("error.network", "error.disk")
    assert event_matches("*", "anything.at.all")
    assert event_matches("error.*", "error.network")
    assert not event_matches("error.network.timeout", "error.network")  # descriptor longer
    assert not event_matches(None, "error")


def test_multiple_descriptors():
    """
    Rule: W3C SCXML 3.12.1. A list of descriptors separated by spaces MUST match an event when any
      one of them matches it.
    Given: the descriptor lists "foo bar" and "foo qux".
    When: each is matched against bar.baz.
    Then: "foo bar" matches; "foo qux" does not.
    Kind: standard
    Catches: only the first descriptor of a list tried, or the list treated as one name.
    """
    assert event_matches("foo bar", "bar.baz")
    assert not event_matches("foo qux", "bar.baz")


def test_prefix_routing_specific_wins_by_document_order():
    """
    Rule: W3C SCXML 3.13. Among the transitions of a state that match an event, the processor
      MUST take the first in document order.
    Given: state h with a transition on error.network (to net), then one on error (to generic).
    When: error.network.timeout is sent to one session, and error.disk to another.
    Then: the first session is in net; the second is in generic.
    Kind: standard
    Catches: a later transition taken when an earlier one matches, or a prefix descriptor
      that fails to match a longer event name.
    """
    chart = statechart({"initial": "h"},
        state({"id": "h"},
            transition({"event": "error.network", "target": "net"}),
            transition({"event": "error", "target": "generic"}),
        ),
        state({"id": "net"}),
        state({"id": "generic"}),
    )
    s = Session(chart)
    s.send("error.network.timeout")
    assert s.in_state("net")

    s2 = Session(chart)
    s2.send("error.disk")
    assert s2.in_state("generic")
