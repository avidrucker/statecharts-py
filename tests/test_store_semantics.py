"""Assignments through the data model, and reads and steps that must not change older state (#45, SCP-C-065).

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
import copy

from statecharts import (
    Assign, Script, Send, Session, data_model, handle, initialize, make_chart, make_env, on, on_entry, ops,
    process_event, state, statechart,
)
from statecharts.elements import Foreach
from statecharts.store import NormalizedDataModel, assoc_alias, assoc_ident, initial_store, set_actor


def each(names, cases):
    """Run a test once for each case: pytest's parametrize, without needing pytest (RULES E1)."""
    names = names.split(",")

    def wrap(test):
        def run(**outer):
            for case in cases:
                args = dict(zip(names, case if len(names) > 1 else (case,)), **outer)
                try:
                    test(**args)
                except Exception as exc:
                    raise AssertionError(f"{args}: {exc!r}") from exc
        run.__name__, run.__doc__ = test.__name__, test.__doc__
        return run
    return wrap


def note_data(log, event):
    return handle(event, lambda env, data: log.append(data["_event"]["data"]))


def people():
    return initial_store(db={"person": {1: {"name": "old"}, 2: {"name": "other"}}}, actors={"who": ("person", 1), "new": ("person", 9)},
                         aliases={"name": ("who", "name"), "nick": ("new", "nick")}, local={"x": 1, "l": None})


def normalized(*children):
    s = Session(statechart({}, *children), data=people(), data_model=NormalizedDataModel())
    return s, s.data


def test_control_assign_op_on_the_normalized_store():
    """
    Rule: src/statecharts/store.py: with NormalizedDataModel, ops.assign of a plain name MUST
      set it in the local section of the store.
    Given: a normalized store with local x = 1; state a assigns x = 5 on entry by ops.assign.
    When: the session starts.
    Then: local x is 5.
    Kind: project
    Catches: a fix for #45 that breaks ops.assign on the normalized store (control arm).
    """
    s, d = normalized(state({"id": "a"}, on_entry(Script(lambda env, data: [ops.assign("x", 5)]))))
    assert d["local"]["x"] == 5


def test_control_assign_to_an_undeclared_name_is_an_error():
    """
    Rule: W3C SCXML 5.4. An <assign> to a location that is not declared MUST raise
      error.execution and MUST NOT create it.
    Given: a normalized store without nope; state a has <assign location="nope">, and
      error.execution targets err.
    When: the session starts.
    Then: the session is in err, and local has no nope.
    Kind: standard
    Catches: an <assign> that creates undeclared names (control arm for #45).
    """
    s, d = normalized(state({"id": "a"}, on_entry(Assign("nope", 5)), on("error.execution", "err")), state({"id": "err"}))
    assert s.in_state("err") and "nope" not in d["local"]


def test_prove_assign_foreach_namelist_and_id_locations_work():
    """
    Rule: W3C SCXML 5.4, 4.6, 6.2; fixed in #45. With NormalizedDataModel, <assign>,
      <foreach> item and index, <send> namelist and idlocation MUST read and write declared
      local names, without error.execution.
    Given: a normalized store with local x and l; state a assigns x = 5, loops over
      ["p", "q"] logging (i, it), and sends e with namelist (x) and idlocation l; e logs its
      data.
    When: the session starts.
    Then: the session is in a (no error); x is 5; the log is [(0, "p"), (1, "q"), {x: 5}];
      l is a string.
    Kind: standard
    Catches: these elements writing to the top of the store, where the normalized model
      rejects them as undeclared.
    """
    log = []
    s, d = normalized(state({"id": "a"}, on("error.execution", "err"), note_data(log, "e"),
        on_entry(Assign("x", 5),
                 Foreach(array=lambda env, data: ["p", "q"], item="it", index="i",
                         content=(Script(lambda env, data: log.append((data["i"], data["it"]))),)),
                 Send("e", namelist=("x",), id_location="l"))), state({"id": "err"}))
    assert s.in_state("a")
    assert d["local"]["x"] == 5 and log == [(0, "p"), (1, "q"), {"x": 5}]
    assert isinstance(d["local"]["l"], str)


