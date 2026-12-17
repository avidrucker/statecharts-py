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
    s, d = normalized(state({"id": "a"}, on_entry(Script(lambda env, data: [ops.assign("x", 5)]))))
    assert d["local"]["x"] == 5


def test_control_assign_to_an_undeclared_name_is_an_error():
    s, d = normalized(state({"id": "a"}, on_entry(Assign("nope", 5)), on("error.execution", "err")), state({"id": "err"}))
    assert s.in_state("err") and "nope" not in d["local"]


def test_prove_assign_foreach_namelist_and_id_locations_work():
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
    s, d = normalized(state({"id": "a"}, on_entry(Assign("name", "new")), on("error.execution", "err")), state({"id": "err"}))
    assert d["db"]["person"][1]["name"] == "new" and "name" not in d["local"]


def test_prove_the_store_holds_only_its_own_sections():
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
    _, _, new = one_step([assoc_alias("name", "new")])
    assert new["db"]["person"][1]["name"] == "new"


@each("op", [assoc_alias("name", "new"), assoc_ident(("person", 2), "name", "new"), assoc_ident(("pet", 1), "name", "new"),
                                ops.assign("x", 2), ops.delete("x"), set_actor("who", ("person", 2))])
def test_prove_a_step_leaves_the_old_memory_alone(op):
    before, old, new = one_step([op])
    assert old == before and new != before


def test_control_reading_an_existing_entity():
    st = people()
    assert NormalizedDataModel().as_data(st)["name"] == "old" and NormalizedDataModel().get(st, "name") == "old"


@each("read", [lambda m, st: m.as_data(st), lambda m, st: m.get(st, "nick", "default")])
def test_prove_reading_a_missing_entity_creates_nothing(read):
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
    assert assign_to("o")[1] == {"o": 5}


def test_control_an_undeclared_root_is_an_error():
    assert assign_to("nope.k")[2]


@each("location,want", [("o.k", {"k": 5, "l": [1, {"m": 2}]}), ("o.new", {"k": 1, "l": [1, {"m": 2}], "new": 5}),
    ("o['k']", {"k": 5, "l": [1, {"m": 2}]}), ("o.l[0]", {"k": 1, "l": [5, {"m": 2}]}), ("o.l[1].m", {"k": 1, "l": [1, {"m": 5}]})])
def test_prove_assign_changes_the_part_and_not_the_old_memory(location, want):
    old, new, _ = assign_to(location)
    assert new == {"o": want} and old == {"o": {"k": 1, "l": [1, {"m": 2}]}}


@each("location", ["o.k.x", "o.l[9]", "o.nope.x", "o[", "o..k"])
def test_prove_assign_to_an_impossible_place_is_an_error(location):
    _, new, err = assign_to(location)
    assert err and new == {"o": {"k": 1, "l": [1, {"m": 2}]}}
