"""Child charts that run while their parent's session is in a database.

``control`` tests pass with and without storing children; ``prove`` tests fail without it.
"""
import importlib.util
import json
import os
import sys
import tempfile

from statecharts import (
    ChartRegistry, DurableRuntime, ManualClock, Send, SqliteStore, data_model, final, handle, invoke, on, on_entry,
    on_exit, ops, state, statechart, transition,
)
from statecharts.durable import wm_from_jsonable, wm_to_jsonable


def ticker(name="tick"):
    """Counts three ticks of one second, tells its parent each time, and ends with the count."""
    def count(env, data):
        return [ops.assign("n", data["n"] + 1)]
    return statechart(
        {"initial": "run"}, data_model({"n": 0}),
        state({"id": "run"}, on_entry(Send(name, delay=1000)), on(name, "check"), on("hurry", "done")),
        state({"id": "check"}, on_entry(count, Send("progress", target="#_parent", data=lambda e, d: {"n": d["n"]})),
              transition({"target": "run", "cond": lambda e, d: d["n"] < 3}), transition({"target": "done"})),
        final({"id": "done", "donedata": lambda e, d: {"total": d["n"]}}))


def parent(child, **opts):
    def seen(env, data):
        return [ops.assign("seen", [*data["seen"], data["_event"]["data"]])]
    return statechart(
        {"initial": "idle"}, data_model({"seen": []}),
        state({"id": "idle"}, on("go", "busy")),
        state({"id": "busy"}, invoke({"content": child, "id": "kid", **opts}), handle("progress", seen),
              on("leave", "idle"), transition({"event": "done.invoke.kid", "target": "ended"}, seen)),
        state({"id": "ended"}))


class Restarting:
    """A session in a database file. Every step opens it anew, as another process would."""

    def __init__(self, chart, path, **runtime):
        self.chart, self.path, self.clock, self.options = chart, path, ManualClock(), runtime
        self._with(lambda rt: rt.start("c", "s"))

    def _with(self, f):
        store = SqliteStore(self.path, clock=self.clock)
        try:
            return f(DurableRuntime(store, ChartRegistry().register("c", self.chart), **self.options))
        finally:
            store.close()

    def send(self, event):
        self._with(lambda rt: rt.enqueue("s", event))
        self.run()

    def run(self):
        while self._with(lambda rt: rt.tick(max_steps=1)):
            pass

    def advance(self, seconds):
        self.clock.advance(seconds)
        self.run()

    @property
    def wm(self):
        return self._with(lambda rt: rt.load("s"))

    @property
    def dead(self):
        return self._with(lambda rt: rt.store.dead_letters())


def restarting(test):
    def run():
        with tempfile.TemporaryDirectory() as d:
            test(lambda chart, **kw: Restarting(chart, os.path.join(d, "db"), **kw))
    run.__name__, run.__doc__ = test.__name__, test.__doc__
    return run


@restarting
def test_control_a_session_without_children(begin):
    """
    Rule: src/statecharts/durable.py, module docstring: a stored session without children MUST be stored in the same form as before
      children could be stored (no "invocations" key), as plain JSON.
    Given: the parent chart in idle, in a SQLite file reopened for every step.
    When: its working memory is loaded and converted with wm_to_jsonable.
    Then: the configuration is {idle}, the form survives a JSON round trip, and it has no
      "invocations" key.
    Kind: project
    Catches: a change to the stored form that breaks sessions stored by older versions
      (control arm).
    """
    s = begin(parent(ticker()))
    assert s.wm.configuration == {"idle"}
    assert json.loads(json.dumps(wm_to_jsonable(s.wm))) == wm_to_jsonable(s.wm)
    assert "invocations" not in wm_to_jsonable(s.wm), "the stored form is as before"


