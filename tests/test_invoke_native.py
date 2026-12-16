"""Native (non-XML) <invoke> via the invoke() builder + Session startup drain."""
from statecharts import (
    Session, statechart, state, final, on_entry, transition, invoke, data_model,
    Send, ops, Script, on,
)


def test_native_invoke_child_completes_at_startup():
    child = statechart({"initial": "go"},
        state({"id": "go"},
            on_entry(Send("hello", target="#_parent")),
            transition({"target": "fin"})),
        final({"id": "fin"}),
    )
    parent = statechart({"initial": "running"},
        state({"id": "running"},
            invoke({"id": "c", "content": child}),
            transition({"event": "hello"},
                       Script(lambda env, data: [ops.assign("heard", True)])),
            transition({"event": "done.invoke", "target": "finished"})),
        final({"id": "finished"}),
    )
    # Session.__init__ must drain the events the child emitted during initialize().
    s = Session(parent)
    assert s.in_state("finished")
    assert s.data.get("heard") is True


def test_native_invoke_param_seeds_declared_child_var():
    # child declares `threshold`, so the invoke <param> value (42) is applied
    child = statechart({"initial": "check"},
        data_model({"threshold": 0}),
        state({"id": "check"},
            transition({"cond": lambda env, data: data.get("threshold", 0) >= 10,
                        "target": "fin"},
                       Send("over", target="#_parent")),
            transition({"target": "fin"}, Send("under", target="#_parent"))),
        final({"id": "fin"}),
    )
    parent = statechart({"initial": "run"},
        state({"id": "run"},
            invoke({"content": child, "params": [("threshold", 42)]}),
            transition({"event": "over", "target": "high"}),
            transition({"event": "under", "target": "low"})),
        state({"id": "high"}),
        state({"id": "low"}),
    )
    s = Session(parent)
    assert s.in_state("high")  # 42 >= 10


def _child_that_logs_start(log):
    return statechart({"initial": "c"},
        state({"id": "c"}, on_entry(Script(lambda env, data: log.append("start")))))


def test_reentering_the_invoking_state_restarts_the_child():
    """Exit + re-entry in one macrostep cancels the invocation and starts a new one,
    with or without an explicit id."""
    for opts in ({}, {"id": "c"}):
        log = []
        parent = statechart({"initial": "a"},
            state({"id": "a"},
                invoke({**opts, "content": _child_that_logs_start(log)}),
                on("again", "a"),
                on("stay", None)),
        )
        s = Session(parent)
        assert log == ["start"]
        s.send("stay")  # targetless: the state is not exited, so the child lives on
        assert log == ["start"], opts
        s.send("again")
        assert log == ["start", "start"], opts
        assert len(s.wm.invocations) == 1, opts


def test_reentry_through_an_intermediate_state_restarts_the_child():
    """The same when the exit and the re-entry are separate microsteps."""
    log = []
    parent = statechart({"initial": "a"},
        state({"id": "a"},
            invoke({"id": "c", "content": _child_that_logs_start(log)}),
            on("bounce", "b")),
        state({"id": "b"}, transition({"target": "a"})),
    )
    s = Session(parent)
    s.send("bounce")
    assert s.in_state("a")
    assert log == ["start", "start"]


def test_invoke_is_not_started_for_a_state_left_within_the_macrostep():
    log = []
    parent = statechart({"initial": "a"},
        state({"id": "a"},
            invoke({"id": "c", "content": _child_that_logs_start(log)}),
            transition({"target": "b"})),
        state({"id": "b"}),
    )
    s = Session(parent)
    assert s.in_state("b")
    assert log == []
