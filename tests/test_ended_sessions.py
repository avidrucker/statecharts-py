"""When a session ends, it leaves all its states (SCXML Appendix D, exitInterpreter), as
fulcrologic/statecharts does. Which top-level <final> ended it is kept in ``final_state``."""

from statecharts import Session
from statecharts.chart import final, state, statechart, transition
from statecharts.durable import wm_from_jsonable, wm_to_jsonable
from statecharts.ecma import EcmaExecutionModel
from statecharts.scxml.loader import load_string


def _chart():
    return statechart({"initial": "a"},
        state({"id": "a"}, transition({"event": "go", "target": "z"})),
        final({"id": "z"}),
    )


def test_control_a_running_session_is_in_its_states():
    """
    Rule: W3C SCXML Appendix D: a running session MUST be in its active states.
    Given: a chart with state a and top-level final z.
    When: the session starts.
    Then: the configuration is {a}.
    Kind: standard
    Catches: a change for ended sessions that also empties a running configuration (control
      arm).
    """
    s = Session(_chart())
    assert s.configuration == frozenset({"a"})


def test_an_ended_session_is_in_no_state():
    """
    Rule: W3C SCXML Appendix D exitInterpreter; docs/reference/behavior-register.md row 8. When
      a session ends, it MUST exit every active state, so its configuration is empty.
    Given: a session in a, where go targets the top-level final z.
    When: go is sent.
    Then: running is False, the configuration is empty, and in_state("z") is False.
    Kind: standard
    Catches: an ended session that keeps its final state (or any state) in its configuration.
    """
    s = Session(_chart()).send("go")
    assert not s.running
    assert s.configuration == frozenset()
    assert not s.in_state("z")


def test_a_running_session_has_no_final_state():
    """
    Rule: docs/open-questions.md, question 1: final_state MUST be None until a top-level
      <final> ends the session.
    Given: a session in a.
    When: final_state is read.
    Then: it is None.
    Kind: project
    Catches: final_state set before the session ends.
    """
    assert Session(_chart()).wm.final_state is None


def test_an_ended_session_names_the_final_state_that_ended_it():
    """
    Rule: docs/open-questions.md, question 1: when a top-level <final> ends the session,
      final_state MUST hold its id.
    Given: a session in a.
    When: go enters the top-level final z.
    Then: final_state is "z".
    Kind: project
    Catches: the id of the final state lost when the configuration is emptied.
    """
    s = Session(_chart()).send("go")
    assert s.wm.final_state == "z"


def test_a_final_inside_a_compound_state_does_not_end_the_session():
    """
    Rule: W3C SCXML 3.7. Only a top-level <final> MUST end the session; a final child of a
      compound state MUST NOT.
    Given: outer > a, and final inner_done in outer; go moves a to inner_done.
    When: go is sent.
    Then: the session is running, final_state is None, and inner_done is in the
      configuration.
    Kind: standard
    Catches: any <final> treated as the end of the session.
    """
    chart = statechart({"initial": "outer"},
        state({"id": "outer", "initial": "a"},
            state({"id": "a"}, transition({"event": "go", "target": "inner_done"})),
            final({"id": "inner_done"}),
        ),
    )
    s = Session(chart).send("go")
    assert s.running and s.wm.final_state is None and "inner_done" in s.configuration


def test_the_final_state_survives_storage():
    """
    Rule: docs/open-questions.md, question 1: storing and loading working memory MUST keep an
      empty configuration and final_state.
    Given: the working memory of a session that ended in z.
    When: it goes through wm_to_jsonable and wm_from_jsonable.
    Then: the configuration is empty and final_state is "z".
    Kind: project
    Catches: final_state not written by wm_to_jsonable or not read by wm_from_jsonable.
    """
    wm = Session(_chart()).send("go").wm
    back = wm_from_jsonable(wm_to_jsonable(wm))
    assert (back.configuration, back.final_state) == (frozenset(), "z")


def test_a_child_still_reports_its_done_data():
    """
    Rule: W3C SCXML 6.4, 5.5. When an invoked child ends in a final with <donedata>, the
      parent MUST receive done.invoke.<id> with that data, after the child's configuration
      has been emptied.
    Given: SCXML, ECMAScript data model: state p invokes kid, which ends at once in final end
      with donedata answer = 42; p goes to pass when _event.data.answer === 42, else to fail.
    When: the session starts.
    Then: final_state is "pass".
    Kind: standard
    Catches: done data looked up in the child's (now empty) configuration, so it is lost.
    """
    xml = """<scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" datamodel="ecmascript" initial="p">
      <state id="p">
        <invoke id="kid"><content><scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" datamodel="ecmascript">
          <final id="end"><donedata><param name="answer" expr="42"/></donedata></final>
        </scxml></content></invoke>
        <transition event="done.invoke.kid" cond="_event.data.answer === 42" target="pass"/>
        <transition event="done.invoke.kid" target="fail"/>
      </state>
      <final id="pass"/><final id="fail"/>
    </scxml>"""
    root, _ = load_string(xml)
    s = Session(root, execution_model=EcmaExecutionModel())
    assert s.wm.final_state == "pass"


def test_a_stopped_session_has_no_final_state():
    """
    Rule: docs/open-questions.md, question 1: final_state MUST name only a top-level <final>
      that ended the session; stopping a session from outside MUST leave it None.
    Given: a session in p > a (p is a top-level compound state, neither is final).
    When: stop_session is called.
    Then: running is False, the configuration is empty, final_state is None, and
      final_donedata is None.
    Kind: project
    Catches: final_state set for any state that exits last, such as p, when the session stops
      without reaching a top-level final.
    """
    from statecharts.algorithm import final_donedata, initialize, stop_session
    from statecharts.chart import make_chart
    from statecharts.environment import make_env

    env = make_env(make_chart(statechart({"initial": "p"},
        state({"id": "p", "initial": "a"}, state({"id": "a"})))))
    wm = stop_session(env, initialize(env))
    assert (wm.running, wm.configuration, wm.final_state, final_donedata(env, wm)) == (
        False, frozenset(), None, None)