@restarting
def test_prove_a_child_keeps_running_over_restarts(begin):
    """
    Rule: src/statecharts/durable.py, module docstring: a running <invoke> child MUST be stored with its parent, and its timers MUST
      wait in the parent's queue, so it keeps running when every step opens the database anew.
    Given: the parent in busy, running child ticker, which ticks every 1 s, tells the parent
      progress n, and ends after 3 ticks with donedata total = 3.
    When: the clock advances 0.9 s, 0.1 s, 1 s and 1 s, each step in a new process' view.
    Then: the child is in run; the parent has seen 0, 1 and 2 progress events after the first
      three advances; after the last it is in ended, its last seen data is {total: 3}, no
      invocation is left and nothing is dead-lettered.
    Kind: project
    Catches: children dropped when the session is stored, or their timers lost.
    """
    s = begin(parent(ticker()))
    s.send("go")
    assert s.wm.invocations["kid"].wm.configuration == {"run"}
    for seconds, ticks in ((0.9, 0), (0.1, 1), (1, 2)):
        s.advance(seconds)
        assert s.wm.datamodel["seen"] == [{"n": i + 1} for i in range(ticks)]
    s.advance(1)
    assert s.wm.configuration == {"ended"}
    assert s.wm.datamodel["seen"][-1] == {"total": 3}
    assert s.wm.invocations == {} and s.dead == []


@restarting
def test_prove_a_stored_child_can_be_reached_and_cancelled(begin):
    """
    Rule: src/statecharts/durable.py, module docstring; W3C SCXML 6.4: leaving the invoking state MUST cancel a stored child, so its
      timer reaches nobody; a new child MUST receive forwarded events (autoforward).
    Given: the parent with ticker invoked with autoforward; go has started the child.
    When: leave is sent, 10 s pass, go is sent, and hurry is sent.
    Then: after leave there is no invocation; after 10 s the parent is in idle and has seen
      nothing; after hurry (forwarded to the new child, which ends) the parent is in ended.
    Kind: project
    Catches: a cancelled child's timer still delivered, or autoforward lost after storing.
    """
    s = begin(parent(ticker(), autoforward=True))
    s.send("go")
    s.send("leave")
    assert s.wm.invocations == {}
    s.advance(10)  # the timer of the cancelled child comes due, for nobody
    assert (s.wm.configuration, s.wm.datamodel["seen"]) == ({"idle"}, [])
    s.send("go")
    s.send("hurry")  # forwarded to the new child
    assert s.wm.configuration == {"ended"}


@restarting
def test_prove_exit_actions_of_a_stored_child_run(begin):
    """
    Rule: src/statecharts/durable.py, module docstring; W3C SCXML 6.4: when the invoking state is left, a stored child MUST run its exit
      actions, with the services of the parent's environment.
    Given: a child in state k, whose exit action records env["tag"]; the parent's runtime has
      extra tag = "bye"; go has started the child.
    When: leave is sent.
    Then: the recorded list is ["bye"].
    Kind: project
    Catches: a stored child cancelled without running its exit actions, or run without the
      parent's environment.
    """
    out = []
    kid = statechart({}, state({"id": "k"}, on_exit(lambda env, data: out.append(env["tag"]))))
    s = begin(parent(kid), extra={"tag": "bye"})
    s.send("go")
    s.send("leave")
    assert out == ["bye"], "with the services of the parent's environment"


@restarting
def test_prove_grandchildren_are_stored_too(begin):
    """
    Rule: src/statecharts/durable.py, module docstring: children of children MUST be stored with the session too.
    Given: the parent invokes middle, which invokes ticker (as inner) and ends when inner ends.
    When: go is sent, and the clock advances 1 s three times.
    Then: after go, inner is in run inside middle inside the parent; after 3 s the parent is
      in ended.
    Kind: project
    Catches: storing only the first level of children.
    """
    middle = statechart({}, state({"id": "m"}, invoke({"content": ticker("t2"), "id": "inner"}),
                                  on("done.invoke.inner", "mdone")), final({"id": "mdone"}))
    s = begin(parent(middle))
    s.send("go")
    assert s.wm.invocations["kid"].wm.invocations["inner"].wm.configuration == {"run"}
    for _ in range(3):
        s.advance(1)
    assert s.wm.configuration == {"ended"}


