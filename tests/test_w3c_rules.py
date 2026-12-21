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
    """
    Rule: W3C SCXML 3.7, Appendix D enterStates. Entering a <final> child of a compound state
      MUST raise done.state for that state. It MUST NOT raise done.state for a compound
      grandparent (only a <parallel> grandparent whose regions are all done gets one).
    Given: outer > inner > final f, with transitions on done.state.inner and done.state.outer
      that each log their name.
    When: the session starts.
    Then: the log is "inner;".
    Kind: standard
    Catches: done.state raised for every ancestor of the final state.
    """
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
    """
    Rule: W3C SCXML Appendix D isInFinalState. A region of a <parallel> that is itself a
      <parallel> MUST count as done when all of its own regions are in final states.
    Given: parallel p with region a (ax, go -> final af) and region b, a parallel whose regions
      b1 and b2 start in final states; done.state.p logs "p".
    When: the session starts, and go is sent.
    Then: the log is empty after start and "p;" after go.
    Kind: standard
    Catches: isInFinalState that checks only compound regions, so p is never done.
    """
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
    """
    Rule: W3C SCXML Appendix D isInFinalState. A parallel region with one region not in a final
      state MUST NOT count as done.
    Given: the same chart, but b2 starts in b2x, which is not final.
    When: go is sent.
    Then: the log is empty.
    Kind: standard
    Catches: isInFinalState that counts a parallel as done when any region is (control arm of
      the test above).
    """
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
    """
    Rule: W3C SCXML 3.3, Appendix D addAncestorStatesToEnter. When the initial attribute of a
      state names a descendant deeper than a child, the processor MUST enter the states
      between them too.
    Given: p with initial x, where x is inside a.
    When: the session starts.
    Then: the configuration is {p, a, x}.
    Kind: standard
    Catches: an initial target entered without its ancestors.
    """
    s = start(
        """<state id="p" initial="x">
             <state id="a"><state id="x"/></state>
           </state>""",
        initial="p",
    )
    assert s.configuration == frozenset({"p", "a", "x"})


def test_the_default_of_a_history_may_target_a_state_deep_inside():
    """
    Rule: W3C SCXML 3.10, Appendix D. When a history state has no stored value, its default
      transition MUST be taken, and a deep target MUST be entered with its ancestors.
    Given: p with initial h, a deep history whose default targets x inside a; b is another
      child.
    When: the session starts.
    Then: the configuration is {p, a, x}.
    Kind: standard
    Catches: a history default entered without the ancestors of its target.
    """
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
    """
    Rule: W3C SCXML 3.6, Appendix D. The content of an <initial> transition MUST run when its
      state is entered by default, and MUST NOT run when a transition targets a child directly.
    Given: p, whose <initial> targets a and logs "initial"; children a and b. One session
      where direct targets b; one where default targets p.
    When: direct is sent to the first session; default to the second.
    Then: the first has an empty log and is in b; the second logs "initial;" and is in a.
    Kind: standard
    Catches: initial content run on every entry of p, or never.
    """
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
    """
    Rule: W3C SCXML 3.13, Appendix D selectEventlessTransitions. For each atomic state, the
      processor MUST stop at the first state, from the atomic state outward, that has an
      enabled transition, so a parent's transition is not taken as well.
    Given: p > a; a and p each have a targetless eventless transition with cond n == 0 that
      logs; a's also sets n = 1.
    When: the session starts.
    Then: the log is "a;".
    Kind: standard
    Catches: the search going on to ancestors after a match.
    """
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
    """
    Rule: W3C SCXML Appendix D. The enabled transitions form a set: a transition of a parallel
      state that both regions select MUST be taken once.
    Given: parallel p with regions r1 and r2, and its own targetless eventless transition with
      cond n == 0, which logs and adds 1 to n.
    When: the session starts.
    Then: the log is "p;" and n is 1.
    Kind: standard
    Catches: a list of enabled transitions with duplicates, so the content runs twice.
    """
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
    """
    Rule: W3C SCXML 4.7, 4.9. A <log> with a valid expr MUST NOT raise an error and MUST NOT
      stop the rest of its block.
    Given: state a whose onentry has <log label="x" expr="1 + 1"/>, then logs "after log";
      error.execution logs "error".
    When: the session starts.
    Then: the log is "after log;".
    Kind: standard
    Catches: <log> that raises error.execution, or ends the block.
    """
    s = start(
        f"""<state id="a">
              <onentry><log label="x" expr="1 + 1"/>{note("after log")}</onentry>
              <transition event="error.execution">{note("error")}</transition>
            </state>""",
        initial="a",
    )
    assert log(s) == "after log;"


def test_a_send_to_the_parent_of_a_session_without_one_is_error_communication():
    """
    Rule: W3C SCXML 6.2.4, Appendix C.1. A <send> to a target session that does not exist MUST
      raise error.communication, and MUST NOT stop the rest of the block (behavior register
      row 3).
    Given: a top-level session (no parent) whose state a sends hello to #_parent, then logs
      "sent"; error.communication logs "error", and hello logs "hello".
    When: the session starts.
    Then: the log is "sent;error;".
    Kind: standard
    Catches: the send delivered to the session itself, dropped without an error, or stopping
      the block.
    """
    s = start(
        f"""<state id="a">
              <onentry><send event="hello" target="#_parent"/>{note("sent")}</onentry>
              <transition event="error.communication">{note("error")}</transition>
              <transition event="hello">{note("hello")}</transition>
            </state>""",
        initial="a",
    )
    assert log(s) == "sent;error;"
