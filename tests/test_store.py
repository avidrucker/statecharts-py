"""Normalized-store + actors/aliases (Fulcro-style app state) integration tests."""
from statecharts import (
    Session, statechart, state, on, handle, transition, Script,
    NormalizedDataModel, initial_store, resolve_actors, resolve_aliases, store,
)


def make_session():
    chart = statechart({"initial": "editing"},
        state({"id": "editing"},
            # write the form's name field through the alias
            handle("type", lambda env, data: [store.assoc_alias("form-name", "Bo")]),
            on("submit", "review"),
        ),
        state({"id": "review"},
            on("edit", "editing"),
        ),
    )
    data = initial_store(
        db={"person/id": {1: {"person/name": "", "person/age": 30}}},
        actors={"form": ("person/id", 1)},
        aliases={"form-name": ("form", "person/name"),
                 "form-age": ("form", "person/age")},
    )
    return Session(chart, data_model=NormalizedDataModel(), data=data)


def test_alias_resolves_in_view():
    # aliases appear as top-level keys in the expression view
    """
    Rule: src/statecharts/store.py: with NormalizedDataModel, each alias MUST appear in the data
      that expressions read, with the value of its actor's attribute.
    Given: entity ("t", 1) with a/x = 7, actor act bound to it, alias x = (act, a/x).
    When: go runs an expression that copies the data it reads.
    Then: x in that data is 7.
    Kind: project
    Catches: aliases left out of the data view, or resolved through the wrong actor or attribute.
    """
    captured = {}
    chart = statechart({"initial": "s"},
        state({"id": "s"}, handle("go", lambda env, data: captured.update(data) or [])),
    )
    s2 = Session(chart, data_model=NormalizedDataModel(),
                 data=initial_store(db={"t": {1: {"a/x": 7}}},
                                    actors={"act": ("t", 1)},
                                    aliases={"x": ("act", "a/x")}))
    s2.send("go")
    assert captured["x"] == 7


def test_assoc_alias_writes_through_to_db():
    """
    Rule: src/statecharts/store.py: assoc_alias MUST write the value to the attribute of the
      entity that the alias's actor is bound to.
    Given: person 1 with name "", actor form bound to person 1, alias form-name =
      (form, person/name); the session is in editing.
    When: type runs assoc_alias("form-name", "Bo").
    Then: db["person/id"][1]["person/name"] is "Bo".
    Kind: project
    Catches: an alias write that is dropped, or stored under the alias name instead.
    """
    s = make_session()
    s.send("type")
    # the write landed on the normalized entity
    assert s.wm.datamodel["db"]["person/id"][1]["person/name"] == "Bo"


def test_set_actor_repoints_alias():
    """
    Rule: src/statecharts/store.py: after set_actor binds an actor to another entity, writes
      through its aliases MUST go to the new entity and MUST NOT change the old one.
    Given: persons 1 ("one") and 2 ("two"); actor cur bound to person 1; alias cur-name.
    When: swap binds cur to person 2; then name writes "X" through cur-name.
    Then: person 2's name is "X"; person 1's name is still "one".
    Kind: project
    Catches: set_actor that does not rebind, or aliases resolved once and cached.
    """
    chart = statechart({"initial": "s"},
        state({"id": "s"},
            handle("swap", lambda env, data: [store.set_actor("cur", ("person/id", 2))]),
            handle("name", lambda env, data: [store.assoc_alias("cur-name", "X")]),
        ),
    )
    data = initial_store(
        db={"person/id": {1: {"person/name": "one"}, 2: {"person/name": "two"}}},
        actors={"cur": ("person/id", 1)},
        aliases={"cur-name": ("cur", "person/name")},
    )
    s = Session(chart, data_model=NormalizedDataModel(), data=data)
    s.send("swap")           # cur now -> person 2
    s.send("name")           # writes through the alias to person 2
    assert s.wm.datamodel["db"]["person/id"][2]["person/name"] == "X"
    assert s.wm.datamodel["db"]["person/id"][1]["person/name"] == "one"  # untouched


def test_resolve_actors_helper():
    """
    Rule: src/statecharts/store.py: resolve_actors MUST return each named actor's entity, and
      resolve_aliases each named alias's value.
    Given: person 1 {name "Ann", age 41}, actor form bound to it, alias form-name.
    When: go calls resolve_actors(data, "form") and resolve_aliases(data, "form-name").
    Then: they return {name "Ann", age 41} for form, and {"form-name": "Ann"}.
    Kind: project
    Catches: helpers that return the ident instead of the entity, or the wrong attribute.
    """
    captured = {}

    def grab(env, data):
        captured["form"] = resolve_actors(data, "form")["form"]
        captured["aliases"] = resolve_aliases(data, "form-name")
        return []

    chart = statechart({"initial": "s"}, state({"id": "s"}, handle("go", grab)))
    data = initial_store(
        db={"person/id": {1: {"person/name": "Ann", "person/age": 41}}},
        actors={"form": ("person/id", 1)},
        aliases={"form-name": ("form", "person/name")},
    )
    Session(chart, data_model=NormalizedDataModel(), data=data).send("go")
    assert captured["form"] == {"person/name": "Ann", "person/age": 41}
    assert captured["aliases"] == {"form-name": "Ann"}


def test_guard_reads_alias_value():
    """
    Rule: src/statecharts/store.py: a transition's cond MUST read an alias's current value.
    Given: person 1 with age 21, alias form-age; state gate takes check to adult when
      form-age >= 18, else to minor.
    When: check is sent.
    Then: the session is in adult.
    Kind: project
    Catches: conditions evaluated on data without the aliases.
    """
    chart = statechart({"initial": "gate"},
        state({"id": "gate"},
            transition({"event": "check",
                        "cond": lambda env, data: data["form-age"] >= 18,
                        "target": "adult"}),
            transition({"event": "check", "target": "minor"}),
        ),
        state({"id": "adult"}),
        state({"id": "minor"}),
    )
    data = initial_store(
        db={"person/id": {1: {"person/age": 21}}},
        actors={"p": ("person/id", 1)},
        aliases={"form-age": ("p", "person/age")},
    )
    s = Session(chart, data_model=NormalizedDataModel(), data=data)
    s.send("check")
    assert s.in_state("adult")
