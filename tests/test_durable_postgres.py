"""PostgresStore — durable backend with FOR UPDATE SKIP LOCKED lease delivery (#19).

These tests need a running Postgres. They **skip cleanly** when it is unavailable, so the
default zero-dependency suite (`python3 run_tests.py`) stays green on a machine without the
`postgres` extra or without a server:

* skipped if `psycopg` is not importable (the `postgres` extra isn't installed);
* skipped if no Postgres answers at `DATABASE_URL`
  (default `postgres://postgres:postgres@localhost:5432/statecharts_dev`; bring one up with
  `pgdev up`).

The module follows the repo's fixture-free style (self-contained `test_*` functions, no pytest
fixtures) so both `pytest` and the custom `run_tests.py` runner drive it. Skipping is an early
return: a no-op PASS under `run_tests.py`, a real `pytest.skip` under pytest. Each test runs in
its own throwaway schema, dropped in a `finally`.

Delivery here is **at-least-once** (lease/visibility-timeout), not SQLite's exactly-once, so the
SQLite dead-letter/poison tests do *not* transfer (ruling on #19). The delivery-semantics tests
below are Postgres-specific: disjoint multi-worker claims, crash-between-claim-and-persist
redelivery, lease-expiry re-claim, and the idempotency contract those imply.
"""
import json
import os
import threading
import time
import uuid

try:  # optional: pytest gives a real skip; run_tests.py runs without it
    import pytest
except ModuleNotFoundError:  # pragma: no cover
    pytest = None

try:  # optional: the 'postgres' extra
    import psycopg
except ModuleNotFoundError:  # pragma: no cover
    psycopg = None

from statecharts import (
    ChartRegistry, ManualClock, Script, statechart, state, final, on,
    data_model, send_after, handle, ops, transition,
)
from statecharts.durable import event_from_jsonable
from statecharts.events import coerce_event

DSN = os.environ.get(
    "DATABASE_URL", "postgres://postgres:postgres@localhost:5432/statecharts_dev"
)


def _pg_available() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=2) as c:
            c.execute("SELECT 1")
        return True
    except Exception:
        return False


# Evaluated once. Short-circuits so `psycopg is None` (system python, no extra) never touches it.
_PG_OK = psycopg is not None and _pg_available()

# Importing the PG module hard-requires psycopg, so only import it when the extra is present.
if psycopg is not None:
    from statecharts.durable_postgres import PostgresStore, PostgresRuntime


def _skip(reason: str):
    """Skip under pytest; a silent no-op (PASS) under the fixture-free run_tests.py runner.
    With ``REQUIRE_POSTGRES`` set (as in CI) a missing database is a failure instead."""
    if os.environ.get("REQUIRE_POSTGRES"):
        raise AssertionError(reason)
    if "PYTEST_CURRENT_TEST" in os.environ:  # pytest may be installed but not running
        pytest.skip(reason)


def _new_schema() -> str:
    return "t_" + uuid.uuid4().hex


def _drop(schema: str) -> None:
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def _decode(row):
    return event_from_jsonable(json.loads(row["event"]))


# --------------------------------------------------------------------------- charts
def flow_chart():
    # idle --begin--> waiting (1s timeout) --timeout--> done; cancel returns to idle
    return statechart({"initial": "idle"},
        state({"id": "idle"}, on("begin", "waiting")),
        state({"id": "waiting"},
            *send_after({"id": "to", "event": "timeout", "delay": 1000}),
            on("timeout", "done"),
            on("cancel", "idle"),
        ),
        final({"id": "done"}),
    )


def counter_chart():
    return statechart({"initial": "c"},
        state({"id": "c"}, handle("inc", lambda env, data: [ops.assign("n", data.get("n", 0) + 1)])),
    )


def loop_chart(sink):
    # A self-transition that runs a side-effecting Script every time "ping" is delivered.
    return statechart({"initial": "s"},
        state({"id": "s"},
            transition({"event": "ping", "target": "s"},
                       Script(lambda env, data: (sink.append(1), [])[1])),
        ),
    )


# ============================================================ core store-interface behaviours
# (the same behaviours test_durable.py's roundtrip / survives_restart / cancel_before_due
#  exercise for SQLite — only these transfer; delivery semantics do not.)

