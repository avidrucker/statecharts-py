"""Working memory: the serializable value that *is* a running session.

A step takes (env, working_memory, event) and returns a *new* working_memory.
Everything needed to resume a session lives here, so it can be persisted between
events (the durable-session story).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional, Dict, FrozenSet


@dataclass(frozen=True)
class WorkingMemory:
    configuration: FrozenSet[str] = frozenset()
    datamodel: dict = field(default_factory=dict)
    history_value: Dict[str, FrozenSet[str]] = field(default_factory=dict)
    running: bool = False
    initialized: bool = False
    # States whose <data> has already been applied. Persisted so a datamodel is applied at
    # most once (early binding: at document start; late binding: on first entry) and survives
    # across events — NOT reconstructed from the active configuration, which would re-apply
    # <data> to any state re-entered after being inactive (#38).
    dm_initialized: FrozenSet[str] = frozenset()
    # Active child invocations (invokeid -> Invocation). These also hold the child's environment,
    # which is not stored: ``durable.wm_to_jsonable`` leaves it out and the next step makes it again.
    invocations: dict = field(default_factory=dict)
    # The top-level <final> that ended the session, once it has ended that way. The configuration
    # is empty by then: SCXML's exitInterpreter leaves every state, as fulcrologic/statecharts
    # does. Not in that library; see docs/open-questions.md.
    final_state: Optional[str] = None

    def replace(self, **kw) -> "WorkingMemory":
        return replace(self, **kw)