def test_prove_assign_through_an_alias_reaches_the_entity():
    """
    Rule: src/statecharts/store.py; fixed in #45. An <assign> to an alias MUST write the
      aliased attribute of its entity, not a local name.
    Given: alias name = (who, name), with who bound to person 1 named "old".
    When: state a assigns name = "new" on entry.
    Then: person 1's name is "new", and local has no name.
    Kind: regression
    Catches: <assign> that writes the alias as a local name.
    """
    s, d = normalized(state({"id": "a"}, on_entry(Assign("name", "new")), on("error.execution", "err")), state({"id": "err"}))
    assert d["db"]["person"][1]["name"] == "new" and "name" not in d["local"]


def test_prove_the_store_holds_only_its_own_sections():
    """
    Rule: src/statecharts/store.py; fixed in #45. After a step, the store MUST hold only its
      sections db, actors, aliases and local; loop variables MUST NOT appear at its top.
    Given: a normalized store; state a runs a <foreach> with item it over [1].
    When: the session starts.
    Then: the keys of the store are {db, actors, aliases, local}.
    Kind: regression
    Catches: <foreach> writing its item at the top of the store.
    """
    s, d = normalized(state({"id": "a"}, on_entry(Foreach(array=lambda env, data: [1], item="it", content=()))))
    assert set(d) == {"db", "actors", "aliases", "local"}


def one_step(op_list):
    ch = make_chart(statechart({}, state({"id": "a"}, handle("e", lambda env, data: op_list))))
    env = make_env(ch, data_model=NormalizedDataModel())
    old = initialize(env, people())
    before = copy.deepcopy(old.datamodel)
    new = process_event(env, old, "e")
    return before, old.datamodel, new.datamodel


def test_control_a_step_returns_the_new_value():
    """
    Rule: src/statecharts/store.py: process_event MUST return working memory with the effect
      of the step's ops.
    Given: a normalized store, and a handler for e that runs assoc_alias("name", "new").
    When: process_event processes e.
    Then: in the new memory, person 1's name is "new".
    Kind: project
    Catches: a fix for #45 that drops the step's writes (control arm).
    """
    _, _, new = one_step([assoc_alias("name", "new")])
    assert new["db"]["person"][1]["name"] == "new"


@each("op", [assoc_alias("name", "new"), assoc_ident(("person", 2), "name", "new"), assoc_ident(("pet", 1), "name", "new"),
                                ops.assign("x", 2), ops.delete("x"), set_actor("who", ("person", 2))])
def test_prove_a_step_leaves_the_old_memory_alone(op):
    """
    Rule: #45 (claim SCP-C-065): process_event MUST NOT change the working memory it was given;
      the changes MUST appear only in the memory it returns.
    Given: a normalized store, and a handler for e with one op: assoc_alias, assoc_ident on an
      existing or a new entity, ops.assign, ops.delete, or set_actor (one run each).
    When: process_event processes e.
    Then: the old memory equals a deep copy taken before, and the new one differs from it.
    Kind: regression
    Catches: ops that change nested dicts of the old memory in place.
    """
    before, old, new = one_step([op])
    assert old == before and new != before


def test_control_reading_an_existing_entity():
    """
    Rule: src/statecharts/store.py: as_data and get MUST read an alias's value.
    Given: the store with alias name for person 1, named "old".
    When: as_data(store)["name"] and get(store, "name") are read.
    Then: both are "old".
    Kind: project
    Catches: a fix for #45 that breaks reads of existing entities (control arm).
    """
    st = people()
    assert NormalizedDataModel().as_data(st)["name"] == "old" and NormalizedDataModel().get(st, "name") == "old"