def test_pg_basic_roundtrip():
    """
    Rule: docs/guide/durability.md; #19: PostgresRuntime MUST start a session, store it, and deliver a queued event
      on tick.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); a fresh schema; the flow chart (idle, begin -> waiting).
    When: s1 starts, begin is enqueued, and tick runs.
    Then: s1 is in idle after start; tick delivers 1 event; s1 is in waiting.
    Kind: project
    Catches: a Postgres store that does not save the session or does not deliver queued events.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        reg = ChartRegistry().register("flow", flow_chart())
        rt = PostgresRuntime(store, reg)
        rt.start("flow", "s1")
        assert "idle" in rt.load("s1").configuration
        rt.enqueue("s1", "begin")
        assert rt.tick() == 1
        assert "waiting" in rt.load("s1").configuration
    finally:
        store.close()
        _drop(schema)


def test_pg_survives_restart():
    """
    Rule: docs/guide/durability.md; #19: a session and its pending timer MUST survive closing the store and opening
      it again.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); job in waiting with its 1 s timeout pending; the store is closed.
    When: a new store on the same schema opens at clock 2 s, and tick runs.
    Then: job is still in waiting before tick; tick delivers 1 event; job has ended in done.
    Kind: project
    Catches: state or timers kept only in memory.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    reg = ChartRegistry().register("flow", flow_chart())
    try:
        # --- process 1: start, begin -> waiting, schedule the 1s timeout, "crash" ---
        store1 = PostgresStore(DSN, clock=ManualClock(), schema=schema)
        rt1 = PostgresRuntime(store1, reg)
        rt1.start("flow", "job")
        rt1.enqueue("job", "begin")
        rt1.tick()
        assert "waiting" in rt1.load("job").configuration
        assert store1.next_due() is not None  # the 1s timeout is pending in the db
        store1.close()  # simulate shutdown with the timer still pending

        # --- process 2: reopen the SAME schema, 2s later; the timer is now due ---
        clock2 = ManualClock()
        clock2.advance(2.0)
        store2 = PostgresStore(DSN, clock=clock2, schema=schema)
        rt2 = PostgresRuntime(store2, reg)
        assert "waiting" in rt2.load("job").configuration  # state persisted across restart
        assert rt2.tick() == 1  # the delayed timeout (persisted) is delivered
        assert rt2.load("job").final_state == "done"
        assert not rt2.load("job").running
        store2.close()
    finally:
        _drop(schema)


def test_pg_cancel_before_due():
    """
    Rule: docs/guide/durability.md; src/statecharts/convenience.py, send_after: leaving the state MUST cancel its
      stored timer, so it is never delivered.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); s1 in waiting with its 1 s timeout pending.
    When: cancel is delivered, and then the clock advances 5 s and tick runs.
    Then: s1 is in idle; next_due is None; tick delivers 0 events; s1 is still in idle.
    Kind: project
    Catches: a <cancel> that does not delete the stored timer.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        reg = ChartRegistry().register("flow", flow_chart())
        rt = PostgresRuntime(store, reg)
        rt.start("flow", "s1")
        rt.enqueue("s1", "begin")
        rt.tick()  # -> waiting, timer scheduled
        rt.enqueue("s1", "cancel")
        rt.tick()  # cancel exits waiting -> idle, and cancels the timer
        assert "idle" in rt.load("s1").configuration
        assert store.next_due() is None  # timer was cancelled
        store.clock.advance(5.0)
        assert rt.tick() == 0  # nothing due
        assert "idle" in rt.load("s1").configuration
    finally:
        store.close()
        _drop(schema)


def test_pg_enqueue_cancel_next_due():
    """
    Rule: docs/guide/durability.md: next_due MUST give the due time of a pending timer, and None after it is
      cancelled by its send id.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); an empty store.
    When: go is enqueued for s at 5.0 with id t1, and then t1 is cancelled.
    Then: next_due is 5.0 after the enqueue and None after the cancel.
    Kind: project
    Catches: cancel that matches the wrong row, or next_due that reads cancelled rows.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        store.enqueue("s", coerce_event("go"), 5.0, "t1")
        assert store.next_due() == 5.0
        store.cancel("s", "t1")
        assert store.next_due() is None
    finally:
        store.close()
        _drop(schema)