@restarting
def test_prove_a_changed_chart_is_an_error_and_not_another_child(begin):
    """
    Rule: src/statecharts/durable.py, module docstring: when the parent's chart no longer has the invoke of a stored child, loading MUST
      fail and the event MUST be dead-lettered, and the stored session MUST NOT change.
    Given: the parent with a running child; then the registered chart is replaced by one
      without the invoke.
    When: the clock advances 100 s six times.
    Then: the stored session is unchanged, and the first dead letter's last_error contains
      "no longer has the invoke".
    Kind: project
    Catches: a stored child silently matched to another invoke, or dropped.
    """
    s = begin(parent(ticker()))
    s.send("go")
    s.chart = statechart({"initial": "idle"}, state({"id": "idle"}), state({"id": "busy"}))
    before = wm_to_jsonable(s.wm)
    for _ in range(6):
        s.advance(100)
    assert wm_to_jsonable(s.wm) == before
    assert "no longer has the invoke" in s.dead[0]["last_error"]


def test_prove_generated_ids_do_not_repeat_in_another_process():
    """
    Rule: W3C SCXML 6.4.1; src/statecharts/durable.py: a generated invokeid MUST have the form
      stateid.platformid, and ids and tokens MUST NOT repeat in another process, where stored
      sessions may already use them.
    Given: a chart whose state a invokes a child with no id.
    When: two separate Python processes each start a session and print the invokeid and token.
    Then: the 4 values are all different, and the first invokeid starts with "a.".
    Kind: standard
    Catches: ids from a counter that starts again at each process start.
    """
    import subprocess
    code = ("from statecharts import *; s = Session(statechart({}, state({'id': 'a'}, "
            "invoke({'content': statechart({}, state({'id': 'k'}))})))); (i,) = s.wm.invocations.values(); "
            "print(i.invokeid, i.token)")
    ids = [subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}).stdout.split() for _ in range(2)]
    assert len({x for pair in ids for x in pair}) == 4, ids
    assert ids[0][0].startswith("a."), "W3C 6.4.1: stateid.platformid"


def _runner():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "w3c", "runner.py")
    spec = importlib.util.spec_from_file_location("w3c_runner", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["w3c_runner"] = module  # its dataclass looks itself up
    spec.loader.exec_module(module)
    return module


def test_prove_every_w3c_chart_gives_the_same_result_when_stored():
    """
    Rule: src/statecharts/durable.py, module docstring: running a chart in a database, with its memory read back before every event,
      MUST give the same result as running it in memory.
    Given: every W3C chart that passes or fails in memory (not sub-charts), on a SQLite store
      in memory with a manual clock.
    When: each runs one step per new runtime, for at most 500 steps, the clock jumping to the
      next due time.
    Then: each ends with the same PASS or FAIL as in memory, with no dead letters; more than 20
      of them stored a running child at some step.
    Kind: project
    Catches: any state, data, timer or child that the stored form loses or changes.
    """
    from statecharts import make_chart
    from statecharts.ecma import EcmaExecutionModel
    from statecharts.scxml import load_file

    w3c = _runner()
    different, with_children = [], 0
    for file in sorted(f for f in os.listdir(w3c.CASES) if f.endswith(".scxml") and "sub" not in f):
        name = file[:-len(".scxml")]
        path = os.path.join(w3c.CASES, file)
        expected = w3c.run_case(path).status
        if expected not in ("PASS", "FAIL"):
            continue
        root, meta = load_file(path)
        clock = ManualClock()
        store = SqliteStore(":memory:", clock=clock)
        charts = ChartRegistry().register("c", make_chart(root))
        extra = {"_name": meta["name"], "_binding": meta["binding"], "_base_dir": w3c.CASES}

        def runtime():
            return DurableRuntime(store, charts, execution_model=EcmaExecutionModel(), extra=extra)
        runtime().start("c", name)
        stored_child = False
        for _ in range(500):
            wm = runtime().load(name)
            stored_child |= bool(wm.invocations)
            due = store.next_due()
            if not wm.running or due is None:
                break
            clock.set(max(clock.now(), due))
            runtime().tick(max_steps=1)
        with_children += stored_child
        reached = set(wm.configuration) | {wm.final_state}
        got = "PASS" if "pass" in reached else "FAIL" if "fail" in reached else "INCOMPLETE"
        if got != expected or store.dead_letters():
            different.append((name, expected, got, [dict(x)["last_error"] for x in store.dead_letters()]))
        store.close()
    assert different == []
    assert with_children > 20, with_children