@each("read", [lambda m, st: m.as_data(st), lambda m, st: m.get(st, "nick", "default")])
def test_prove_reading_a_missing_entity_creates_nothing(read):
    """
    Rule: #45: reading the store MUST NOT change it, even when an alias points at an entity
      that does not exist.
    Given: alias nick for actor new, which is bound to person 9, who does not exist.
    When: as_data(store) is read, or get(store, "nick", "default") (one run each).
    Then: the store equals a deep copy taken before.
    Kind: regression
    Catches: reads that create the missing entity with setdefault.
    """
    st = people()
    before = copy.deepcopy(st)
    read(NormalizedDataModel(), st)
    assert st == before


def assign_to(location, value=5):
    ch = make_chart(statechart({}, data_model({"o": lambda env, data: {"k": 1, "l": [1, {"m": 2}]}}),
        state({"id": "a"}, on("go", "b")), state({"id": "b"}, on_entry(Assign(location, value)), on("error.execution", "err")), state({"id": "err"})))
    env = make_env(ch)
    old = initialize(env)
    new = process_event(env, old, "go")
    return old.datamodel, new.datamodel, "err" in new.configuration


def test_control_assign_to_a_whole_value():
    """
    Rule: W3C SCXML 5.4. An <assign> to a declared name MUST replace its whole value.
    Given: o = {k: 1, l: [1, {m: 2}]}; entering b assigns o = 5.
    When: go enters b.
    Then: the data is {o: 5}.
    Kind: standard
    Catches: a fix for #45 that breaks whole-value assignment (control arm).
    """
    assert assign_to("o")[1] == {"o": 5}


def test_control_an_undeclared_root_is_an_error():
    """
    Rule: W3C SCXML 5.4. An <assign> to a path under an undeclared name MUST raise
      error.execution.
    Given: the same chart, assigning to nope.k.
    When: go enters b.
    Then: the session is in err.
    Kind: standard
    Catches: a path assignment that creates its undeclared root (control arm).
    """
    assert assign_to("nope.k")[2]


@each("location,want", [("o.k", {"k": 5, "l": [1, {"m": 2}]}), ("o.new", {"k": 1, "l": [1, {"m": 2}], "new": 5}),
    ("o['k']", {"k": 5, "l": [1, {"m": 2}]}), ("o.l[0]", {"k": 1, "l": [5, {"m": 2}]}), ("o.l[1].m", {"k": 1, "l": [1, {"m": 5}]})])
def test_prove_assign_changes_the_part_and_not_the_old_memory(location, want):
    """
    Rule: W3C SCXML 5.4; fixed in #45. An <assign> to a path MUST change only that part of the
      value, and MUST NOT change the old working memory.
    Given: o = {k: 1, l: [1, {m: 2}]}; entering b assigns 5 to o.k, o.new, o['k'], o.l[0] or
      o.l[1].m (one run each).
    When: go enters b.
    Then: the new data has 5 at that place and the rest of o as before; the old data is
      unchanged.
    Kind: standard
    Catches: a path write that changes the old memory in place, or replaces the whole value.
    """
    old, new, _ = assign_to(location)
    assert new == {"o": want} and old == {"o": {"k": 1, "l": [1, {"m": 2}]}}


@each("location", ["o.k.x", "o.l[9]", "o.nope.x", "o[", "o..k"])
def test_prove_assign_to_an_impossible_place_is_an_error(location):
    """
    Rule: W3C SCXML 5.4; fixed in #45. An <assign> to a location that cannot be reached MUST
      raise error.execution and MUST NOT change the data.
    Given: the same o; the location is o.k.x, o.l[9], o.nope.x, o[ or o..k (one run each).
    When: go enters b.
    Then: the session is in err, and o is unchanged.
    Kind: standard
    Catches: an invalid path that raises a Python exception, or writes part of the way.
    """
    _, new, err = assign_to(location)
    assert err and new == {"o": {"k": 1, "l": [1, {"m": 2}]}}
