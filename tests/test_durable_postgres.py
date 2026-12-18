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
        assert "done" in rt2.load("job").configuration
        assert not rt2.load("job").running
        store2.close()
    finally:
        _drop(schema)


def test_pg_cancel_before_due():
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
    """Other machines read the due times, and they must outlast a reboot."""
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
    rt.start("c", "s")
    rt.enqueue("s", "poison")
    _ticks(rt, clock, 4)
    assert len(_timers(store)) == 1 and rt.load("s").datamodel.get("x") is None
    assert store.claim(clock.now(), lease=5.0) is not None, "still deliverable after 4 attempts"


@_with_store
def test_prove_pg_a_failing_event_is_dead_after_exactly_five_attempts(store, rt, clock):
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
    rt.start("c", "s")
    store.conn.execute("INSERT INTO timers(session_id, due, event) VALUES('s', 0, '{not json')")
    _ticks(rt, clock, 6)
    assert [d["event"] for d in store.dead_letters()] == ["{not json"]


@_with_store
def test_prove_pg_a_slow_worker_does_not_touch_a_row_claimed_since(store, rt, clock):
    """Its lease ran out, and another worker has the row now."""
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
    if not _PG_OK:
        return _skip("Postgres unavailable")
    assert _seen_by(workers=1) == [list(range(25))] * 3


def test_prove_pg_many_workers_keep_every_sessions_order():
    if not _PG_OK:
        return _skip("Postgres unavailable")
    assert _seen_by(workers=6) == [list(range(25))] * 3


@_with_store
def test_control_pg_other_sessions_run_at_the_same_time(store, rt, clock):
    for s in ("a", "b"):
        store.enqueue(s, coerce_event("go"), 0.0)
    assert [store.claim(1.0)["session_id"] for _ in range(2)] == ["a", "b"]


@_with_store
def test_prove_pg_a_later_event_waits_for_the_one_being_delivered(store, rt, clock):
    for name in ("e1", "e2"):
        store.enqueue("s", coerce_event(name), 0.0)
    first = store.claim(1.0, lease=5.0)
    assert _decode(first).name == "e1"
    assert store.claim(1.0, lease=5.0) is None, "e2 overtook e1"
    store.delete_timer(first["id"])
    assert _decode(store.claim(1.0, lease=5.0)).name == "e2"


@_with_store
def test_prove_pg_an_earlier_event_that_arrives_late_waits_too(store, rt, clock):
    """It is due before the one being delivered, but two at once would lose a change."""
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
    """A worker that sleeps until ``next_due`` would otherwise spin."""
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
    """The query alone can't prevent it: two workers may look at the same moment."""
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
    """There, two events of a session could be leased at once."""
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
    """Worker A has claimed "running" but not committed. "late" looks free to B, until A commits."""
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
    """Control: a failure that takes 5 s, within the 10 s lease, is tried once per tick."""
    n = _attempts_in_one_tick(5.0)
    assert n in (None, 1), n


def test_pg_lease_after_a_failure_counts_from_the_failure():
    """A failure that takes longer than the lease still waits a whole lease before the retry.
    Counting from the claim, all five attempts went in one tick and the event was given up."""
    n = _attempts_in_one_tick(25.0)
    assert n in (None, 1), n
