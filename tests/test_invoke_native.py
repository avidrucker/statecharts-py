"""Native (non-XML) <invoke> via the invoke() builder + Session startup drain."""
from statecharts import (
    Session, statechart, state, final, on_entry, transition, invoke, data_model,
    Send, ops, Script, on, handle, on_exit,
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
    assert s.wm.final_state == "finished"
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


def test_invoke_that_cannot_start_delivers_its_error_event():
    """The error raised while starting an invocation reaches the chart in the same
    macrostep, both at startup and after an event."""
    cases = [
        ({"type": "nonsense"}, "error.execution"),
        ({"src": "no-such-file.scxml"}, "error.communication"),
        ({"content": _child_that_logs_start([]), "namelist": ["undeclared"]}, "error.execution"),
    ]
    for opts, error in cases:
        def broken(sid):
            return state({"id": sid}, invoke(opts), on(error, "handled"))

        s = Session(statechart({"initial": "a"}, broken("a"), state({"id": "handled"})))
        assert s.in_state("handled"), (opts, s.configuration)

        s = Session(statechart({"initial": "idle"},
            state({"id": "idle"}, on("go", "a")), broken("a"), state({"id": "handled"})))
        s.send("go")
        assert s.in_state("handled"), (opts, s.configuration)


def test_failed_invoke_is_reported_once_and_not_retried():
    """Handling the error without leaving the state must not start the invoke again."""
    errors = []
    parent = statechart({"initial": "a"},
        state({"id": "a"},
            invoke({"type": "nonsense"}),
            handle("error.execution", lambda env, data: errors.append("error")),
            on("ping", None)),
    )
    s = Session(parent)
    assert errors == ["error"]
    s.send("ping")
    assert errors == ["error"]


def test_invoke_error_that_reenters_its_state_forever_is_detected():
    from statecharts import algorithm

    parent = statechart({"initial": "a"},
        state({"id": "a"}, invoke({"type": "nonsense"}), on("error.execution", "a")))
    saved, algorithm.MAX_SETTLE_ITERATIONS = algorithm.MAX_SETTLE_ITERATIONS, 50
    try:
        Session(parent)
    except RuntimeError:
        pass
    else:
        raise AssertionError("an endless macrostep went unnoticed")
    finally:
        algorithm.MAX_SETTLE_ITERATIONS = saved


def _boom(env, data):
    raise RuntimeError("boom")


def _invoke_session(opts, *transitions):
    return Session(statechart({"initial": "a"},
        state({"id": "a"}, invoke(opts), *transitions),
        state({"id": "execution"}), state({"id": "communication"})))


def test_failing_invoke_argument_raises_error_execution():
    """W3C 6.4: an error in any argument ends the invocation and queues error.execution.
    It must not escape to the caller, and no child may start."""
    log = []
    child = _child_that_logs_start(log)
    for opts in ({"content": child, "params": [("x", _boom)]},
                 {"content": child, "typeexpr": _boom},
                 {"srcexpr": _boom}):
        s = _invoke_session(opts, on("error.execution", "execution"),
                            on("error.communication", "communication"))
        assert s.in_state("execution"), (opts, s.configuration)
    assert log == []


def test_done_invoke_carries_the_childs_donedata():
    """W3C 6.4.3 / appendix D: done.invoke.<id> holds the final state's <donedata>,
    evaluated after the onexit handlers have run."""
    child = statechart({"initial": "f"}, data_model({"x": 1}),
        final({"id": "f", "donedata": lambda env, data: {"answer": data["x"]}},
              on_exit(Script(lambda env, data: [ops.assign("x", 42)]))))
    seen = []
    _invoke_session({"id": "kid", "content": child},
        handle("done.invoke.kid", lambda env, data: seen.append(data["_event"]["data"])))
    assert seen == [{"answer": 42}]