def test_pg_datamodel_persists():
    """
    Rule: docs/guide/durability.md; #19: the data model MUST be stored with the session.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); counter session c1 with n = 0.
    When: inc is delivered twice, the store is closed, and a new store opens on the schema.
    Then: c1's n is 2.
    Kind: project
    Catches: data written in memory and lost on reopen.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    reg = ChartRegistry().register("counter", counter_chart())
    try:
        store1 = PostgresStore(DSN, clock=ManualClock(), schema=schema)
        rt1 = PostgresRuntime(store1, reg)
        rt1.start("counter", "c1", data={"n": 0})
        rt1.enqueue("c1", "inc"); rt1.tick()
        rt1.enqueue("c1", "inc"); rt1.tick()
        store1.close()
        # reopen the same schema and confirm the counter survived
        store2 = PostgresStore(DSN, clock=ManualClock(), schema=schema)
        rt2 = PostgresRuntime(store2, reg)
        assert rt2.load("c1").datamodel["n"] == 2
        store2.close()
    finally:
        _drop(schema)


# ============================================================ Postgres-specific delivery semantics

def test_pg_claim_two_workers_take_disjoint_rows():
    """
    Rule: docs/guide/durability.md, Operational shape; #19: two workers claiming at once MUST get different rows, and
      a claimed row MUST NOT be claimed again while its lease lasts.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); two due events for sessions s1 and s2; two stores (connections) a and b.
    When: a claims, b claims, and a claims again (lease 60 s).
    Then: a and b each get a row, with different ids; the third claim gets None.
    Kind: project
    Catches: a claim without FOR UPDATE SKIP LOCKED or without marking the row in flight.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    # Two 'ready' timers, two independent connections: each claim takes a distinct row, and a
    # third claim finds nothing — SKIP LOCKED + the in-flight flag give disjoint work.
    a = PostgresStore(DSN, schema=schema)
    b = PostgresStore(DSN, schema=schema)
    try:
        a.enqueue("s1", coerce_event("go"), 0.0)
        a.enqueue("s2", coerce_event("go"), 0.0)
        r1 = a.claim(1.0, lease=60.0)
        r2 = b.claim(1.0, lease=60.0)
        assert r1 is not None and r2 is not None
        assert r1["id"] != r2["id"]
        assert a.claim(1.0, lease=60.0) is None  # both rows are now in-flight
    finally:
        a.close(); b.close()
        _drop(schema)


def test_pg_concurrent_claims_are_disjoint():
    """
    Rule: docs/guide/durability.md, Operational shape; #19: under concurrent claims, every due row MUST be claimed
      exactly once.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); 30 due events for 30 sessions; 8 threads, each with its own connection.
    When: each thread claims until nothing is left.
    Then: 30 rows were claimed, all with different ids.
    Kind: project
    Catches: rows claimed twice or lost under contention.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    # N due timers, M worker threads each looping claim-until-empty: every row is claimed exactly
    # once across all workers (no double-claim, none lost). Exercises the real FOR UPDATE SKIP
    # LOCKED contention path, not just sequential claims.
    admin = PostgresStore(DSN, schema=schema)
    n = 30
    try:
        for i in range(n):
            admin.enqueue(f"s{i}", coerce_event("go"), 0.0)

        claimed: list[int] = []
        lock = threading.Lock()

        def worker():
            s = PostgresStore(DSN, schema=schema)  # psycopg connections aren't shared across threads
            got = []
            while True:
                row = s.claim(1000.0, lease=60.0)
                if row is None:
                    break
                got.append(row["id"])
            s.close()
            with lock:
                claimed.extend(got)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(claimed) == n           # every row claimed
        assert len(set(claimed)) == n      # none claimed twice
    finally:
        admin.close()
        _drop(schema)


def test_pg_lease_not_expired_is_not_reclaimed():
    """
    Rule: docs/guide/durability.md; #19: a row whose lease has not run out MUST NOT be claimed again.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); one due event, claimed at 10 s with a lease of 5 s.
    When: it is claimed again at 10 s.
    Then: the second claim gets None.
    Kind: project
    Catches: claims that ignore the in-flight state.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        store.enqueue("s", coerce_event("go"), 0.0)
        r1 = store.claim(10.0, lease=5.0)
        assert r1 is not None
        # A second claim at the same instant sees the row in-flight with a live lease -> nothing.
        assert store.claim(10.0, lease=5.0) is None
    finally:
        store.close()
        _drop(schema)


