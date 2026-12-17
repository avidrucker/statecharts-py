"""Public functions and rules that planted bugs got past: no other test noticed when they broke.

They describe what already works, so they pass on the code they were written for. Each was seen to
fail with a planted bug instead (RULES F2).
"""
import asyncio
import os
import tempfile

from statecharts import (
    Assign, AsyncSession, ChartRegistry, DurableRuntime, Event, ManualClock, MemoryEventQueue, Script, Send,
    Session, SqliteStore, choice, data_model, final, handle, history, initialize, make_chart, make_env, on, on_entry,
    on_exit, ops, parallel, state, statechart, to_dot, to_mermaid, transition,
)
from statecharts.algorithm import final_donedata, stop_session
from statecharts.data_model import LocalDataModel
from statecharts.elements import Invoke
from statecharts.events import coerce_event
from statecharts.scxml import load_string


# ---------------------------------------------------------------- sessions

def test_a_stopped_session_is_over_and_ran_its_exit_handlers():
    log = []
    env = make_env(make_chart(statechart({}, state({"id": "a"}, on_exit(Script(lambda e, d: log.append("exit")))))))
    wm = stop_session(env, initialize(env))
    assert (wm.running, log) == (False, ["exit"])


def test_donedata_comes_from_the_top_level_final_state():
    """Not from the final state of a compound state that is also active."""
    chart = make_chart(statechart(
        {}, state({"id": "a"}, final({"id": "inner", "donedata": lambda e, d: "inner"}), on("done.state.a", "end")),
        final({"id": "end", "donedata": lambda e, d: "outer"})))
    env = make_env(chart)
    wm = initialize(env)
    assert not wm.running and final_donedata(env, wm) == "outer"

    nested = make_chart(statechart({}, state({"id": "a"}, final({"id": "inner", "donedata": lambda e, d: "inner"}))))
    env = make_env(nested)
    assert final_donedata(env, initialize(env)) is None


def test_a_parallel_state_is_done_when_every_region_is():
    """A region without child states never is."""
    def region(n):
        return state({"id": n}, state({"id": n + "1"}, on(n, n + "2")), final({"id": n + "2"}))

    def done(*regions):
        s = Session(statechart({}, parallel({"id": "p"}, *regions, on("done.state.p", "z")), state({"id": "z"})))
        s.send("l")
        early = "z" in s.configuration
        s.send("r")
        return early, "z" in s.configuration
    assert done(region("l"), region("r")) == (False, True)
    assert done(region("l"), region("r"), state({"id": "plain"})) == (False, False)


def test_plain_functions_work_as_content():
    s = Session(statechart({}, state({"id": "a"}, data_model({"n": 1}), on_entry(lambda env, data: [ops.assign("n", data["n"] + 1)]))))
    assert s.data["n"] == 2


def test_assigning_replaces_a_whole_value_or_one_existing_part():
    def after(location, value):
        s = Session(statechart({}, state(
            {"id": "a"}, data_model({"l": [1, 2], "o": {"k": 1}, "failed": False}),
            on_entry(Assign(location, lambda e, d: value)), on("error.execution", "bad")), state({"id": "bad"})))
        return s.data["l"], s.data["o"], "bad" in s.configuration
    assert after("l", [9]) == ([9], {"k": 1}, False)
    assert after("l[1]", 9) == ([1, 9], {"k": 1}, False)
    assert after("o.new", 9) == ([1, 2], {"k": 1, "new": 9}, False)
    assert after("l[2]", 9) == ([1, 2], {"k": 1}, True), "one past the end"


def test_choice_takes_the_first_clause_that_holds():
    def goes(n):
        return Session(statechart(
            {"initial": "c"}, choice({"id": "c"}, lambda e, d: n > 5, "big", lambda e, d: n > 2, "middle", "small"),
            *(state({"id": x}) for x in ("big", "middle", "small")))).configuration
    assert [goes(n) for n in (9, 4, 1)] == [{"big"}, {"middle"}, {"small"}]


def test_a_none_clause_is_the_fallback():
    s = Session(statechart({"initial": "c"}, choice({"id": "c"}, lambda e, d: False, "x", None, "y"),
                           state({"id": "x"}), state({"id": "y"})))
    assert s.configuration == {"y"}


def test_a_session_changes_nothing_without_ops():
    store = {"a": 1}
    assert LocalDataModel().transact(store, None) == {"a": 1}


def test_extra_data_is_added_to_an_event_and_keeps_the_rest():
    e = coerce_event(Event("e", {"a": 1, "b": 1}, sendid="s", origin="o", invokeid="i"), {"b": 2})
    assert (e.name, e.data, e.sendid, e.origin, e.invokeid) == ("e", {"a": 1, "b": 2}, "s", "o", "i")


def test_transitions_know_what_they_lack():
    both = transition({"event": "e", "target": "t"})
    assert (both.is_eventless, both.is_targetless) == (False, False)
    assert transition({"target": "t"}).is_eventless and transition({"event": "e"}).is_targetless


