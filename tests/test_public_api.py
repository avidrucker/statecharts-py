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
from statecharts.algorithm import stop_session
from statecharts.data_model import LocalDataModel
from statecharts.elements import Invoke
from statecharts.events import coerce_event
from statecharts.scxml import load_string


# ---------------------------------------------------------------- sessions

def test_a_stopped_session_is_over_and_ran_its_exit_handlers():
    """
    Rule: W3C SCXML Appendix D exitInterpreter; src/statecharts/algorithm.py, stop_session:
      stopping a session MUST run the onexit of its active states and end it.
    Given: a session in state a, whose onexit logs "exit".
    When: stop_session is called.
    Then: running is False and the log is ["exit"].
    Kind: standard
    Catches: stop_session that ends the session without running exit handlers.
    """
    log = []
    env = make_env(make_chart(statechart({}, state({"id": "a"}, on_exit(Script(lambda e, d: log.append("exit")))))))
    wm = stop_session(env, initialize(env))
    assert (wm.running, log) == (False, ["exit"])


def test_done_invoke_carries_the_donedata_of_the_top_level_final_state():
    """
    Rule: W3C SCXML 6.4, 5.5, Appendix D (exitInterpreter, returnDoneEvent): when an invoked child
      ends, the parent MUST get done.invoke.<id> with the <donedata> of the top-level <final> that
      ended it, not of a final child of a compound state; a child that has not ended MUST send none.
    Given: a parent p invoking w, whose transition on done.invoke.w records _event.data. Child 1:
      a, with final child inner (donedata "inner"), going on done.state.a to the top-level final
      end (donedata "outer"). Child 2: only a and inner.
    When: each parent starts.
    Then: with child 1 the parent records ["outer"]; with child 2 it records nothing.
    Kind: standard
    Catches: done data taken from the first final state found, or a done.invoke sent by a child
      that has not ended.
    """
    from statecharts import invoke

    def parent_of(child):
        got = []
        record = Script(lambda e, d: got.append(d["_event"]["data"]) or [])
        Session(statechart({}, state({"id": "p"}, invoke({"id": "w", "content": child}),
                                     transition({"event": "done.invoke.w"}, record))))
        return got

    ends = statechart({}, state({"id": "a"}, final({"id": "inner", "donedata": lambda e, d: "inner"}),
                                on("done.state.a", "end")),
                      final({"id": "end", "donedata": lambda e, d: "outer"}))
    assert parent_of(ends) == ["outer"]
    still_running = statechart({}, state({"id": "a"}, final({"id": "inner", "donedata": lambda e, d: "inner"})))
    assert parent_of(still_running) == []


def test_a_parallel_state_is_done_when_every_region_is():
    """
    Rule: W3C SCXML 3.4, Appendix D isInFinalState. A <parallel> MUST be done when every region
      is in a final state; a region with no child states is never in one.
    Given: parallel p with regions l and r (each l1 -> final l2 on l, r1 -> r2 on r), and a
      second chart that also has an atomic region plain; done.state.p goes to z.
    When: l is sent, and then r, in each.
    Then: the first is not in z after l and is in z after r; the second is in z after neither.
    Kind: standard
    Catches: an atomic region counted as done.
    """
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
    """
    Rule: src/statecharts/convenience.py: a plain function MUST be accepted as executable
      content, and the ops it returns MUST be applied.
    Given: state a with n = 1, whose on_entry is a function returning ops.assign("n", n + 1).
    When: the session starts.
    Then: n is 2.
    Kind: project
    Catches: plain functions ignored as content, or their returned ops dropped.
    """
    s = Session(statechart({}, state({"id": "a"}, data_model({"n": 1}), on_entry(lambda env, data: [ops.assign("n", data["n"] + 1)]))))
    assert s.data["n"] == 2


def test_assigning_replaces_a_whole_value_or_one_existing_part():
    """
    Rule: W3C SCXML 5.4. <assign> MUST replace a whole value, or one existing part (a list index
      or an object key, which may be new); a list index past the end MUST raise error.execution.
    Given: l = [1, 2], o = {k: 1}; error.execution goes to bad.
    When: the session starts with an <assign> to l, l[1], o.new or l[2] (one run each).
    Then: l = [9]; l = [1, 9]; o = {k: 1, new: 9}; and for l[2] the data is unchanged and
      the session is in bad.
    Kind: standard
    Catches: an index one past the end that appends, or a part write that replaces the whole.
    """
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
    """
    Rule: src/statecharts/convenience.py, choice: a choice state MUST take the first clause
      whose condition holds, and its last target when none holds.
    Given: choice c: n > 5 -> big, n > 2 -> middle, else small.
    When: sessions start with n = 9, 4 and 1.
    Then: they are in {big}, {middle} and {small}.
    Kind: project
    Catches: clauses tried in another order, or the fallback ignored.
    """
    def goes(n):
        return Session(statechart(
            {"initial": "c"}, choice({"id": "c"}, lambda e, d: n > 5, "big", lambda e, d: n > 2, "middle", "small"),
            *(state({"id": x}) for x in ("big", "middle", "small")))).configuration
    assert [goes(n) for n in (9, 4, 1)] == [{"big"}, {"middle"}, {"small"}]


