"""Chart construction DSL and the indexed :class:`Chart`.

The builder functions (:func:`statechart`, :func:`state`, :func:`parallel`,
:func:`final`, :func:`history`, :func:`transition`, ...) produce the frozen
:mod:`elements` tree.  :class:`Chart` walks that tree once to assign ids and
build the lookups the algorithm needs (id->node, parent map, document order).
"""
from __future__ import annotations

import dataclasses
from typing import Any, Dict, List, Optional, Tuple, Union

from .elements import (
    DataModel,
    Invoke,
    OnEntry,
    OnExit,
    StateNode,
    Transition,
    SCXML,
    STATE,
    PARALLEL,
    FINAL,
    HISTORY,
)

# ---------------------------------------------------------------------------
# Builder helpers
# ---------------------------------------------------------------------------


def _as_targets(target: Union[None, str, Tuple, List]) -> Tuple[str, ...]:
    if target is None:
        return ()
    if isinstance(target, (list, tuple)):
        return tuple(str(t) for t in target)
    return (str(target),)


def transition(opts: Optional[dict] = None, *content) -> Transition:
    opts = opts or {}
    return Transition(
        target=_as_targets(opts.get("target")),
        event=opts.get("event"),
        cond=opts.get("cond"),
        type=opts.get("type", "external"),
        content=tuple(content),
        id=opts.get("id"),
    )


def on_entry(*content) -> OnEntry:
    return OnEntry(tuple(content))


def on_exit(*content) -> OnExit:
    return OnExit(tuple(content))


def data_model(data: Optional[dict] = None, **kwargs) -> DataModel:
    merged = dict(data or {})
    merged.update(kwargs)
    return DataModel(merged)


class _Initial:
    """Marker for an explicit ``<initial>`` element: carries a transition."""

    __slots__ = ("transition",)

    def __init__(self, t: Transition):
        self.transition = t


def initial(target, *content) -> _Initial:
    return _Initial(transition({"target": target}, *content))


def _partition(children) -> dict:
    sub: List[StateNode] = []
    trans: List[Transition] = []
    slots: List[int] = []
    entries: List[OnEntry] = []
    exits: List[OnExit] = []
    invokes: List[Invoke] = []
    dm: Optional[DataModel] = None
    init: Optional[_Initial] = None
    for c in children:
        if isinstance(c, StateNode):
            sub.append(c)
        elif isinstance(c, Transition):
            trans.append(c)
            slots.append(len(sub))
        elif isinstance(c, OnEntry):
            entries.append(c)
        elif isinstance(c, OnExit):
            exits.append(c)
        elif isinstance(c, Invoke):
            invokes.append(c)
        elif isinstance(c, DataModel):
            dm = c
        elif isinstance(c, _Initial):
            init = c
        else:
            raise TypeError(f"Unexpected child element: {c!r}")
    return {
        "sub": tuple(sub),
        "trans": tuple(trans),
        "slots": tuple(slots),
        "entries": tuple(entries),
        "exits": tuple(exits),
        "invokes": tuple(invokes),
        "dm": dm,
        "init": init,
    }


def _initial_targets(opts: dict, part: dict) -> Tuple[Tuple[str, ...], Tuple]:
    """Resolve a compound state's initial targets + initial executable content."""
    if part["init"] is not None:
        t = part["init"].transition
        return t.target, t.content
    if opts.get("initial") is not None:
        return _as_targets(opts["initial"]), ()
    return (), ()


def state(opts: Optional[dict] = None, *children) -> StateNode:
    opts = opts or {}
    part = _partition(children)
    init_targets, init_content = _initial_targets(opts, part)
    return StateNode(
        id=opts.get("id"),
        kind=STATE,
        children=part["sub"],
        transitions=part["trans"],
        transition_slots=part["slots"],
        on_entry=part["entries"],
        on_exit=part["exits"],
        datamodel=part["dm"],
        initial=init_targets,
        initial_content=init_content,
        invokes=part["invokes"],
    )


def parallel(opts: Optional[dict] = None, *children) -> StateNode:
    opts = opts or {}
    part = _partition(children)
    return StateNode(
        id=opts.get("id"),
        kind=PARALLEL,
        children=part["sub"],
        transitions=part["trans"],
        transition_slots=part["slots"],
        on_entry=part["entries"],
        on_exit=part["exits"],
        datamodel=part["dm"],
        invokes=part["invokes"],
    )