# ---------------------------------------------------------------- queues and timers

def test_a_queue_knows_whether_anything_waits():
    q = MemoryEventQueue(clock=ManualClock())
    assert q.empty is True
    q.send(Event("e"), delay=5)
    assert q.empty is False


def test_the_durable_runtime_says_when_to_wake_up():
    clock = ManualClock(100.0)
    store = SqliteStore(":memory:", clock=clock)
    rt = DurableRuntime(store, ChartRegistry().register("c", statechart(
        {}, state({"id": "a"}, on_entry(Send("later", delay=3000), Send("sooner", delay=1000))))))
    assert rt.next_due() is None
    rt.start("c", "s")
    assert rt.next_due() == 101.0
    clock.advance(2)
    rt.tick()
    assert rt.next_due() == 103.0
    store.close()


def test_an_async_session_uses_the_given_environment():
    chart = make_chart(statechart({}, state({"id": "a"}, on("e", "z")), final({"id": "z"})))
    env = make_env(chart, event_queue=MemoryEventQueue(clock=ManualClock()))

    async def go():
        s = AsyncSession(chart, env=env)
        await s.send("e")
        await asyncio.wait_for(s.run(), 2)
        return s
    s = asyncio.run(go())
    assert s.env is env and s.configuration == {"z"}


# ---------------------------------------------------------------- SCXML

def scxml(body, attrs=""):
    return f'<scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" {attrs}>{body}</scxml>'


def test_a_child_chart_is_found_next_to_its_parent():
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "kid.scxml"), "w") as f:
            f.write(scxml('<final id="f"/>'))
        for src in ("kid.scxml", "file:kid.scxml", os.path.join(d, "kid.scxml")):
            s = Session(statechart({}, state({"id": "a"}, Invoke(src=src, id="k"), on("done.invoke.k", "ok"),
                                             on("error", "bad")), state({"id": "ok"}), state({"id": "bad"})),
                        extra={"_base_dir": d})
            assert s.configuration == {"ok"}, src


def test_donedata_is_dropped_from_states_that_cannot_have_it():
    root, _ = load_string(scxml('<state id="a"><donedata><content>1</content></donedata></state>'))
    (a,) = root.children
    assert (a.invokes, a.donedata) == ((), None)


def test_invoking_content_that_is_no_chart_is_an_error():
    root, _ = load_string(scxml('<state id="a"><invoke><content>text</content></invoke>'
                                '<transition event="error.execution" target="b"/></state><state id="b"/>'))
    assert Session(root).configuration == {"b"}


def test_a_document_chooses_its_first_state():
    body = '<state id="a"/><state id="b"/>'
    assert Session(load_string(scxml(body, 'initial="b"'))[0]).configuration == {"b"}
    assert Session(load_string(scxml(body))[0]).configuration == {"a"}


def test_documents_that_stop_early_are_the_parsers_error():
    import xml.etree.ElementTree as ET
    for text in ("", " ", "\ufeff", "<?xml version='1.0'?>", "<!-- x -->  "):
        try:
            load_string(text)
        except ET.ParseError:
            continue
        raise AssertionError(f"accepted {text!r}")


# ---------------------------------------------------------------- diagrams

def drawn():
    def is_ready(env, data):
        return True
    return statechart(
        {"initial": "a"},
        state({"id": "a"}, state({"id": "a1"}), history({"id": "h"}, transition({"target": "a1"})),
              transition({"event": "go", "target": "p", "cond": is_ready}),
              transition({"event": "skip", "target": "end", "cond": lambda e, d: True})),
        parallel({"id": "p"}, state({"id": "r1"}), state({"id": "r2"}, state({"id": "x"}), state({"id": "y"})),
                 transition({"target": "end"})),
        final({"id": "end"}))


def test_the_whole_mermaid_diagram():
    assert to_mermaid(drawn()) == """\
stateDiagram-v2
    [*] --> a
    state a {
        [*] --> a1
        a1
        state "h (history)" as h
    }
    state p {
        r1
        --
        [*] --> x
        x
        y
    }
    a --> p : go [is_ready]
    a --> end : skip [guard]
    end --> [*]
    p --> end : ε
    end --> [*]"""


def test_the_whole_dot_diagram():
    assert to_dot(drawn()) == """\
digraph statechart {
    rankdir=LR;
    node [shape=rounded];
    subgraph cluster_a {
        label="a";
        a1 [label="a1", shape=box];
    }
    subgraph cluster_p {
        label="p";
        r1 [label="r1", shape=box];
        subgraph cluster_r2 {
            label="r2";
            x [label="x", shape=box];
            y [label="y", shape=box];
        }
    }
    end [label="end", shape=doublecircle];
    a -> p [label="go [is_ready]"];
    a -> end [label="skip [guard]"];
    p -> end [label="ε"];
}"""