def test_pg_lease_expiry_allows_reclaim():
    """
    Rule: docs/guide/durability.md, at-least-once contract; #19: a row MUST be claimable again once its lease has run
      out, and not before.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); one event claimed at 10 s with a lease of 5 s.
    When: it is claimed at 12 s and at 16 s.
    Then: the claim at 12 s gets None; the one at 16 s gets the same row.
    Kind: project
    Catches: a lease measured wrongly (never expiring, or expiring at once).
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        store.enqueue("s", coerce_event("go"), 0.0)
        r1 = store.claim(10.0, lease=5.0)
        assert r1 is not None
        assert store.claim(12.0, lease=5.0) is None      # 12 - 5 = 7 < claimed_at(10): still leased
        r2 = store.claim(16.0, lease=5.0)                 # 16 - 5 = 11 >= claimed_at(10): expired
        assert r2 is not None and r2["id"] == r1["id"]    # the SAME row is re-claimed (at-least-once)
    finally:
        store.close()
        _drop(schema)


def test_pg_crash_between_claim_and_persist_redelivers():
    """
    Rule: docs/guide/durability.md, at-least-once contract: an event whose worker dies after claiming it MUST be
      delivered by another worker after the lease runs out.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); job in idle with begin queued; worker A claims it (lease 5 s) and stops.
    When: worker B ticks at once, and again after 6 s.
    Then: the first tick delivers 0 and job stays in idle; the second delivers 1 and job is in
      waiting.
    Kind: project
    Catches: events lost when a worker dies mid-delivery.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    # A worker claims 'begin' then CRASHES before delivering (never deletes the row). The event
    # is not lost: once the lease expires another worker re-claims and delivers it.
    reg = ChartRegistry().register("flow", flow_chart())
    clock = ManualClock()
    store = PostgresStore(DSN, clock=clock, schema=schema)
    try:
        rt = PostgresRuntime(store, reg)
        rt.start("flow", "job")
        rt.enqueue("job", "begin")

        row = store.claim(clock.now(), lease=5.0)   # worker A claims...
        assert row is not None
        assert "idle" in rt.load("job").configuration  # ...then dies before delivering

        assert rt.tick(lease=5.0) == 0                  # worker B: lease still live -> nothing yet
        assert "idle" in rt.load("job").configuration

        clock.advance(6.0)                              # lease expires
        assert rt.tick(lease=5.0) == 1                  # re-claimed and delivered (at-least-once)
        assert "waiting" in rt.load("job").configuration
    finally:
        store.close()
        _drop(schema)