def final(opts: Optional[dict] = None, *children) -> StateNode:
    opts = opts or {}
    part = _partition(children)
    return StateNode(
        id=opts.get("id"),
        kind=FINAL,
        on_entry=part["entries"],
        on_exit=part["exits"],
        donedata=opts.get("donedata"),
    )


def history(opts: Optional[dict] = None, *children) -> StateNode:
    opts = opts or {}
    part = _partition(children)
    default = part["trans"][0] if part["trans"] else None
    return StateNode(
        id=opts.get("id"),
        kind=HISTORY,
        history_type=opts.get("type", "shallow"),
        history_default=default,
    )


def invoke(opts: Optional[dict] = None) -> Invoke:
    """Build an ``<invoke>`` for the Python DSL.

    ``opts`` keys: ``content`` (a child statechart ``StateNode`` for inline invocation),
    ``src``/``srcexpr``, ``id``/``idlocation``, ``type``, ``autoforward`` (bool),
    ``namelist`` (names), ``params`` (``[(name, value_or_callable), ...]``), and
    ``finalize`` (executable-content tuple)."""
    opts = opts or {}
    return Invoke(
        type=opts.get("type"),
        type_expr=opts.get("typeexpr"),
        src=opts.get("src"),
        src_expr=opts.get("srcexpr"),
        id=opts.get("id"),
        id_location=opts.get("idlocation"),
        autoforward=bool(opts.get("autoforward", False)),
        namelist=tuple(opts.get("namelist", ())),
        params=tuple(opts.get("params", ())),
        content_chart=opts.get("content"),
        finalize=tuple(opts.get("finalize", ())),
    )


def statechart(opts: Optional[dict] = None, *children) -> StateNode:
    opts = opts or {}
    part = _partition(children)
    init_targets, init_content = _initial_targets(opts, part)
    return StateNode(
        id=opts.get("id", SCXML),
        kind=SCXML,
        children=part["sub"],
        transitions=part["trans"],
        transition_slots=part["slots"],
        datamodel=part["dm"],
        initial=init_targets,
        initial_content=init_content,
    )


# ---------------------------------------------------------------------------
# Indexed chart
# ---------------------------------------------------------------------------