def test_a_none_clause_is_the_fallback():
    """
    Rule: src/statecharts/convenience.py, choice: a clause with None as its condition MUST act
      as the unconditional fallback.
    Given: choice c: false -> x, None -> y.
    When: the session starts.
    Then: the configuration is {y}.
    Kind: project
    Catches: a None condition treated as false.
    """
    s = Session(statechart({"initial": "c"}, choice({"id": "c"}, lambda e, d: False, "x", None, "y"),
                           state({"id": "x"}), state({"id": "y"})))
    assert s.configuration == {"y"}


def test_a_session_changes_nothing_without_ops():
    """
    Rule: src/statecharts/data_model.py, LocalDataModel.transact: with no ops (None), the data
      MUST come back unchanged.
    Given: the data {a: 1}.
    When: transact runs with None.
    Then: it returns {a: 1}.
    Kind: project
    Catches: transact that fails or clears the data on None.
    """
    store = {"a": 1}
    assert LocalDataModel().transact(store, None) == {"a": 1}


def test_extra_data_is_added_to_an_event_and_keeps_the_rest():
    """
    Rule: src/statecharts/events.py, coerce_event: extra data MUST be merged into the event's
      data, and the event's other fields MUST be kept.
    Given: Event e with data {a: 1, b: 1}, sendid s, origin o, invokeid i; extra {b: 2}.
    When: coerce_event merges them.
    Then: the event is e with data {a: 1, b: 2}, sendid s, origin o and invokeid i.
    Kind: project
    Catches: merging that drops the event's ids or replaces its data.
    """
    e = coerce_event(Event("e", {"a": 1, "b": 1}, sendid="s", origin="o", invokeid="i"), {"b": 2})
    assert (e.name, e.data, e.sendid, e.origin, e.invokeid) == ("e", {"a": 1, "b": 2}, "s", "o", "i")


def test_transitions_know_what_they_lack():
    """
    Rule: src/statecharts/elements.py, Transition: is_eventless MUST be true when a transition
      has no event, and is_targetless when it has no target.
    Given: transitions with event and target, with target only, and with event only.
    When: their flags are read.
    Then: (False, False) for the first; is_eventless for the second; is_targetless for the
      third.
    Kind: project
    Catches: flags that read the wrong attribute.
    """
    both = transition({"event": "e", "target": "t"})
    assert (both.is_eventless, both.is_targetless) == (False, False)
    assert transition({"target": "t"}).is_eventless and transition({"event": "e"}).is_targetless


# ---------------------------------------------------------------- queues and timers

def test_a_queue_knows_whether_anything_waits():
    """
    Rule: src/statecharts/event_queue.py, MemoryEventQueue.empty: empty MUST be True with no
      pending event and False with one.
    Given: a MemoryEventQueue on a manual clock.
    When: empty is read, an event is sent with a delay of 5 ms, and empty is read again.
    Then: it is True, then False.
    Kind: project
    Catches: empty that always gives one value.
    """
    q = MemoryEventQueue(clock=ManualClock())
    assert q.empty is True
    q.send(Event("e"), delay=5)
    assert q.empty is False


def test_the_durable_runtime_says_when_to_wake_up():
    """
    Rule: src/statecharts/durable.py, DurableRuntime.next_due: next_due MUST give the due time of
      the earliest pending event, or None when none is pending.
    Given: a SQLite store at clock 100 s; state a sends later (3 s) and sooner (1 s) on entry.
    When: next_due is read before start, after start, and after 2 s and a tick.
    Then: None, then 101.0, then 103.0.
    Kind: project
    Catches: next_due that gives the latest time, or keeps a delivered event's time.
    """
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
    """
    Rule: src/statecharts/aio.py: an AsyncSession given env MUST use it.
    Given: an environment with a manual-clock queue; a chart where e goes to final z.
    When: an AsyncSession with that env gets e, and run() is awaited.
    Then: s.env is the same object, and the session has ended (e reached z).
    Kind: project
    Catches: AsyncSession building its own environment and ignoring env.
    """
    chart = make_chart(statechart({}, state({"id": "a"}, on("e", "z")), final({"id": "z"})))
    env = make_env(chart, event_queue=MemoryEventQueue(clock=ManualClock()))

    async def go():
        s = AsyncSession(chart, env=env)
        await s.send("e")
        await asyncio.wait_for(s.run(), 2)
        return s
    s = asyncio.run(go())
    assert s.env is env and not s.running


