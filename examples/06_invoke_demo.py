"""<invoke>: a parent statechart runs a child statechart and reacts to its result.

The parent invokes an inline child "worker". The child reports back to the parent via
#_parent, then finishes — which delivers done.invoke.<id> to the parent, which moves to its
top-level final state "finished" and ends. An ended session is in no state (W3C SCXML, Appendix D,
exitInterpreter), so the example records each step it reaches. Run:

    python3 examples/06_invoke_demo.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from statecharts import (  # noqa: E402
    Session, statechart, state, final, on_entry, transition, invoke, Send, Script,
)


reached = []  # the steps the parent takes; its configuration is empty once it has ended


def log(msg, step=None):
    return Script(lambda env, data: print(f"  {msg}") or (step and reached.append(step)) or [])


# Child: tell the parent it started, then finish immediately.
worker = statechart({"initial": "work"},
    state({"id": "work"},
        on_entry(Send("childStarted", target="#_parent")),
        transition({"target": "done"})),   # eventless -> finishes at once
    final({"id": "done"}),
)

# Parent: invoke the worker and react to its signals.
parent = statechart({"initial": "running"},
    state({"id": "running"},
        invoke({"id": "w", "content": worker}),
        on_entry(log("parent: invoked child 'w'")),
        transition({"event": "childStarted"}, log("parent: received childStarted", "childStarted")),
        transition({"event": "done.invoke", "target": "finished"}),
    ),
    final({"id": "finished"}, on_entry(log("parent: reached finished", "finished"))),
)


def main():
    s = Session(parent)  # child runs, signals, finishes during startup
    print(f"  parent ended: running={s.running}, steps={reached}")
    assert not s.running and reached == ["childStarted", "finished"]


if __name__ == "__main__":
    main()