def test_pg_at_least_once_can_duplicate_side_effects():
    """
    Rule: docs/guide/durability.md, at-least-once contract (claim SCP-C-015): an event redelivered after a lost lease
      MUST run its handler again; this test records that handlers have to be idempotent.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); a self-transition on ping that appends to sink; ping is claimed and delivered,
      and the worker stops before deleting the row.
    When: 6 s pass, the row is claimed again, delivered, and deleted.
    Then: the second claim gets the same row, and sink is [1, 1].
    Kind: project
    Catches: a change that silently makes delivery exactly-once, so the guide's contract no
      longer describes it.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    # The idempotency contract, made concrete: a redelivered event RE-RUNS its handler's side
    # effect. A worker delivers 'ping' (side effect runs once) but crashes before deleting the
    # timer; after the lease expires the event is redelivered and the side effect runs AGAIN.
    # Handlers must therefore be idempotent or externally deduplicated (SCP-C-015).
    sink: list[int] = []
    reg = ChartRegistry().register("loop", loop_chart(sink))
    clock = ManualClock()
    store = PostgresStore(DSN, clock=clock, schema=schema)
    try:
        rt = PostgresRuntime(store, reg)
        rt.start("loop", "s")
        rt.enqueue("s", "ping")

        row = store.claim(clock.now(), lease=5.0)
        rt._deliver("s", _decode(row))                  # side effect runs once...
        assert sink == [1]                              # ...WM saved, but worker crashes before delete

        clock.advance(6.0)                              # lease expires -> redelivery
        row2 = store.claim(clock.now(), lease=5.0)
        assert row2["id"] == row["id"]
        rt._deliver("s", _decode(row2))                 # side effect runs a SECOND time
        store.delete_timer(row2["id"])
        assert sink == [1, 1]                           # at-least-once duplicated the side effect
    finally:
        store.close()
        _drop(schema)


def test_default_clock_is_the_wall_clock():
    """
    Rule: docs/guide/durability.md, Clocks: a PostgresStore without a clock MUST use wall-clock time, which other
      machines share and which outlasts a reboot.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); a store opened without a clock.
    When: its clock is read.
    Then: it is within 5 s of time.time().
    Kind: project
    Catches: a default monotonic clock, whose due times mean nothing on another machine.
    """
    if not _PG_OK:
        return _skip("no postgres")
    schema = _new_schema()
    store = PostgresStore(DSN, schema=schema)
    try:
        assert abs(store.clock.now() - time.time()) < 5
    finally:
        store.close()
        _drop(schema)


# ================================================================ dead letters (#36)
# ``control`` tests pass with and without the cap; ``prove`` tests fail without it.

def _poison_chart():
    """``poison`` stores a value that can't be saved, so its delivery fails. (An exception in a
    handler would not do: the chart turns it into ``error.execution``.)"""
    return statechart({"initial": "s"},
                      state({"id": "s"}, handle("poison", lambda env, data: [ops.assign("x", object())]), on("ok", "t")),
                      state({"id": "t"}, on("ok", "s")))


def _with_store(test):
    """Run ``test(store, runtime, clock)`` in its own schema."""
    def run():
        if not _PG_OK:
            return _skip("Postgres unavailable")
        schema, clock = _new_schema(), ManualClock()
        store = PostgresStore(DSN, clock=clock, schema=schema)
        try:
            test(store, PostgresRuntime(store, ChartRegistry().register("c", _poison_chart())), clock)
        finally:
            store.close()
            _drop(schema)
    run.__name__, run.__doc__ = test.__name__, test.__doc__
    return run


def _ticks(rt, clock, n):
    for _ in range(n):
        rt.tick(lease=5.0)
        clock.advance(6.0)


def _timers(store):
    return store.conn.execute("SELECT attempts FROM timers ORDER BY id").fetchall()


@_with_store
def test_control_pg_a_failing_event_is_retried(store, rt, clock):
    """
    Rule: docs/guide/durability.md; #36: an event whose delivery fails MUST stay queued and be retried, up to 5
      attempts.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); session s with poison queued (it stores a value that cannot be saved).
    When: 4 ticks run, 6 s apart (lease 5 s).
    Then: one row is left, x was not stored, and the event can still be claimed.
    Kind: project
    Catches: a dead-letter cap that gives up too early (control arm).
    """
    rt.start("c", "s")
    rt.enqueue("s", "poison")
    _ticks(rt, clock, 4)
    assert len(_timers(store)) == 1 and rt.load("s").datamodel.get("x") is None
    assert store.claim(clock.now(), lease=5.0) is not None, "still deliverable after 4 attempts"


@_with_store
def test_prove_pg_a_failing_event_is_dead_after_exactly_five_attempts(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #36: an event MUST be moved to dead letters on its 5th failed attempt,
      with its error, and MUST NOT be claimed again.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); session s with poison queued.
    When: 4 ticks run, and then 1 more.
    Then: after 4 ticks its attempts are 4 and there are no dead letters; after 5 no row is
      left, and one dead letter for s has 5 attempts, "not JSON serializable" in its error and
      the event poison; a claim at 1e9 s gets None.
    Kind: regression
    Catches: a poison event retried forever, or dead-lettered at the wrong count.
    """
    rt.start("c", "s")
    rt.enqueue("s", "poison")
    _ticks(rt, clock, 4)
    assert [t["attempts"] for t in _timers(store)] == [4]
    assert store.dead_letters() == []
    _ticks(rt, clock, 1)
    assert _timers(store) == []
    (dead,) = store.dead_letters()
    assert (dead["session_id"], dead["attempts"]) == ("s", 5)
    assert "not JSON serializable" in dead["last_error"]
    assert _decode(dead).name == "poison"
    assert store.claim(1e9, lease=0.0) is None, "never claimed again"