# ---------------------------------------------------------------- SCXML

def scxml(body, attrs=""):
    return f'<scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" {attrs}>{body}</scxml>'


def test_a_child_chart_is_found_next_to_its_parent():
    """
    Rule: W3C SCXML 6.4.1 (src); src/statecharts/invocations.py: an <invoke> src MUST be read as
      a path relative to the parent's _base_dir, with or without "file:", or as an absolute
      path.
    Given: kid.scxml in a temporary directory d (a chart that ends at once); _base_dir = d.
    When: sessions start with src "kid.scxml", "file:kid.scxml" and the absolute path.
    Then: each ends in {ok} (done.invoke.k arrived).
    Kind: standard
    Catches: src read relative to the working directory, or "file:" not understood.
    """
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "kid.scxml"), "w") as f:
            f.write(scxml('<final id="f"/>'))
        for src in ("kid.scxml", "file:kid.scxml", os.path.join(d, "kid.scxml")):
            s = Session(statechart({}, state({"id": "a"}, Invoke(src=src, id="k"), on("done.invoke.k", "ok"),
                                             on("error", "bad")), state({"id": "ok"}), state({"id": "bad"})),
                        extra={"_base_dir": d})
            assert s.configuration == {"ok"}, src


def test_donedata_is_dropped_from_states_that_cannot_have_it():
    """
    Rule: W3C SCXML 5.5. <donedata> MAY appear only in <final>; the loader MUST ignore it in a
      <state>, and MUST NOT read it as an invoke.
    Given: SCXML: <state id="a"> with a <donedata>.
    When: load_string loads it.
    Then: a has no invokes and no donedata.
    Kind: standard
    Catches: the loader keeping donedata on a state, or taking its <content> as an invoke.
    """
    root, _ = load_string(scxml('<state id="a"><donedata><content>1</content></donedata></state>'))
    (a,) = root.children
    assert (a.invokes, a.donedata) == ((), None)


def test_invoking_content_that_is_no_chart_is_an_error():
    """
    Rule: W3C SCXML 6.4.2: an <invoke> whose <content> is not a chart MUST NOT start, and MUST
      raise error.execution.
    Given: SCXML: state a invokes <content>text</content>; error.execution goes to b.
    When: the session starts.
    Then: the configuration is {b}.
    Kind: standard
    Catches: text content accepted as a child, or an exception that escapes.
    """
    root, _ = load_string(scxml('<state id="a"><invoke><content>text</content></invoke>'
                                '<transition event="error.execution" target="b"/></state><state id="b"/>'))
    assert Session(root).configuration == {"b"}


def test_a_document_chooses_its_first_state():
    """
    Rule: W3C SCXML 3.2. The <scxml> initial attribute MUST name the first state; without it,
      the first child in document order MUST be entered.
    Given: SCXML with states a and b, once with initial="b" and once without.
    When: each session starts.
    Then: the first is in {b}; the second is in {a}.
    Kind: standard
    Catches: the loader dropping the initial attribute of <scxml>.
    """
    body = '<state id="a"/><state id="b"/>'
    assert Session(load_string(scxml(body, 'initial="b"'))[0]).configuration == {"b"}
    assert Session(load_string(scxml(body))[0]).configuration == {"a"}


def test_documents_that_stop_early_are_the_parsers_error():
    """
    Rule: src/statecharts/scxml/loader.py: a document with no root element MUST raise the XML
      parser's ParseError, not another exception.
    Given: "", " ", a lone BOM, an XML declaration alone, and a comment alone.
    When: load_string parses each.
    Then: each raises xml.etree.ElementTree.ParseError.
    Kind: project
    Catches: a prolog scan (loader._reject_doctype) that fails or hangs on a document that
      ends inside the prolog, instead of leaving the error to the parser.
    """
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
    """
    Rule: src/statecharts/viz.py: to_mermaid output MUST stay byte for byte as recorded here,
      with history labeled, regions divided by "--", guards in brackets (a lambda is "guard"),
      and ε on eventless transitions.
    Given: a chart with compound a (a1, history h; go [is_ready] -> p; skip [lambda] -> end),
      parallel p (r1; r2 with x, y; an eventless transition to end), and final end.
    When: to_mermaid renders it.
    Then: the text equals the recorded diagram (which lists "end --> [*]" twice).
    Kind: project
    Catches: any change to the Mermaid output: labels, order, nesting, indentation.
    """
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
    """
    Rule: src/statecharts/viz.py: to_dot output MUST stay byte for byte as recorded here.
    Given: the same chart.
    When: to_dot renders it.
    Then: the text equals the recorded digraph.
    Kind: project
    Catches: any change to the DOT output: clusters, shapes, labels, order.
    """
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
