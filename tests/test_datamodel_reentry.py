"""Regression test for #38 — early-binding datamodel must not be re-applied on state re-entry.

Graduated from the SCP-C-061 Claim test (code-review finding §1.1). Keeps its Claim ID in the
docstring for verify-claims ledger parity.
"""


def test_scp_c_061_datamodel_not_reapplied_on_entry():
    """
    Rule: W3C SCXML 5.3; fixed in #38. With early binding, the processor MUST give each <data>
      its initial value once, at document initialization, and MUST NOT give it again when its
      state is entered.
    Given: early binding; v is declared with value 1 in state B; the session is in A, and
      setv has set v to 5.
    When: go enters B.
    Then: v is 5.
    Kind: standard
    Catches: <data> initialized again on each entry (claim SCP-C-061: the set of initialized
      states rebuilt from the configuration on each step instead of kept in working memory).
    """
    from statecharts.chart import statechart, state, data_model
    from statecharts import on, handle, ops
    from statecharts.simple import Session

    chart = statechart(
        {"initial": "A"},
        state(
            {"id": "A"},
            handle("setv", lambda env, d: [ops.assign("v", 5)]),
            on("go", "B"),
        ),
        state({"id": "B"}, data_model({"v": 1}), on("back", "A")),
    )
    s = Session(chart)
    assert s.data.get("v") == 1, "early binding: v initialized to 1 at document start"
    s.send("setv")
    assert s.data.get("v") == 5, "v set to 5 while B inactive"
    s.send("go")  # enter B
    assert s.data.get("v") == 5, (
        f"datamodel re-applied on entry: v was reset to {s.data.get('v')!r}, expected 5"
    )


def test_late_binding_sets_data_on_the_first_entry_only():
    """
    Rule: W3C SCXML 5.3; fixed in #39. With late binding, the processor MUST give a <data> its
      initial value when its state is first entered, and MUST NOT give it again later.
    Given: late binding; v is declared with value 1 in state B; the session is in A.
    When: go enters B; then back, setv (v = 5) and go enter B a second time.
    Then: v is None before the first entry, 1 after it, and 5 after the second entry.
    Kind: standard
    Catches: late-bound <data> never initialized, or initialized again on each entry.
    """
    from statecharts import Session, data_model, handle, on, ops, state, statechart

    s = Session(statechart(
        {"initial": "A"},
        state({"id": "A"}, handle("setv", lambda env, d: [ops.assign("v", 5)]), on("go", "B")),
        state({"id": "B"}, data_model({"v": 1}), on("back", "A")),
    ), extra={"_binding": "late"})
    assert s.data["v"] is None
    s.send("go")
    assert s.data["v"] == 1, "the first entry didn't initialize it"
    for event in ("back", "setv", "go"):
        s.send(event)
    assert s.data["v"] == 5, "a later entry initialized it again"