@_with_store
def test_prove_pg_an_unreadable_event_is_dead_too(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #36: a row whose event cannot be decoded MUST be dead-lettered.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); a timer row for s whose event is "{not json".
    When: 6 ticks run.
    Then: the dead letters hold one event, "{not json".
    Kind: regression
    Catches: a decode error that escapes tick, so the row is retried forever.
    """
    rt.start("c", "s")
    store.conn.execute("INSERT INTO timers(session_id, due, event) VALUES('s', 0, '{not json')")
    _ticks(rt, clock, 6)
    assert [d["event"] for d in store.dead_letters()] == ["{not json"]


@_with_store
def test_prove_pg_a_slow_worker_does_not_touch_a_row_claimed_since(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #36: a worker whose lease ran out MUST NOT change a row that another
      worker has claimed since.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); ok queued for s; a slow worker claims it, its lease runs out, and another
      worker claims the same row.
    When: the slow worker bumps the attempts and dead-letters its row.
    Then: the row's attempts are 0, and there are no dead letters.
    Kind: regression
    Catches: updates matched by row id alone, not by the claim.
    """
    rt.start("c", "s")
    rt.enqueue("s", "ok")
    slow = store.claim(clock.now(), lease=5.0)
    clock.advance(6.0)
    assert store.claim(clock.now(), lease=5.0)["id"] == slow["id"]
    store.bump_attempts(slow)
    store.dead_letter(slow, "late")
    assert [t["attempts"] for t in _timers(store)] == [0]
    assert store.dead_letters() == []


@_with_store
def test_control_pg_a_failing_event_does_not_stop_other_sessions(store, rt, clock):
    """
    Rule: docs/guide/durability.md; #36: a failing event of one session MUST NOT stop other sessions' events.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); sessions bad (poison queued) and good (ok queued).
    When: one tick runs.
    Then: it delivers 1 event, and good is in t.
    Kind: project
    Catches: a failure that aborts the whole tick (control arm).
    """
    for s in ("bad", "good"):
        rt.start("c", s)
    rt.enqueue("bad", "poison")
    rt.enqueue("good", "ok")
    assert rt.tick(lease=5.0) == 1
    assert "t" in rt.load("good").configuration


# ================================================================ one session, many workers (#35)
# ``control`` tests pass with and without the fix; ``prove`` tests fail without it.

def _counting_chart():
    """Appends each event's number to ``seen``. Two deliveries at once lose an entry."""
    def add(env, data):
        time.sleep(0.002)  # give the other workers time to get in between
        return [ops.assign("seen", [*data["seen"], data["_event"]["data"]["i"]])]
    return statechart({"initial": "s"}, data_model({"seen": []}), state({"id": "s"}, handle("e", add)))


def _run_workers(schema, n, lease=60.0):
    """``n`` workers, each with its own connection, until no timer is left."""
    errors = []

    def work():
        store = PostgresStore(DSN, clock=ManualClock(1.0), schema=schema)
        try:
            rt = PostgresRuntime(store, ChartRegistry().register("c", _counting_chart()))
            stop = time.monotonic() + 30
            while store.conn.execute("SELECT 1 FROM timers LIMIT 1").fetchone():
                rt.tick(lease=lease)
                assert time.monotonic() < stop, "the workers are stuck"
        except BaseException as exc:  # a thread's error would go unnoticed
            errors.append(exc)
        finally:
            store.close()

    threads = [threading.Thread(target=work) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors


def _seen_by(workers, sessions=3, events=25):
    """What each session saw of its events 0..n, delivered by that many workers."""
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        rt = PostgresRuntime(store, ChartRegistry().register("c", _counting_chart()))
        for s in range(sessions):
            rt.start("c", f"s{s}")
        for i in range(events):
            for s in range(sessions):
                rt.enqueue(f"s{s}", coerce_event("e", {"i": i}))
        _run_workers(schema, workers)
        assert store.dead_letters() == []
        return [rt.load(f"s{s}").datamodel["seen"] for s in range(sessions)]
    finally:
        store.close()
        _drop(schema)


def test_control_pg_one_worker_keeps_every_sessions_order():
    """
    Rule: docs/guide/durability.md; #35: one worker MUST deliver each session's events in the order they were queued.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); 3 sessions, each with events 0 to 24, interleaved.
    When: one worker ticks until nothing is left.
    Then: each session saw [0, 1, ..., 24], with no dead letters.
    Kind: project
    Catches: a fix for many workers that breaks the order for one (control arm).
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    assert _seen_by(workers=1) == [list(range(25))] * 3


def test_prove_pg_many_workers_keep_every_sessions_order():
    """
    Rule: docs/guide/durability.md; fixed in #35: with many workers, each session's events MUST still be delivered one
      at a time, in order.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); the same 75 events; each delivery takes 2 ms.
    When: 6 workers, each with its own connection, tick until nothing is left.
    Then: each session saw [0, 1, ..., 24], with no dead letters.
    Kind: regression
    Catches: two events of one session delivered at once, which loses one update or reorders
      them.
    """
    if not _PG_OK:
        return _skip("Postgres unavailable")
    assert _seen_by(workers=6) == [list(range(25))] * 3


@_with_store
def test_control_pg_other_sessions_run_at_the_same_time(store, rt, clock):
    """
    Rule: docs/guide/durability.md; #35: events of different sessions MAY be claimed at the same time.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); one due event for a, one for b.
    When: two claims run without completing either.
    Then: they get a's and then b's.
    Kind: project
    Catches: a fix for #35 that serializes all sessions (control arm).
    """
    for s in ("a", "b"):
        store.enqueue(s, coerce_event("go"), 0.0)
    assert [store.claim(1.0)["session_id"] for _ in range(2)] == ["a", "b"]


@_with_store
def test_prove_pg_a_later_event_waits_for_the_one_being_delivered(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: while one event of a session is in flight, its other events MUST
      NOT be claimed.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); e1 and e2 due for s; e1 is claimed.
    When: a second claim runs; then e1 is deleted and a third claim runs.
    Then: the second claim gets None; the third gets e2.
    Kind: regression
    Catches: claims that skip a session's in-flight row and take its next one.
    """
    for name in ("e1", "e2"):
        store.enqueue("s", coerce_event(name), 0.0)
    first = store.claim(1.0, lease=5.0)
    assert _decode(first).name == "e1"
    assert store.claim(1.0, lease=5.0) is None, "e2 overtook e1"
    store.delete_timer(first["id"])
    assert _decode(store.claim(1.0, lease=5.0)).name == "e2"


@_with_store
def test_prove_pg_an_earlier_event_that_arrives_late_waits_too(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: an event queued while another of its session is in flight MUST wait,
      even if it is due earlier; when the lease runs out, the in-flight event goes first.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); running (due 5 s) claimed at 10 s; then late is queued, due at 1 s.
    When: a claim runs at 10 s; another at 16 s, then running is deleted, then one more.
    Then: None at 10 s; running again at 16 s; then late.
    Kind: regression
    Catches: ordering by due time alone, so late overtakes the event being delivered.
    """
    store.enqueue("s", coerce_event("running"), 5.0)
    running = store.claim(10.0, lease=5.0)
    store.enqueue("s", coerce_event("late"), 1.0)
    assert store.claim(10.0, lease=5.0) is None
    again = store.claim(16.0, lease=5.0)  # the worker died: its event goes first
    assert again["id"] == running["id"]
    store.delete_timer(again["id"])
    assert _decode(store.claim(16.0, lease=5.0)).name == "late"


@_with_store
def test_prove_pg_a_failing_event_holds_up_its_session_until_it_is_dead(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: a session's later events MUST wait while its failing event is being
      retried, and MUST go on once it is dead-lettered.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); session s with poison and then ok queued.
    When: 4 ticks run, and then 1 more.
    Then: s is still in s after 4 ticks; after 5 it is in t, with 1 dead letter.
    Kind: regression
    Catches: ok overtaking the failing event.
    """
    rt.start("c", "s")
    rt.enqueue("s", "poison")
    rt.enqueue("s", "ok")
    _ticks(rt, clock, 4)
    assert "s" in rt.load("s").configuration, "ok overtook the failing event"
    _ticks(rt, clock, 1)
    assert "t" in rt.load("s").configuration
    assert len(store.dead_letters()) == 1


@_with_store
def test_prove_pg_next_due_skips_events_that_have_to_wait(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: next_due MUST NOT give the time of an event that has to wait for
      an in-flight event of its session.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); e1 (due 0) and e2 (due 1) for s, e3 (due 7) for other.
    When: next_due is read; e1 is claimed and next_due read; e1 is deleted and next_due read.
    Then: 0.0; then 7.0; then 1.0.
    Kind: regression
    Catches: next_due that gives e2's time while it cannot be claimed, so a worker spins.
    """
    store.enqueue("s", coerce_event("e1"), 0.0)
    store.enqueue("s", coerce_event("e2"), 1.0)
    store.enqueue("other", coerce_event("e3"), 7.0)
    assert store.next_due() == 0.0
    claimed = store.claim(2.0)
    assert store.next_due() == 7.0
    store.delete_timer(claimed["id"])
    assert store.next_due() == 1.0


@_with_store
def test_prove_pg_the_database_refuses_a_second_delivery(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: the database MUST refuse a second in-flight row for one session, so
      two workers looking at the same moment cannot both deliver.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); e1 and e2 for s; e1 claimed.
    When: an UPDATE marks every row of s in flight.
    Then: Postgres raises UniqueViolation.
    Kind: regression
    Catches: the unique index on in-flight rows per session missing.
    """
    for name in ("e1", "e2"):
        store.enqueue("s", coerce_event(name), 0.0)
    store.claim(1.0)
    try:
        store.conn.execute("UPDATE timers SET status='in_flight', claimed_at=1")
    except psycopg.errors.UniqueViolation:
        return
    raise AssertionError("two events of one session are being delivered")


@_with_store
def test_prove_pg_a_store_from_before_is_upgraded(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: opening a store created before the fix MUST add the index, leaving
      at most one in-flight row per session and keeping every event.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); the index dropped; e1 and e2 for s, both marked in flight.
    When: a new PostgresStore opens the schema, and claims twice.
    Then: 2 rows remain, 1 of them in flight; the first claim gets e1, the second None.
    Kind: regression
    Catches: an upgrade that fails on the old data, or loses an event.
    """
    store.conn.execute("DROP INDEX IF EXISTS timers_one_per_session")
    for name in ("e1", "e2"):
        store.enqueue("s", coerce_event(name), 0.0)
    store.conn.execute("UPDATE timers SET status='in_flight', claimed_at=1")
    newer = PostgresStore(DSN, schema=store.schema)
    try:
        assert newer.conn.execute("SELECT COUNT(*) AS n FROM timers").fetchone()["n"] == 2
        assert newer.conn.execute("SELECT COUNT(*) AS n FROM timers WHERE status='in_flight'").fetchone()["n"] == 1
        assert _decode(newer.claim(100.0, lease=5.0)).name == "e1"
        assert newer.claim(100.0, lease=5.0) is None
    finally:
        newer.close()


@_with_store
def test_prove_pg_two_claims_at_the_same_moment(store, rt, clock):
    """
    Rule: docs/guide/durability.md; fixed in #35: a claim MUST wait for another worker's uncommitted claim on the
      same session, and then get nothing.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); worker A claims running inside an open transaction; late is queued for s (due
      1 s) by another connection.
    When: worker B claims while A's transaction is open, and A commits.
    Then: B is still waiting after 0.3 s; after the commit it gets None; 2 rows remain.
    Kind: regression
    Catches: a claim that does not see A's row as in flight, so both deliver.
    """
    store.enqueue("s", coerce_event("running"), 5.0)
    other = PostgresStore(DSN, clock=clock, schema=store.schema)
    admin = PostgresStore(DSN, clock=clock, schema=store.schema)
    got = []
    try:
        with store.conn.transaction():
            assert _decode(store.claim(10.0)).name == "running"
            admin.enqueue("s", coerce_event("late"), 1.0)
            b = threading.Thread(target=lambda: got.append(other.claim(10.0)))
            b.start()
            b.join(0.3)
            assert b.is_alive(), "B didn't wait for A"
        b.join(10)
        assert got == [None]
        assert len(_timers(store)) == 2
    finally:
        other.close()
        admin.close()


def _attempts_in_one_tick(delivery_takes: float) -> int:
    """Fail deliveries that take `delivery_takes` s, with a 10 s lease. How often does one
    tick try the event?"""
    if not _PG_OK:
        return _skip("Postgres unavailable")
    schema = _new_schema()
    store = PostgresStore(DSN, clock=ManualClock(), schema=schema)
    try:
        rt = PostgresRuntime(store, ChartRegistry().register("c", flow_chart()))
        rt.start("c", "s")
        rt.enqueue("s", "next")
        tries = []

        def slow_failure(sid, ev):
            tries.append(store.clock.now())
            store.clock.advance(delivery_takes)
            raise RuntimeError("down")

        rt._deliver = slow_failure
        rt.tick(lease=10.0)
        return len(tries)
    finally:
        store.close()
        _drop(schema)


def test_pg_quick_failure_waits_out_the_lease():
    """
    Rule: docs/guide/durability.md: a failed delivery MUST be retried only after the lease, so one tick tries an
      event once.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); a delivery that fails after 5 s, with a lease of 10 s.
    When: one tick runs.
    Then: the event was tried once (None without Postgres).
    Kind: project
    Catches: a fix for slow failures that changes quick ones (control arm).
    """
    n = _attempts_in_one_tick(5.0)
    assert n in (None, 1), n


def test_pg_lease_after_a_failure_counts_from_the_failure():
    """
    Rule: docs/guide/durability.md: the wait before a retry MUST count from the failure, so a failure that takes
      longer than the lease still waits a whole lease.
    Given: Postgres (skipped without it; an error with REQUIRE_POSTGRES); a delivery that fails after 25 s, with a lease of 10 s.
    When: one tick runs.
    Then: the event was tried once (None without Postgres).
    Kind: project
    Catches: a lease counted from the claim, so all 5 attempts happen in one tick and the event
      is dead-lettered at once.
    """
    n = _attempts_in_one_tick(25.0)
    assert n in (None, 1), n
