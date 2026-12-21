"""What every durable store must do, as data that the other ports read too: ``fixtures/storage_scenarios.json``.
A failure names the store, the scenario and the step."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # run_tests.py doesn't

import test_durable_postgres as pg  # noqa: E402

from statecharts import ChartRegistry, DurableRuntime, ManualClock, SqliteStore, algorithm
from statecharts.durable import event_from_jsonable
from statecharts.ecma import EcmaExecutionModel
from statecharts.scxml import load_string

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "storage_scenarios.json")


def play(scenario, open_runtime, clock):
    charts = ChartRegistry().register("c", load_string(scenario["chart"])[0])
    for number, step in enumerate(scenario["steps"]):
        rt = open_runtime(charts)
        try:
            ((op, arg),) = step.items()
            where = f"{scenario['name']!r}, step {number} {step}"
            if op == "start":
                rt.start("c", arg)
            elif op in ("send", "queue"):
                rt.enqueue(*arg)
            elif op in ("sleep", "advance"):
                clock.advance(arg / 1000)
            elif op == "expect":
                for session, want in arg.items():
                    wm = rt.load(session)
                    got = {"states": sorted(wm.configuration), "running": wm.running,
                           "data": {k: wm.datamodel.get(k) for k in want.get("data", ())}}
                    for key, value in want.items():
                        assert got[key] == value, f"{where}: {got}"
            elif op == "dead":
                got = [[d["session_id"], event_from_jsonable(json.loads(d["event"])).name, d["attempts"]]
                       for d in rt.store.dead_letters()]
                assert got == arg, f"{where}: {got}"
            elif op == "next_due":
                got = rt.next_due()
                assert (None if got is None else round(got * 1000)) == arg, f"{where}: {got}"
            else:
                raise ValueError(where)
            if op in ("start", "send", "advance"):
                rt.tick()
        finally:
            rt.store.close()


def play_all(open_store, runtime):
    limit, algorithm.MAX_SETTLE_ITERATIONS = algorithm.MAX_SETTLE_ITERATIONS, 200
    try:
        with open(FILE, encoding="utf-8") as f:
            scenarios = json.load(f)["scenarios"]
        assert len(scenarios) >= 8
        for scenario in scenarios:
            clock = ManualClock()
            with open_store(clock) as store:
                play(scenario, lambda charts: runtime(store(), charts, execution_model=EcmaExecutionModel()), clock)
    finally:
        algorithm.MAX_SETTLE_ITERATIONS = limit


def test_sqlite_plays_every_scenario():
    """
    Rule: docs/guide/durability.md; tests/fixtures/storage_scenarios.json is the shared
      record of what every durable store MUST do (start, deliver, retry, dead-letter, timers,
      restarts). statecharts-rs and statecharts-sql read the same file.
    Given: each scenario in the file (at least 8), with a fresh SQLite database and a
      manual clock, and a new runtime opened for every step, as after a restart.
    When: the steps run: start, send, queue, advance the clock, then check.
    Then: every "expect" step finds its states, running flag and data; every "dead" step finds
      its dead letters with their attempt counts; every "next_due" step finds its time in ms.
    Kind: project
    Catches: a SQLite store that loses, repeats or reorders events across a restart, retries
      without backoff, or reports a wrong next due time.
    """
    class Sqlite(tempfile.TemporaryDirectory):
        def __init__(self, clock):
            super().__init__()
            self.clock = clock

        def __enter__(self):
            return lambda: SqliteStore(os.path.join(self.name, "db"), clock=self.clock)
    play_all(Sqlite, DurableRuntime)


def test_pg_plays_every_scenario():
    """
    Rule: docs/guide/durability.md; the Postgres store MUST pass the same scenarios as the
      SQLite store (tests/fixtures/storage_scenarios.json). Without Postgres the test is
      skipped, and with REQUIRE_POSTGRES set the skip is an error.
    Given: each scenario in the file, with a fresh Postgres schema and a manual clock, and a new
      runtime opened for every step.
    When: the steps run, as in test_sqlite_plays_every_scenario.
    Then: every check step finds what the file says.
    Kind: project
    Catches: a Postgres store whose behavior differs from the SQLite store's in any scenario.
    """
    if not pg._PG_OK:
        return pg._skip("Postgres unavailable")

    class Postgres:
        def __init__(self, clock):
            self.clock, self.schema = clock, pg._new_schema()

        def __enter__(self):
            return lambda: pg.PostgresStore(pg.DSN, clock=self.clock, schema=self.schema)

        def __exit__(self, *error):
            pg._drop(self.schema)
    play_all(Postgres, pg.PostgresRuntime)
