"""Rules of the W3C SCXML recommendation that no other test pinned down.

Each test states the rule it checks and where the recommendation says so. The charts are
SCXML with the ECMAScript data model, so the expected results come from the standard, not
from how this engine works. Mutation testing found each gap: with the bug that the test
names planted, the whole suite and every W3C test used to pass.
"""

from statecharts import Session
from statecharts.ecma import EcmaExecutionModel
from statecharts.event_queue import ManualClock, MemoryEventQueue
from statecharts.scxml.loader import load_string

HEAD = '<scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" datamodel="ecmascript"'


def start(body, initial=None, clock=None, data=""):
    """A session of an SCXML chart, with a data item ``log`` for its trace."""
    first = f' initial="{initial}"' if initial else ""
    xml = f'{HEAD}{first}><datamodel><data id="log" expr="\'\'"/>{data}</datamodel>{body}</scxml>'
    root, _ = load_string(xml)
    queue = MemoryEventQueue(clock=clock or ManualClock())
    return Session(root, execution_model=EcmaExecutionModel(), event_queue=queue)


def note(text):
    return f"<assign location=\"log\" expr=\"log + '{text};'\"/>"


def log(s):
    return s.data["log"]


# ---- done.state events (W3C 3.7, Appendix D enterStates) -----------------------------

def test_done_state_reaches_only_the_parent_of_a_final_state():
    # A <final> child makes its parent done. The grandparent is done only if it is a
    # <parallel> whose regions are all done; a compound grandparent is not.
    s = start(
        f"""<state id="outer" initial="inner">
              <state id="inner" initial="f"><final id="f"/></state>
              <transition event="done.state.inner">{note("inner")}</transition>
              <transition event="done.state.outer">{note("outer")}</transition>
            </state>""",
        initial="outer",
    )
    assert log(s) == "inner;"


def test_a_region_that_is_a_parallel_counts_as_done_when_all_its_regions_are():
    # Entering af makes its grandparent p check every region with isInFinalState, which for
    # a <parallel> region b means all of b's regions are in a final state.
    s = start(
        f"""<parallel id="p">
              <state id="a" initial="ax">
                <state id="ax"><transition event="go" target="af"/></state>
                <final id="af"/>
              </state>
              <parallel id="b">
                <state id="b1" initial="b1f"><final id="b1f"/></state>
                <state id="b2" initial="b2f"><final id="b2f"/></state>
              </parallel>
              <transition event="done.state.p">{note("p")}</transition>
            </parallel>""",
        initial="p",
    )
    assert log(s) == ""
    s.send("go")
    assert log(s) == "p;"


def test_a_parallel_region_not_yet_done_keeps_its_parent_from_being_done():
    s = start(
        f"""<parallel id="p">
              <state id="a" initial="ax">
                <state id="ax"><transition event="go" target="af"/></state>
                <final id="af"/>
              </state>
              <parallel id="b">
                <state id="b1" initial="b1f"><final id="b1f"/></state>
                <state id="b2" initial="b2x"><state id="b2x"/></state>
              </parallel>
              <transition event="done.state.p">{note("p")}</transition>
            </parallel>""",
        initial="p",
    )
    s.send("go")
    assert log(s) == ""


# ---- Entering states (W3C 3.3, 3.6, Appendix D addDescendantStatesToEnter) ------------

def test_an_initial_state_deep_inside_enters_the_states_around_it():
    s = start(
        """<state id="p" initial="x">
             <state id="a"><state id="x"/></state>
           </state>""",
        initial="p",
    )
    assert s.configuration == frozenset({"p", "a", "x"})


def test_the_default_of_a_history_may_target_a_state_deep_inside():
    s = start(
        """<state id="p" initial="h">
             <history id="h" type="deep"><transition target="x"/></history>
             <state id="a"><state id="x"/></state>
             <state id="b"/>
           </state>""",
        initial="p",
    )
    assert s.configuration == frozenset({"p", "a", "x"})


def test_the_content_of_an_initial_transition_runs_only_when_the_state_is_entered_by_default():
    s = start(
        f"""<state id="start">
              <transition event="direct" target="b"/>
              <transition event="default" target="p"/>
            </state>
            <state id="p">
              <initial><transition target="a">{note("initial")}</transition></initial>
              <state id="a"/><state id="b"/>
            </state>""",
        initial="start",
    )
    s.send("direct")
    assert (log(s), s.in_state("b")) == ("", True)
    s = start(
        f"""<state id="start"><transition event="default" target="p"/></state>
            <state id="p">
              <initial><transition target="a">{note("initial")}</transition></initial>
              <state id="a"/><state id="b"/>
            </state>""",
        initial="start",
    )
    s.send("default")
    assert (log(s), s.in_state("a")) == ("initial;", True)


# ---- Selecting eventless transitions (W3C 3.13, Appendix D selectEventlessTransitions) --

def test_each_atomic_state_selects_at_most_one_eventless_transition():
    # The search stops at the first state, from the atomic one outward, that has an enabled
    # transition, so the parent's transition is not taken as well.
    s = start(
        f"""<state id="p">
              <state id="a"><transition cond="n == 0">{note("a")}<assign location="n" expr="1"/></transition></state>
              <transition cond="n == 0">{note("p")}</transition>
            </state>""",
        initial="p",
        data='<data id="n" expr="0"/>',
    )
    assert log(s) == "a;"


def test_one_transition_selected_by_two_regions_runs_once():
    # enabledTransitions is a set: a transition on the parallel state that both regions
    # select is taken once.
    s = start(
        f"""<parallel id="p">
              <state id="r1"/><state id="r2"/>
              <transition cond="n == 0">{note("p")}<assign location="n" expr="n + 1"/></transition>
            </parallel>""",
        initial="p",
        data='<data id="n" expr="0"/>',
    )
    assert (log(s), s.data["n"]) == ("p;", 1)


# ---- Executable content (W3C 4.7, 6.2.4, Appendix C.1) -----------------------------------------

def test_log_raises_no_error_and_the_block_goes_on():
    s = start(
        f"""<state id="a">
              <onentry><log label="x" expr="1 + 1"/>{note("after log")}</onentry>
              <transition event="error.execution">{note("error")}</transition>
            </state>""",
        initial="a",
    )
    assert log(s) == "after log;"


def test_a_send_to_the_parent_of_a_session_without_one_is_error_communication():
    # 6.2.4 and Appendix C.1: a target session that does not exist or cannot be reached gives
    # error.communication.
    s = start(
        f"""<state id="a">
              <onentry><send event="hello" target="#_parent"/>{note("sent")}</onentry>
              <transition event="error.communication">{note("error")}</transition>
              <transition event="hello">{note("hello")}</transition>
            </state>""",
        initial="a",
    )
    assert log(s) == "sent;error;"
