"""Fast W3C conformance regression guard.

Runs a curated subset of the real W3C mandatory ecmascript tests (one per major
feature area) and asserts each reaches the `pass` state. The full suite lives in
tests/w3c/runner.py; this keeps the main test run quick while catching regressions.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "w3c"))

from runner import CASES, run_case  # noqa: E402

# (test id -> what it exercises)
REPRESENTATIVE = {
    "test144": "internal event ordering (FIFO)",
    "test279": "early binding of unentered-state data",
    "test280": "late binding",
    "test403b": "optimally-enabled-set is a set",
    "test404": "exit order (reverse document order)",
    "test406": "entry order (document order)",
    "test412": "initial-transition content ordering",
    "test421": "internal events take priority over external",
    "test159": "error aborts subsequent executable content",
    "test294": "donedata param/content populates done event",
    "test529": "content body as event data (loose equality)",
    "test189": "#_internal send target",
    "test152": "illegal foreach array -> error.execution",
    "test496": "unknown session target -> error.communication",
    "test226": "invoke child + param passing",
    "test239": "invoke child -> done.invoke",
    "test347": "bidirectional parent<->child event i/o (#_parent / #_child)",
    "test192": "send to child via #_invokeid",
    "test552": "<data src> loads initial value from a file",
    "test525": "JS array <foreach> shallow copy + [].concat",
    "test187": "delayed cross-session send dies with the child",
}


def _check(test_id):
    r = run_case(os.path.join(CASES, f"{test_id}.scxml"))
    assert r.status == "PASS", f"{test_id} ({REPRESENTATIVE[test_id]}): {r.status} {r.detail}"


def test_w3c_representative_subset():
    """
    Rule: W3C SCXML conformance suite (IRP): each chart MUST reach its pass state. This
      test runs 21 of the 159, one per feature area, so the normal test run checks them;
      tests/w3c/runner.py runs all of them.
    Given: the 21 W3C charts in REPRESENTATIVE (event order, binding, entry and exit order,
      errors, donedata, send targets, invoke, foreach, data src, delayed sends).
    When: each chart runs on the ECMAScript data model.
    Then: every chart ends with status PASS.
    Kind: standard
    Catches: a change that breaks one of those feature areas when the W3C runner is not run.
    """
    for test_id in REPRESENTATIVE:
        _check(test_id)
