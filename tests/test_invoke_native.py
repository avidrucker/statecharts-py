"""Native (non-XML) <invoke> via the invoke() builder + Session startup drain."""
from statecharts import (
    Session, statechart, state, final, on_entry, transition, invoke, data_model,
    Send, ops, Script, on, handle, on_exit,
)


def test_native_invoke_child_completes_at_startup():
    """
    Rule: W3C SCXML 6.4, Appendix D. Events that an invoked child sends to its parent while
      the session starts MUST be processed before Session() returns, as MUST done.invoke.
    Given: running invokes child c, which sends hello to #_parent and ends at once; hello sets
      heard = True; done.invoke targets the final finished.
    When: the session starts.
    Then: the session has ended (finished is its only top-level final) and heard is True.
    Kind: standard
    Catches: a Session that does not process the events queued during initialization.
    """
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
    assert not s.running
    assert s.data.get("heard") is True


def test_native_invoke_param_seeds_declared_child_var():
    # child declares `threshold`, so the invoke <param> value (42) is applied
    """
    Rule: W3C SCXML 6.4.4. A <param> of an <invoke> MUST set the child's data item of the same
      name, when the child declares it.
    Given: a child that declares threshold = 0 and sends over to its parent when
      threshold >= 10, else under; the parent invokes it with param threshold = 42.
    When: the session starts.
    Then: the parent is in high.
    Kind: standard
    Catches: invoke params ignored, or applied before the child's own <data> resets them.
    """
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
    """
    Rule: W3C SCXML 6.4.2, Appendix D. Exiting the invoking state MUST cancel its child, and
      entering it again MUST start a new child; a targetless transition exits nothing and
      MUST NOT restart it. This holds with and without an explicit invoke id.
    Given: state a invokes a child that logs "start" on entry; again targets a; stay is
      targetless.
    When: stay is sent, and then again.
    Then: the log is ["start"] after stay, and ["start", "start"] after again, with one
      invocation (for both opts).
    Kind: standard
    Catches: a child kept across exit and re-entry in one macrostep, or restarted by a
      targetless transition.
    """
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
    """
    Rule: W3C SCXML 6.4.2, Appendix D. A child MUST be restarted when its state is exited and
      entered again in separate microsteps of one macrostep.
    Given: a invokes the logging child; bounce goes to b, which has an eventless transition
      back to a.
    When: bounce is sent.
    Then: the session is in a, and the log is ["start", "start"].
    Kind: standard
    Catches: invocations tracked per macrostep, so the exit is not seen as a cancel.
    """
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
    """
    Rule: W3C SCXML 6.4, Appendix D. An <invoke> MUST be started only for states still active
      at the end of the macrostep.
    Given: a invokes the logging child and has an eventless transition to b.
    When: the session starts.
    Then: the session is in b, and the log is empty.
    Kind: standard
    Catches: invokes started on entry instead of at the end of the macrostep.
    """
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
    """
    Rule: W3C SCXML 6.4.2, Appendix D. When an <invoke> cannot start, its error event MUST be
      processed in the same macrostep, at session start and after an event. The error is
      error.execution for an unknown type or an undeclared namelist item, and
      error.communication for a src file that is missing (src/statecharts/invocations.py).
    Given: three broken invokes: type "nonsense", src "no-such-file.scxml", and namelist
      ["undeclared"]; each in state a, whose error transition targets handled.
    When: a session starts in a; and a second session enters a by go.
    Then: each session is in handled, for each case.
    Kind: standard
    Catches: an error event that waits for the next external event, or the wrong error name.
    """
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
    """
    Rule: W3C SCXML Appendix D. An <invoke> MUST be started once per entry of its state, so
      handling its error without leaving the state MUST NOT start it again.
    Given: state a with invoke type "nonsense", a handler for error.execution that records it,
      and a targetless ping.
    When: the session starts, and ping is sent.
    Then: one error is recorded after start, and still one after ping.
    Kind: standard
    Catches: failed invokes kept in the list to start, so every step retries them.
    """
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
    """
    Rule: src/statecharts/algorithm.py, MAX_SETTLE_ITERATIONS: a macrostep that never ends MUST
      raise RuntimeError instead of running forever.
    Given: state a with invoke type "nonsense", whose error.execution re-enters a; the limit is
      set to 50.
    When: the session starts.
    Then: RuntimeError is raised.
    Kind: project
    Catches: an endless macrostep that hangs, because the limit is not checked on this path.
    """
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
    """
    Rule: W3C SCXML 6.4.2, 4.9. When evaluating an argument of an <invoke> fails, the processor
      MUST NOT start the child and MUST raise error.execution; the error MUST NOT reach the
      caller.
    Given: three invokes whose param, typeexpr or srcexpr raises RuntimeError; error.execution
      targets execution and error.communication targets communication.
    When: a session starts with each.
    Then: each session is in execution, and the child never logged "start".
    Kind: standard
    Catches: an exception escaping the Session, a child started anyway, or the wrong error.
    """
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
    """
    Rule: W3C SCXML 5.5, Appendix D. done.invoke.<id> MUST carry the <donedata> of the child's
      final state, evaluated after that state's onexit has run.
    Given: a child with x = 1 that starts in final f; f's onexit sets x = 42, and its
      donedata is {answer: x}; the parent invokes it as kid.
    When: the session starts.
    Then: done.invoke.kid arrives once, with data {answer: 42}.
    Kind: standard
    Catches: donedata evaluated before onexit, or not sent with done.invoke.
    """
    child = statechart({"initial": "f"}, data_model({"x": 1}),
        final({"id": "f", "donedata": lambda env, data: {"answer": data["x"]}},
              on_exit(Script(lambda env, data: [ops.assign("x", 42)]))))
    seen = []
    _invoke_session({"id": "kid", "content": child},
        handle("done.invoke.kid", lambda env, data: seen.append(data["_event"]["data"])))
    assert seen == [{"answer": 42}]