class Chart:
    """An indexed, validated statechart ready for execution."""

    def __init__(self, root: StateNode):
        self.by_id: Dict[str, StateNode] = {}
        self.parent: Dict[str, Optional[str]] = {}
        self.doc_order: Dict[str, int] = {}
        # state id -> position of each of its transitions, on the same scale as doc_order
        self.transition_order: Dict[str, Tuple[int, ...]] = {}
        self._order = 0
        self.root = self._index(root, None, ["s"])
        # resolve default initial targets now that ids exist (updates by_id)
        self._resolve_defaults(self.root)
        # re-point root/children at the resolved nodes in by_id
        self.root = self.by_id[self.root.id]
        # fail fast on dangling references instead of a cryptic KeyError at run time
        self._validate()
        # The structure cannot change after this point (by_id and parent are written only above),
        # so the answers to structural questions are computed once here instead of on every event.
        self._child_ids: Dict[str, Tuple[str, ...]] = {
            sid: tuple(c.id for c in n.child_states) for sid, n in self.by_id.items()}
        self._atomic: Dict[str, bool] = {
            sid: not self._child_ids[sid] and n.kind != HISTORY for sid, n in self.by_id.items()}
        self._compound: Dict[str, bool] = {
            sid: n.kind in (STATE, SCXML) and bool(self._child_ids[sid]) for sid, n in self.by_id.items()}
        self._ancestors: Dict[str, Tuple[str, ...]] = {}
        for sid in self.by_id:
            out = []
            cur = self.parent[sid]
            while cur is not None:
                out.append(cur)
                cur = self.parent[cur]
            self._ancestors[sid] = tuple(out)

    # -- validation ---------------------------------------------------------
    def _validate(self) -> None:
        """Verify every transition/initial/history target resolves to a real state."""
        for sid, node in self.by_id.items():
            for t in node.transitions:
                for tid in t.target:
                    if tid not in self.by_id:
                        raise ValueError(
                            f"transition in state {sid!r} targets unknown state {tid!r}"
                        )
            for tid in node.initial:
                if tid not in self.by_id:
                    raise ValueError(
                        f"state {sid!r} has initial target {tid!r} which does not exist"
                    )
            if node.history_default is not None:
                for tid in node.history_default.target:
                    if tid not in self.by_id:
                        raise ValueError(
                            f"history state {sid!r} default transition targets "
                            f"unknown state {tid!r}"
                        )

    # -- indexing -----------------------------------------------------------
    def _index(self, node: StateNode, parent_id: Optional[str], path: List[str]) -> StateNode:
        nid = node.id
        if nid is None:
            nid = ".".join(path)
        if nid in self.by_id:
            raise ValueError(f"Duplicate state id: {nid!r}")
        # Assign document order in PRE-ORDER (parent before its children), matching
        # SCXML's "document order". Recurse into children afterward. Transitions are
        # numbered on the same scale, at the place among the children where they are written.
        order = self._next_position()
        new_children = []
        slots = list(node.transition_slots)
        slots += [0] * (len(node.transitions) - len(slots))
        positions = [0] * len(slots)
        for i in range(len(node.children) + 1):
            for k, slot in enumerate(slots):
                if slot == i:
                    positions[k] = self._next_position()
            if i < len(node.children):
                child = node.children[i]
                child_path = path + [child.id or f"{child.kind}{i}"]
                new_children.append(self._index(child, nid, child_path))
        node = dataclasses.replace(node, id=nid, children=tuple(new_children))
        self.by_id[nid] = node
        self.parent[nid] = parent_id
        self.doc_order[nid] = order
        self.transition_order[nid] = tuple(positions)
        return node

    def _next_position(self) -> int:
        self._order += 1
        return self._order - 1

    def _resolve_defaults(self, node: StateNode) -> None:
        # Re-point by_id entries to the (possibly) updated nodes after default fill.
        if node.kind in (STATE, SCXML) and node.child_states and not node.initial:
            first = node.child_states[0].id
            updated = dataclasses.replace(node, initial=(first,))
            self.by_id[node.id] = updated
            node = updated
        for child in node.children:
            self._resolve_defaults(child)

    # -- predicates / queries ----------------------------------------------
    def node(self, sid: str) -> StateNode:
        return self.by_id[sid]

    def is_atomic(self, sid: str) -> bool:
        return self._atomic[sid]

    def is_compound(self, sid: str) -> bool:
        return self._compound[sid]

    def is_parallel(self, sid: str) -> bool:
        return self.node(sid).kind == PARALLEL

    def is_final(self, sid: str) -> bool:
        return self.node(sid).kind == FINAL

    def is_history(self, sid: str) -> bool:
        return self.node(sid).kind == HISTORY

    def is_scxml(self, sid: str) -> bool:
        return self.node(sid).kind == SCXML

    def child_state_ids(self, sid: str) -> List[str]:
        return list(self._child_ids[sid])  # a new list: callers may change it

    def parent_id(self, sid: str) -> Optional[str]:
        return self.parent[sid]

    def proper_ancestors(self, sid: str, stop: Optional[str] = None) -> List[str]:
        """Ancestors of ``sid``, nearest first, excluding ``sid`` and ``stop``.

        If ``stop`` is None, includes all ancestors up to and including the root."""
        out: List[str] = []
        for cur in self._ancestors[sid]:
            if cur == stop:
                break
            out.append(cur)
        return out

    def is_descendant(self, sid: str, ancestor: str) -> bool:
        return ancestor in self._ancestors[sid]

    def in_document_order(self, ids) -> List[str]:
        return sorted(ids, key=lambda s: self.doc_order[s])

    def transition_position(self, sid: str, t: Transition) -> int:
        """Where transition ``t`` of state ``sid`` stands in document order."""
        # By identity: equal transitions can be written in several places.
        index = next(i for i, x in enumerate(self.node(sid).transitions) if x is t)
        return self.transition_order[sid][index]

    def in_exit_order(self, ids) -> List[str]:
        return sorted(ids, key=lambda s: self.doc_order[s], reverse=True)


def make_chart(root: StateNode) -> Chart:
    return Chart(root)
