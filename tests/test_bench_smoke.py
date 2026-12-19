"""Smoke test guarding the benchmark harness (issue #10).

The benchmark's numbers are only meaningful if each chart shape actually transitions
on a ``go`` event. If a builder regressed, ``process_event`` would be a no-op and the
harness would report a huge, meaningless events/sec (and the O(N^2) scaling finding
would silently evaporate). These tests make that failure mode visible in the normal
test run, and exercise the harness's own self-check.
"""
import os
import sys

# The harness lives at repo-root/bench (outside the packaged src/); add it to the path.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "bench"))

import run_bench  # noqa: E402

from statecharts import initialize, make_chart, make_env, process_event  # noqa: E402


def _config_after_one_event(root):
    env = make_env(make_chart(root))
    wm = initialize(env)
    before = wm.configuration
    wm = process_event(env, wm, "go")
    return before, wm.configuration


def test_every_shape_transitions_on_go():
    """
    Rule: #10: every chart of bench/run_bench.py MUST change its configuration on one go event,
      or the benchmark times a step that does nothing.
    Given: the wide (4 regions), deep (4 levels) and loop charts of the benchmark.
    When: go is processed once on each.
    Then: each configuration differs from the one before and is not empty.
    Kind: tooling
    Catches: a benchmark chart that no longer reacts to go.
    """
    for name, build in (
        ("wide", lambda: run_bench.wide_chart(4)),
        ("deep", lambda: run_bench.deep_chart(4)),
        ("loop", run_bench.loop_chart),
    ):
        before, after = _config_after_one_event(build())
        assert after != before, f"{name} chart did not transition on 'go'"
        assert after, f"{name} chart ended with an empty configuration"


def test_wide_fires_one_transition_per_region():
    """
    Rule: #10: in the wide benchmark chart, each go MUST move every region one step, which is
      what its scaling numbers assume.
    Given: the wide chart with 4 regions, each in r{i}_0.
    When: go is processed once.
    Then: the configuration is {p, r0..r3, r0_1..r3_1}.
    Kind: tooling
    Catches: a wide chart, or an engine change, where one go moves fewer regions than all.
    """
    before, after = _config_after_one_event(run_bench.wide_chart(4))
    # all 4 regions moved from r{i}_0 to r{i}_1
    assert after == frozenset({"p"} | {f"r{i}" for i in range(4)}
                              | {f"r{i}_1" for i in range(4)}), after


def test_drive_self_check_rejects_a_no_op_chart():
    """
    Rule: #10: run_bench.drive MUST raise when the chart does not transition on go.
    Given: a chart with one atomic state and no transitions.
    When: drive runs it for 10 events.
    Then: AssertionError is raised with "did not transition" in its message.
    Kind: tooling
    Catches: a drive() that benchmarks a chart that does nothing without saying so.
    """
    from statecharts import state, statechart

    # a single atomic state with no matching transition: 'go' is a no-op
    dead = statechart({"initial": "x"}, state({"id": "x"}))
    try:
        run_bench.drive(dead, events=10, alloc=False)
    except AssertionError as exc:
        assert "did not transition" in str(exc)
    else:
        raise AssertionError("drive() accepted a no-op chart — self-check is broken")
