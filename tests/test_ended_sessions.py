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
    s = Session(_chart())
    assert s.configuration == frozenset({"a"})


def test_an_ended_session_is_in_no_state():
    s = Session(_chart()).send("go")
    assert not s.running
    assert s.configuration == frozenset()
    assert not s.in_state("z")


def test_a_running_session_has_no_final_state():
    assert Session(_chart()).wm.final_state is None


def test_an_ended_session_names_the_final_state_that_ended_it():
    s = Session(_chart()).send("go")
    assert s.wm.final_state == "z"


def test_a_final_inside_a_compound_state_does_not_end_the_session():
    chart = statechart({"initial": "outer"},
        state({"id": "outer", "initial": "a"},
            state({"id": "a"}, transition({"event": "go", "target": "inner_done"})),
            final({"id": "inner_done"}),
        ),
    )
    s = Session(chart).send("go")
    assert s.running and s.wm.final_state is None and "inner_done" in s.configuration


def test_the_final_state_survives_storage():
    wm = Session(_chart()).send("go").wm
    back = wm_from_jsonable(wm_to_jsonable(wm))
    assert (back.configuration, back.final_state) == (frozenset(), "z")


def test_a_child_still_reports_its_done_data():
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
