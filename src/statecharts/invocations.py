"""Synchronous, in-process ``<invoke>`` support.

A child statechart runs as its own session. Everything it sends goes through the *parent's*
event queue: events for ``#_parent`` (and the automatic ``done.invoke.<id>``) as events of the
parent, and the child's own events and timers with a ``route`` that leads back to the child. So
whatever drives the parent's queue drives the timers of children at any depth. Started after the
macrostep that enters the invoking state; cancelled when it is exited.

This is the synchronous analogue of the deferred async/distributed invocation model;
it does not spawn threads. Child sessions live in the parent's working memory.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any, Optional

from .chart import make_chart
from .elements import Invoke, StateNode
from .environment import Environment, make_env
from .events import Event

_SCXML_PROCESSOR = "http://www.w3.org/TR/scxml/#SCXMLEventProcessor"
_SCXML_TYPES = (
    None,
    "",
    "scxml",
    "http://www.w3.org/TR/scxml",
    "http://www.w3.org/TR/scxml/",
    _SCXML_PROCESSOR,
)


@dataclass
class Invocation:
    invokeid: str
    token: str  # unlike invokeid, never used again for another child
    state_id: str
    env: Environment
    wm: Any  # child WorkingMemory
    autoforward: bool = False
    finalize: tuple = ()
    done: bool = False


def _counter():
    n = 0
    while True:
        n += 1
        yield n


_ids = _counter()


class _ChildQueue:
    """The event queue of a child session: the parent's queue, seen from the child."""

    def __init__(self, parent_queue, token: str):
        self.parent_queue, self.token = parent_queue, token

    def _key(self, sendid):
        # Two sessions may use the same send id, and must not cancel each other's events.
        return None if sendid is None else f"{self.token}/{sendid}"

    def send(self, event: Event, *, delay: int = 0, sendid: Optional[str] = None) -> None:
        self.parent_queue.send(replace(event, route=(self.token, *event.route)), delay=delay, sendid=self._key(sendid))

    def cancel(self, sendid: str) -> None:
        self.parent_queue.cancel(self._key(sendid))

    def tick(self, now: Optional[float] = None) -> list:
        return []  # the events arrive through the parent


class _Nowhere:
    """Takes what a cancelled child sends to its parent, which must ignore it (W3C 6.4.3)."""

    def send(self, event: Event, *, delay: int = 0, sendid: Optional[str] = None) -> None:
        pass

    def cancel(self, sendid: str) -> None:
        pass


def _resolve_child_chart(run, inv: Invoke, src):
    """Resolve the invoke target to a child Chart (from inline content or ``src``)."""
    from .scxml import load_string  # local import to avoid a cycle

    if inv.content_chart is not None:
        return make_chart(inv.content_chart)
    if not src:
        return None
    if src.startswith("file:"):
        src = src[len("file:"):]
    base = run.env.extra.get("_base_dir", "")
    path = src if os.path.isabs(src) else os.path.join(base, src)
    with open(path, "r", encoding="utf-8") as fh:
        root, _meta = load_string(fh.read())
    return make_chart(root)


def start_invocation(run, state_id: str, inv: Invoke) -> Optional[Invocation]:
    """Start one invoke. Returns the live Invocation, or None if it finished
    immediately (its done.invoke / #_parent events are already routed)."""
    from .algorithm import _raise_error, initialize  # local import to avoid a cycle

    def evaluate(expr):
        return run.env.execution_model.run(run.env, run.data_view(), expr)

    # Evaluate every argument first: if one fails, nothing is started (W3C 6.4).
    try:
        invoke_type = inv.type if inv.type_expr is None else evaluate(inv.type_expr)
        src = inv.src if inv.src_expr is None else evaluate(inv.src_expr)
        # Child data from namelist/<param>, assigned over the child's own init. A
        # namelist must name locations in the *parent* data model.
        seed = {name: run.lookup(name) for name in inv.namelist}
        seed.update((name, evaluate(expr)) for name, expr in inv.params)
    except Exception:  # noqa: BLE001  (any argument error -> error.execution)
        _raise_error(run)
        return None
    if invoke_type not in _SCXML_TYPES:
        _raise_error(run)
        return None

    invokeid = inv.id
    if invokeid is None:
        invokeid = f"{state_id}.{next(_ids)}"
    if inv.id_location is not None:
        run.assign(inv.id_location, invokeid)

    try:
        child_chart = _resolve_child_chart(run, inv, src)
    except Exception:  # noqa: BLE001 (bad src / parse error)
        _raise_error(run, "error.communication")
        return None
    if child_chart is None:
        _raise_error(run)
        return None

    parent_queue = run.env.event_queue
    token = f"{invokeid}#{next(_ids)}"
    child_env = make_env(
        child_chart,
        data_model=run.env.data_model,
        execution_model=run.env.execution_model,
        event_queue=_ChildQueue(parent_queue, token),
    )
    child_env.extra.update(run.env.extra)
    child_env.extra["_parent_queue"] = parent_queue
    child_env.extra["_invokeid"] = invokeid
    child_env.extra["_sessionid"] = invokeid
    child_env.extra["_seed_data"] = seed

    child_wm = initialize(child_env)
    invc = Invocation(invokeid, token, state_id, child_env, child_wm, inv.autoforward, inv.finalize)
    _report_if_done(run, invc)
    # Always return the invocation (even if finished) so it is recorded against its
    # state and not restarted on the next macrostep; it is dropped when the state exits.
    return invc


def _report_if_done(run, invc: Invocation) -> None:
    """Emit ``done.invoke`` once the child has finished."""
    from .algorithm import final_donedata

    if invc.wm.running or invc.done:
        return
    invc.done = True
    run.env.event_queue.send(
        Event(f"done.invoke.{invc.invokeid}", final_donedata(invc.env, invc.wm),
              type="external", invokeid=invc.invokeid),
    )


def step_child(run, invc: Invocation, event: Event) -> None:
    """Deliver an event to a live child (autoforward / targeted send / its own queue)."""
    from .algorithm import process_event

    if invc.done or not invc.wm.running:
        return
    invc.wm = process_event(invc.env, invc.wm, event)
    _report_if_done(run, invc)


def deliver_routed(run, event: Event) -> None:
    """Pass on an event that came back from the queue for a child, or for a child of that child.
    It is dropped if that child has ended or was cancelled."""
    token, *rest = event.route
    for invc in run.invocations.values():
        if invc.token != token or invc.done:
            continue
        event = replace(event, route=tuple(rest))
        if not rest and event.origin == "#_parent":
            # a delayed child->parent send that came due while the child is alive
            run.env.event_queue.send(replace(event, origin=None))
        else:
            step_child(run, invc, event)
        return


def cancel_invocation(invc: Invocation) -> None:
    """Stop a child: it runs its exit actions and stops its own children. It does not report back."""
    from .algorithm import stop_session

    if invc.done or not invc.wm.running:
        return
    env = replace(invc.env, extra={**invc.env.extra, "_parent_queue": _Nowhere()})
    invc.wm = stop_session(env, invc.wm)
