"""Durable SQLite-backed event queue + session store."""
import json
import logging
import os
import sqlite3
import tempfile

from statecharts import (
    ChartRegistry, DurableRuntime, SqliteStore, StoreError, ManualClock,
    statechart, state, final, on, on_entry, send_after,
)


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


def test_durable_basic_roundtrip():
    """
    Rule: src/statecharts/durable.py, module docstring: DurableRuntime MUST start a session, store it, and deliver a queued event on tick.
    Given: a SQLite store in memory; the flow chart (idle, begin -> waiting).
    When: s1 starts, begin is enqueued, and tick runs.
    Then: s1 is in idle after start, and in waiting after tick.
    Kind: project
    Catches: a store that does not save sessions or deliver queued events.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("flow", flow_chart())
    rt = DurableRuntime(store, reg)
    rt.start("flow", "s1")
    assert "idle" in rt.load("s1").configuration
    rt.enqueue("s1", "begin")
    rt.tick()
    assert "waiting" in rt.load("s1").configuration
    store.close()


def test_durable_survives_restart():
    """
    Rule: src/statecharts/durable.py, module docstring: a session and its pending timer MUST survive closing the store and opening the
      file again.
    Given: a SQLite file; job in waiting with its 1 s timeout pending; the store is closed.
    When: a new store opens the file at clock 2 s, and tick runs.
    Then: job is in waiting before tick; after it, job has ended in done.
    Kind: project
    Catches: state or timers kept only in memory.
    """
    path = tempfile.mktemp(suffix=".scdb")
    reg = ChartRegistry().register("flow", flow_chart())
    try:
        # --- process 1: start, begin -> waiting, schedule the 1s timeout, "crash" ---
        store1 = SqliteStore(path, clock=ManualClock())
        DurableRuntime(store1, reg).start("flow", "job")
        rt1 = DurableRuntime(store1, reg)
        rt1.enqueue("job", "begin")
        rt1.tick()
        assert "waiting" in rt1.load("job").configuration
        assert store1.next_due() is not None  # a timer is pending in the db
        store1.close()  # simulate shutdown with the timer still pending

        # --- process 2: reopen the SAME db file, 2s later; timer is now due ---
        clock2 = ManualClock()
        clock2.advance(2.0)
        store2 = SqliteStore(path, clock=clock2)
        rt2 = DurableRuntime(store2, reg)
        assert "waiting" in rt2.load("job").configuration  # state persisted across restart
        rt2.tick()  # the delayed timeout (persisted) is delivered
        assert not rt2.load("job").running  # done is the only top-level final
        store2.close()
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_durable_cancel_before_due():
    """
    Rule: src/statecharts/durable.py, module docstring; src/statecharts/convenience.py, send_after: leaving the state MUST delete its
      stored timer, so it is never delivered.
    Given: a SQLite store; s1 in waiting with its 1 s timeout pending.
    When: cancel is delivered; then the clock advances 5 s and tick runs.
    Then: s1 is in idle, next_due is None, and s1 is still in idle after the tick.
    Kind: project
    Catches: a <cancel> that leaves the stored timer.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("flow", flow_chart())
    rt = DurableRuntime(store, reg)
    rt.start("flow", "s1")
    rt.enqueue("s1", "begin")
    rt.tick()  # -> waiting, timer scheduled
    rt.enqueue("s1", "cancel")
    rt.tick()  # cancel exits waiting -> idle, and cancels the timer
    assert "idle" in rt.load("s1").configuration
    assert store.next_due() is None  # timer was cancelled
    store.clock.advance(5.0)
    rt.tick()  # nothing due
    assert "idle" in rt.load("s1").configuration
    store.close()


def test_durable_datamodel_persists():
    """
    Rule: src/statecharts/durable.py, module docstring: the data model MUST be stored with the session.
    Given: a SQLite file; counter session c1 with n = 0.
    When: inc is delivered twice, the store is closed, and a new store opens the file.
    Then: c1's n is 2.
    Kind: project
    Catches: data written in memory and lost on reopen.
    """
    from statecharts import handle, ops
    chart = statechart({"initial": "c"},
        state({"id": "c"}, handle("inc", lambda env, data: [ops.assign("n", data.get("n", 0) + 1)])),
    )
    path = tempfile.mktemp(suffix=".scdb")
    reg = ChartRegistry().register("counter", chart)
    try:
        store = SqliteStore(path, clock=ManualClock())
        rt = DurableRuntime(store, reg)
        rt.start("counter", "c1", data={"n": 0})
        rt.enqueue("c1", "inc"); rt.tick()
        rt.enqueue("c1", "inc"); rt.tick()
        store.close()
        # reopen and confirm the counter value survived
        store2 = SqliteStore(path, clock=ManualClock())
        rt2 = DurableRuntime(store2, reg)
        assert rt2.load("c1").datamodel["n"] == 2
        store2.close()
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_durable_datamodel_not_reapplied_after_reload():
    """
    Rule: W3C SCXML 5.3; fixed in #38 (claim SCP-C-061). Early-bound <data> MUST NOT be given its
      initial value again when its state is first entered after the session is reloaded.
    Given: a SQLite file; v = 1 declared in B; in A, setv has set v = 5; the store is closed.
    When: a new store opens the file, and go enters B.
    Then: v is 5.
    Kind: standard
    Catches: the set of initialized states not stored by wm_to_jsonable, so v resets to 1.
    """
    from statecharts import handle, ops
    from statecharts.chart import data_model
    chart = statechart({"initial": "A"},
        state({"id": "A"},
            handle("setv", lambda env, data: [ops.assign("v", 5)]),
            on("go", "B")),
        state({"id": "B"}, data_model({"v": 1}), on("back", "A")),
    )
    path = tempfile.mktemp(suffix=".scdb")
    reg = ChartRegistry().register("dm", chart)
    try:
        store = SqliteStore(path, clock=ManualClock())
        rt = DurableRuntime(store, reg)
        rt.start("dm", "s1")  # early binding: B's <data> applied now, v == 1
        rt.enqueue("s1", "setv"); rt.tick()
        assert rt.load("s1").datamodel["v"] == 5, "v set to 5 while B inactive, pre-reload"
        store.close()
        # reopen from disk: dm_initialized must have survived the persist/reload
        store2 = SqliteStore(path, clock=ManualClock())
        rt2 = DurableRuntime(store2, reg)
        rt2.enqueue("s1", "go"); rt2.tick()  # enter B for the first time after reload
        v = rt2.load("s1").datamodel["v"]
        assert v == 5, f"datamodel re-applied after reload: v was reset to {v!r}, expected 5"
        store2.close()
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_durable_crash_between_claim_and_persist_does_not_lose_event():
    """
    Rule: #21 (claim SCP-Q-001): claiming an event and saving its effect MUST be one transaction;
      a crash (a BaseException) between them MUST roll both back and MUST NOT count an attempt.
    Given: s1 in idle with begin queued; the first save_session raises KeyboardInterrupt.
    When: tick runs (the interrupt escapes), save_session is restored, and tick runs again.
    Then: after the crash s1 is in idle, the timer is still pending with 0 attempts; after the
      second tick s1 is in waiting.
    Kind: regression
    Catches: the claim committed before the save, so a crash loses the event.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("flow", flow_chart())
    rt = DurableRuntime(store, reg)
    rt.start("flow", "s1")
    rt.enqueue("s1", "begin")  # due now

    # Simulate a crash: persisting the new working memory dies the first time (a BaseException,
    # i.e. a genuine interrupt/crash — not an application-level delivery error), after the
    # timer has been claimed but before its effect is committed.
    real_save = store.save_session
    calls = {"n": 0}
    def flaky_save(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt("simulated crash before WM persisted")
        return real_save(*a, **k)
    store.save_session = flaky_save
    try:
        rt.tick()
    except KeyboardInterrupt:
        pass  # the "crash" propagated out of tick()

    # Atomic rollback: the claim (delete) AND the partial WM write were both undone.
    assert "idle" in rt.load("s1").configuration     # WM did not advance
    assert store.next_due() is not None              # the "begin" timer survived
    surviving = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("s1",)).fetchone()
    assert surviving["attempts"] == 0                 # a crash burns no attempt (not poison)

    # And the event is delivered exactly once on a clean retry (not lost, not doubled).
    store.save_session = real_save
    rt.tick()
    assert "waiting" in rt.load("s1").configuration, rt.load("s1").configuration
    store.close()


def test_durable_one_failing_event_does_not_revert_a_co_due_sibling():
    """
    Rule: #21 (claim SCP-C-008): each event MUST be delivered in its own transaction, so one
      failing delivery MUST NOT roll back another session's.
    Given: sessions good and poison, each with go queued (good's first); delivery to poison
      raises RuntimeError.
    When: one tick runs.
    Then: tick returns 1; good is in b; poison's event is still pending.
    Kind: regression
    Catches: one transaction for the whole tick, so the failure undoes good's delivery.
    """
    chart = statechart({"initial": "a"}, state({"id": "a"}, on("go", "b")), state({"id": "b"}))
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", chart)
    rt = DurableRuntime(store, reg)
    rt.start("c", "good")
    rt.start("c", "poison")
    rt.enqueue("good", "go")     # enqueued first -> claimed/delivered first
    rt.enqueue("poison", "go")

    real = rt._deliver
    def deliver(session_id, event):
        if session_id == "poison":
            raise RuntimeError("simulated delivery failure")
        return real(session_id, event)
    rt._deliver = deliver

    # A delivery error is caught per-event (not propagated), so one poison event can't
    # abort the tick — tick() returns normally (SCP-C-008: assert this directly rather than
    # via a now-unreachable `except RuntimeError`).
    delivered = rt.tick()

    # the innocent session committed its progress; it was NOT rolled back with the poison
    assert "b" in rt.load("good").configuration, rt.load("good").configuration
    assert delivered == 1, "exactly the healthy sibling was delivered"
    # the poison event is preserved (not lost), for retry / operator attention
    assert store.next_due() is not None
    store.close()


def _poison_chart():
    return statechart({"initial": "a"}, state({"id": "a"}, on("go", "b")), state({"id": "b"}))


def test_durable_poison_oldest_does_not_block_newer_event():
    """
    Rule: #24: a failing oldest event MUST NOT stop other sessions' events behind it.
    Given: sessions poison and good, each with go queued (poison's first); delivery to poison
      always raises.
    When: one tick runs.
    Then: good is in b.
    Kind: regression
    Catches: a queue that retries its oldest row and never reaches the others.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "poison")
    rt.start("c", "good")
    rt.enqueue("poison", "go")   # enqueued first -> OLDEST due
    rt.enqueue("good", "go")

    real = rt._deliver
    def deliver(session_id, event):
        if session_id == "poison":
            raise RuntimeError("poison")
        return real(session_id, event)
    rt._deliver = deliver

    rt.tick()  # must NOT wedge on the oldest (poison) event
    assert "b" in rt.load("good").configuration, rt.load("good").configuration
    store.close()


def test_durable_event_dead_lettered_after_cap():
    """
    Rule: #24 (claim SCP-C-001): an event that fails 5 times MUST be moved to dead_letters with
      its error, and removed from the queue.
    Given: s1 with go queued; delivery always raises "always fails".
    When: 5 ticks run, each after 10,000 s.
    Then: next_due is None; one dead letter for s1 has 5 attempts and "always fails" in its
      error.
    Kind: regression
    Catches: a poison event retried forever, or dropped without a trace.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("always fails"))

    for _ in range(5):
        store.clock.advance(10_000.0)  # clear any backoff so the timer is due again
        rt.tick()  # attempt 1..5; the 5th moves it to dead_letters

    assert store.next_due() is None, "timer should be gone from the live queue"
    dl = store.dead_letters()
    assert len(dl) == 1
    assert dl[0]["session_id"] == "s1"
    assert "always fails" in dl[0]["last_error"]
    assert dl[0]["attempts"] == 5
    store.close()


def test_durable_failed_delivery_is_backed_off_to_the_future():
    """
    Rule: #26 (claim SCP-C-001): after a failed delivery, its session MUST wait until a retry
      time in the future, and ticks at the same clock MUST NOT try it again.
    Given: s1 with go queued; delivery raises "down for now"; the clock is fixed at t0.
    When: one tick runs, and then 3 more at t0.
    Then: the event is still pending; nothing is due at t0; the session's retry_at is after
      t0; the event's attempts are 1, and there are no dead letters.
    Kind: regression
    Catches: a failed event that is due again at once, so one tick burns all 5 attempts.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down for now"))

    t0 = store.clock.now()
    rt.tick()  # one failed attempt at t0

    # The event is not lost, but it is gated: nothing is deliverable at the fixed clock, and
    # the session's retry_at was pushed into the future (the spaced retry window).
    assert store.next_due() is not None, "event must not be lost"
    assert store.peek_one_due(t0) is None, "the failed session is gated — not re-eligible at t0"
    retry_at = store.conn.execute(
        "SELECT retry_at FROM session_gates WHERE session_id=?", ("s1",)).fetchone()["retry_at"]
    assert retry_at > t0, "the session's retry gate must be set into the future"

    # A fixed-clock drain does NOT keep burning attempts — the session is gated.
    rt.tick(); rt.tick(); rt.tick()
    row = store.conn.execute("SELECT attempts FROM timers").fetchone()
    assert row is not None and row["attempts"] == 1, "no back-to-back attempt burn at fixed clock"
    assert store.dead_letters() == [], "one transient failure must not dead-letter"
    store.close()


def test_durable_corrupt_row_is_dead_lettered_not_wedged():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-002): a queued row whose event cannot be decoded MUST be
      dead-lettered, and the events behind it MUST still be delivered in the same tick.
    Given: a row for ghost whose event is "{ this is not valid json", queued first; good with
      go queued after it.
    When: one tick runs.
    Then: tick does not raise; good is in b; one dead letter for ghost; the queue is empty.
    Kind: project
    Catches: a decode error that escapes tick, which then fails on the same row every time.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    # Corrupt row goes in first -> it is the OLDEST due timer (lowest id, same due).
    store.conn.execute(
        "INSERT INTO timers(session_id, due, event, sendid) VALUES(?,?,?,?)",
        ("ghost", 0.0, "{ this is not valid json", None),
    )
    store.conn.commit()
    rt.start("c", "good")
    rt.enqueue("good", "go")  # healthy event, queued behind the corrupt row

    rt.tick()  # must NOT raise out of tick()

    assert "b" in rt.load("good").configuration, "healthy event delivered past the corrupt row"
    dl = store.dead_letters()
    assert len(dl) == 1 and dl[0]["session_id"] == "ghost", "corrupt row parked, not wedged"
    assert store.next_due() is None, "queue drained; nothing left blocking"
    store.close()


def test_durable_under_cap_failure_is_logged():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-007): every failed delivery attempt MUST log a warning that names the
      session, not only the last one.
    Given: s1 with go queued; delivery raises "transient blip"; a handler on the
      statecharts.durable logger.
    When: one tick runs (attempt 1 of 5).
    Then: a WARNING was logged, and its message contains "s1".
    Kind: project
    Catches: failures logged only when the event is dead-lettered.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("transient blip"))

    records = []
    handler = logging.Handler()
    handler.emit = records.append
    logger = logging.getLogger("statecharts.durable")
    logger.addHandler(handler)
    try:
        rt.tick()  # a single under-cap (attempt 1 of 5) failure
    finally:
        logger.removeHandler(handler)

    warnings = [r for r in records if r.levelno >= logging.WARNING]
    assert warnings, "an under-cap failed attempt must be logged"
    assert "s1" in warnings[0].getMessage(), "the log names the affected session"
    store.close()


def test_durable_baseexception_propagates_without_burning_an_attempt():
    """
    Rule: #21 (claims SCP-C-004, SCP-Q-001): a BaseException during delivery is a crash: it MUST
      escape tick, roll back, and MUST NOT count an attempt or dead-letter.
    Given: s1 with go queued; delivery raises KeyboardInterrupt.
    When: tick runs.
    Then: KeyboardInterrupt escapes; the event is pending with 0 attempts; no dead letters.
    Kind: regression
    Catches: BaseException caught as poison, so Ctrl-C counts toward the cap.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")

    def crash(sid, ev):
        raise KeyboardInterrupt("operator hit Ctrl-C mid-delivery")
    rt._deliver = crash

    raised = False
    try:
        rt.tick()
    except KeyboardInterrupt:
        raised = True
    assert raised, "a BaseException must propagate out of tick() (crash, not poison)"

    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("s1",)).fetchone()
    assert row is not None, "the event survived the crash (atomic rollback)"
    assert row["attempts"] == 0, "a crash must not burn a delivery attempt"
    assert store.dead_letters() == [], "a crash must never dead-letter"
    store.close()


def test_durable_store_error_retries_forever_never_dead_letters():
    """
    Rule: src/statecharts/durable.py, module docstring (claims SCP-C-013, SCP-C-023, SCP-C-034): a StoreError from the store itself is not
      the event's fault: tick MUST roll back and return, and MUST NOT count an attempt or
      dead-letter.
    Given: s1 with go queued; save_session raises StoreError for the first 3 calls.
    When: 3 ticks run, and then a 4th.
    Then: after each of the 3, the event is pending with 0 attempts and there are no dead
      letters; after the 4th, s1 is in b, with no dead letters.
    Kind: project
    Catches: store outages counted as poison, which dead-letters healthy events.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")

    real_save = store.save_session
    outage = {"n": 3}  # persistence unavailable for the first 3 ticks, then recovers
    def flaky_save(*a, **k):
        if outage["n"] > 0:
            outage["n"] -= 1
            raise StoreError("database is locked")  # what SqliteStore raises on infra failure
        return real_save(*a, **k)
    store.save_session = flaky_save

    for _ in range(3):
        rt.tick()  # must NOT raise (SCP-C-034) — a poller loop survives the outage
        row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("s1",)).fetchone()
        assert row is not None, "healthy event survives the outage"
        assert row["attempts"] == 0, "an infra error must not burn a delivery attempt"
        assert store.dead_letters() == [], "an infra error must never dead-letter a healthy event"

    rt.tick()  # DB recovered -> delivered normally
    assert "b" in rt.load("s1").configuration, rt.load("s1").configuration
    assert store.dead_letters() == []
    store.close()


def test_store_error_is_a_catchable_exception():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-038): StoreError MUST be a subclass of Exception, so `except Exception`
      catches it.
    Given: the StoreError class.
    When: its base classes are checked.
    Then: issubclass(StoreError, Exception) is True.
    Kind: project
    Catches: StoreError derived from BaseException, which kills pollers.
    """
    assert issubclass(StoreError, Exception)


def test_durable_commit_failure_does_not_wedge_or_overcount():
    """
    Rule: src/statecharts/durable.py, module docstring (claims SCP-C-037, SCP-C-039): when COMMIT fails, tick MUST leave the connection
      outside a transaction, and MUST NOT count the event as delivered.
    Given: s1 with go queued; the connection's next COMMIT raises OperationalError.
    When: tick runs twice.
    Then: the first returns 0; the second returns 1, s1 is in b, and there are no dead letters.
    Kind: project
    Catches: an open transaction left behind, so every later BEGIN fails.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")

    # sqlite3.Connection.commit is read-only, so wrap the connection to fail COMMIT once.
    fail = {"n": 1}
    class _FlakyConn:
        def __init__(self, real):
            self._real = real
        def commit(self):
            if fail["n"] > 0:
                fail["n"] -= 1
                raise sqlite3.OperationalError("disk I/O error at commit")
            return self._real.commit()
        def __getattr__(self, name):
            return getattr(self._real, name)
    store.conn = _FlakyConn(store.conn)

    n1 = rt.tick()   # COMMIT fails -> rolled back, not counted, connection left clean
    assert n1 == 0, "an un-committed event must not be counted as delivered"

    n2 = rt.tick()   # store recovered -> delivered exactly once (not permanently wedged)
    assert n2 == 1, "the event is redelivered after the store recovers (no wedge)"
    assert "b" in rt.load("s1").configuration, rt.load("s1").configuration
    assert store.dead_letters() == []
    store.close()


def test_durable_tick_inside_a_caller_transaction_keeps_its_writes():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-044): tick MUST NOT roll back a transaction that its caller holds.
    Given: s1 started; inside store.atomic(), go is enqueued.
    When: tick runs inside the same atomic().
    Then: s1 is in b, and the queue is empty.
    Kind: project
    Catches: tick's recovery rolling back any open transaction, including the caller's.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")

    with store.atomic():
        rt.enqueue("s1", "go")   # pending inside the caller's transaction
        rt.tick()                # recover() at entry must NOT roll this back

    assert "b" in rt.load("s1").configuration, rt.load("s1").configuration
    assert store.next_due() is None
    store.close()


def test_durable_enqueue_commit_failure_does_not_phantom_commit_a_later_write():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-045): when the COMMIT of a write fails, the write MUST be rolled back,
      so the next write does not commit it.
    Given: s1 started; the next COMMIT raises OperationalError.
    When: a-event is enqueued (StoreError), and then b-event.
    Then: the queue holds only b-event.
    Kind: project
    Catches: a failed insert left in an open transaction, committed with the next write.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")

    fail = {"n": 1}
    class _FlakyConn:
        def __init__(self, real):
            self._real = real
        def commit(self):
            if fail["n"] > 0:
                fail["n"] -= 1
                raise sqlite3.OperationalError("commit failed")
            return self._real.commit()
        def __getattr__(self, name):
            return getattr(self._real, name)
    store.conn = _FlakyConn(store.conn)

    try:
        rt.enqueue("s1", "a-event")   # its commit fails -> caller is told it failed
    except StoreError:
        pass
    rt.enqueue("s1", "b-event")       # commits normally; must NOT drag the failed A along

    names = [json.loads(r["event"])["name"]
             for r in store.conn.execute("SELECT event FROM timers ORDER BY id")]
    assert names == ["b-event"], f"the failed enqueue must not be phantom-committed; got {names}"
    store.close()


def test_durable_self_heals_after_a_commit_and_rollback_double_failure():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-041): when COMMIT and then ROLLBACK both fail, the next tick MUST clear
      the open transaction and deliver the event once.
    Given: s1 with go queued; the next COMMIT and the next ROLLBACK raise OperationalError.
    When: tick runs (the connection is left in a transaction), and tick runs again.
    Then: the second tick returns 1; s1 is in b; no dead letters.
    Kind: project
    Catches: a queue stuck on "cannot start a transaction within a transaction".
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")

    outage = {"commit": 1, "rollback": 1}
    class _FlakyConn:
        def __init__(self, real):
            self._real = real
        def commit(self):
            if outage["commit"] > 0:
                outage["commit"] -= 1
                raise sqlite3.OperationalError("commit failed")
            return self._real.commit()
        def rollback(self):
            if outage["rollback"] > 0:
                outage["rollback"] -= 1
                raise sqlite3.OperationalError("rollback failed")
            return self._real.rollback()
        def __getattr__(self, name):
            return getattr(self._real, name)
    store.conn = _FlakyConn(store.conn)

    rt.tick()  # commit fails, and the compensating rollback ALSO fails -> transaction left open
    assert store.conn.in_transaction, "precondition: connection was left mid-transaction"

    n = rt.tick()  # store healthy now: must self-heal (roll back the stale txn) and deliver
    assert n == 1, "the queue recovered after the double failure, not wedged"
    assert "b" in rt.load("s1").configuration, rt.load("s1").configuration
    assert store.dead_letters() == []
    store.close()


def test_durable_tick_does_not_let_a_store_error_escape_and_crash_a_poller():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-034): a StoreError raised while reading the queue MUST NOT escape tick.
    Given: s1 with go queued; peek_one_due raises StoreError.
    When: tick runs.
    Then: it returns 0, and there are no dead letters.
    Kind: project
    Catches: a store outage that kills the poller loop.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")

    def boom(*a, **k):
        raise StoreError("disk I/O error")
    store.peek_one_due = boom

    n = rt.tick()  # must return, not raise (not even a BaseException)
    assert n == 0
    assert store.dead_letters() == []
    store.close()


def test_store_exec_wraps_sqlite_error_as_store_error():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-030): SqliteStore MUST raise its own database errors as StoreError,
      with the sqlite3 error as the cause.
    Given: a SQLite store.
    When: _exec runs a query on a table that does not exist.
    Then: StoreError is raised, and its __cause__ is a sqlite3.Error.
    Kind: project
    Catches: bare sqlite3 errors, which tick cannot tell from a handler's.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    raised = None
    try:
        store._exec("SELECT * FROM no_such_table")
    except StoreError as exc:
        raised = exc
    assert raised is not None, "a store DB failure must surface as StoreError"
    assert isinstance(raised.__cause__, sqlite3.Error), "the original sqlite error is chained"
    store.close()


def test_durable_cascade_send_store_failure_follows_executable_content_semantics():
    """
    Rule: src/statecharts/durable.py, module docstring (claims SCP-C-030, SCP-C-035; a documented limit): a StoreError in a <send> during
      delivery MUST become error.execution, like any failing executable content: the event is
      delivered, the send is not scheduled, nothing is dead-lettered.
    Given: s1 in idle with begin queued; entering waiting schedules a timer; store.enqueue raises
      StoreError.
    When: one tick runs.
    Then: it returns 1; s1 is in waiting; there are no dead letters.
    Kind: project
    Catches: a failed cascade send that aborts or dead-letters the delivery.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("flow", flow_chart())
    rt = DurableRuntime(store, reg)
    rt.start("flow", "s1")
    rt.enqueue("s1", "begin")   # delivering this enters `waiting`, which cascades a <send>

    real_enqueue = store.enqueue
    def flaky_enqueue(*a, **k):
        raise StoreError("database is locked")
    store.enqueue = flaky_enqueue

    delivered = rt.tick()  # engine turns the failed cascade send into error.execution
    assert delivered == 1, "the event itself is still delivered"
    assert "waiting" in rt.load("s1").configuration, rt.load("s1").configuration
    assert store.dead_letters() == [], "a cascade-send failure is not dead-lettered"
    store.close()


def test_durable_handler_sqlite_error_is_poison_not_a_queue_wedge():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-019): an error raised by a handler is the event's fault, whatever its
      type: a sqlite3 error from a handler MUST count as a failed attempt, and MUST NOT stop
      other sessions.
    Given: poison and good, each with go queued (poison's first); delivery to poison raises
      sqlite3.OperationalError.
    When: one tick runs.
    Then: good is in b; poison's event has 1 attempt.
    Kind: project
    Catches: errors classed by type, so a handler's sqlite error is treated as an outage and
      blocks the queue.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "poison")
    rt.start("c", "good")
    rt.enqueue("poison", "go")   # enqueued first -> oldest due
    rt.enqueue("good", "go")

    real = rt._deliver
    def deliver(sid, ev):
        if sid == "poison":
            raise sqlite3.OperationalError("handler's own resource is locked")
        return real(sid, ev)
    rt._deliver = deliver

    rt.tick()  # must NOT wedge on the poison (handler-sqlite) event
    assert "b" in rt.load("good").configuration, rt.load("good").configuration
    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("poison",)).fetchone()
    assert row is not None and row["attempts"] == 1, "handler sqlite error is poison: backed off"
    store.close()


def test_durable_backoff_advances_due_even_at_far_future_epoch():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-024): even with BACKOFF_BASE_S = 0 and the clock at 1e12 s, a failed
      event MUST NOT be tried again in the same tick.
    Given: the clock at 1e12 s; backoff base 0; s1 with go queued; delivery always fails.
    When: one tick runs.
    Then: the event has 1 attempt, and there are no dead letters.
    Kind: project
    Catches: a minimum backoff of 1e-6 s, which rounds away at large timestamps.
    """
    store = SqliteStore(":memory:", clock=ManualClock(start=1e12))  # far-future epoch
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.BACKOFF_BASE_S = 0.0
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("always fails"))

    rt.tick()  # a single fixed-clock tick

    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("s1",)).fetchone()
    assert row is not None and row["attempts"] == 1, "one attempt per fixed-clock tick at any epoch"
    assert store.dead_letters() == [], "must not burn every attempt in one tick"
    store.close()


def test_durable_zero_backoff_base_still_spaces_retries_within_a_tick():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-018): with BACKOFF_BASE_S = 0, a failed event MUST still wait until
      after the current tick.
    Given: backoff base 0; s1 with go queued; delivery always fails.
    When: one tick runs.
    Then: the event has 1 attempt, and there are no dead letters.
    Kind: project
    Catches: a zero backoff that makes the event due again at once, burning all 5 attempts.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.BACKOFF_BASE_S = 0.0
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("always fails"))

    rt.tick()  # a single tick at a fixed clock

    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("s1",)).fetchone()
    assert row is not None and row["attempts"] == 1, "only one attempt burned per fixed-clock tick"
    assert store.dead_letters() == [], "zero backoff must not collapse all attempts into one tick"
    store.close()


def test_durable_unserializable_working_memory_is_poison_not_a_queue_wedge():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-027): a delivery whose working memory cannot be saved as JSON MUST
      count as a failed attempt, and MUST NOT stop other sessions.
    Given: session b1 (boom stores a set in x) and g1, each with an event queued (b1's first).
    When: one tick runs.
    Then: g1 is in b; b1's event has 1 attempt.
    Kind: project
    Catches: a json.dumps error treated as a store outage, which blocks the queue.
    """
    from statecharts import handle, ops
    bad = statechart({"initial": "c"},
        state({"id": "c"}, handle("boom", lambda env, data: [ops.assign("x", set([1, 2, 3]))])))
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("bad", bad).register("good", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("bad", "b1")
    rt.start("good", "g1")
    rt.enqueue("b1", "boom")   # enqueued first -> oldest due
    rt.enqueue("g1", "go")

    rt.tick()  # the unserializable WM must NOT wedge the queue

    assert "b" in rt.load("g1").configuration, "healthy session delivered past the bad one"
    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("b1",)).fetchone()
    assert row is not None and row["attempts"] == 1, "unserializable WM is poison: backed off"
    store.close()


def test_durable_undecodable_session_blob_is_poison_not_a_queue_wedge():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-028): an event for a session whose stored memory cannot be decoded MUST
      count as a failed attempt, and MUST NOT stop other sessions.
    Given: s1's stored memory replaced by "{ not valid json"; s1 and good each with go queued
      (s1's first).
    When: one tick runs.
    Then: good is in b; s1's event has 1 attempt.
    Kind: project
    Catches: a load error that escapes tick on every call.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.start("c", "good")
    store.conn.execute("UPDATE sessions SET wm=? WHERE session_id=?", ("{ not valid json", "s1"))
    store.conn.commit()
    rt.enqueue("s1", "go")     # oldest, but its session blob is corrupt
    rt.enqueue("good", "go")

    rt.tick()  # must not wedge on the undecodable session

    assert "b" in rt.load("good").configuration, "healthy session delivered past the corrupt one"
    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("s1",)).fetchone()
    assert row is not None and row["attempts"] == 1, "undecodable session blob is poison: backed off"
    store.close()


def test_durable_event_to_unknown_session_is_traced_not_silently_dropped():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-029): an event for a session that was never started MUST be retried,
      and dead-lettered after 5 attempts; it MUST NOT be dropped as if delivered.
    Given: go queued for ghost, which was never started.
    When: 5 ticks run, each after 10,000 s.
    Then: there is one dead letter, for ghost.
    Kind: project
    Catches: events to unknown sessions deleted without a trace.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.enqueue("ghost", "go")   # never started

    for _ in range(5):
        store.clock.advance(10_000.0)
        rt.tick()

    dl = store.dead_letters()
    assert len(dl) == 1 and dl[0]["session_id"] == "ghost", dl
    store.close()


# ---------------------------------------------------------------------------
# #26 — strict per-session FIFO under failure (session retry-gate)
# ---------------------------------------------------------------------------


def _ordered_chart():
    """a --P--> b --Q--> c(final). Reaches the terminal state c ONLY if P is delivered
    before Q. If Q arrives first (while in a) it is dropped (no handler), so a later P
    lands in b and Q is gone — the session wedges in b. So 'config reaches c' is an exact
    witness that the session's two events were delivered in schedule order."""
    return statechart({"initial": "a"},
        state({"id": "a"}, on("P", "b")),
        state({"id": "b"}, on("Q", "c")),
        final({"id": "c"}),
    )


def _fail_once(rt, event_name):
    """Wrap rt._deliver so the first delivery of `event_name` raises (a transient failure),
    and every later delivery (of any event) succeeds normally."""
    real = rt._deliver
    budget = {event_name: 1}
    def deliver(session_id, event):
        if budget.get(event.name, 0) > 0:
            budget[event.name] -= 1
            raise RuntimeError(f"transient failure delivering {event.name!r}")
        return real(session_id, event)
    rt._deliver = deliver


def test_durable_same_session_later_event_waits_for_a_failing_earlier_one():
    """
    Rule: fixed in #26 (claims SCP-C-046, SCP-C-021): a session's later event MUST NOT be
      delivered while an earlier one is waiting to be retried.
    Given: a chart that reaches final c only if P comes before Q; P and Q queued for s1, due
      together; P's first delivery fails.
    When: 6 ticks run, each after 10,000 s.
    Then: s1 has ended in c, and the queue is empty.
    Kind: regression
    Catches: Q delivered while P is backed off, so s1 stays in b.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _ordered_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "P")   # enqueued first -> oldest due (lowest id)
    rt.enqueue("s1", "Q")   # co-due, queued behind P
    _fail_once(rt, "P")

    for _ in range(6):      # drain, clearing any retry backoff between ticks
        store.clock.advance(10_000.0)
        rt.tick()

    assert not rt.load("s1").running, (  # c is the only top-level final
        "later same-session event must wait for the failing earlier one; "
        f"got {sorted(rt.load('s1').configuration)}"
    )
    assert store.next_due() is None, "both events eventually drained"
    store.close()


def test_durable_sibling_inside_backoff_window_does_not_overtake():
    """
    Rule: fixed in #26 (claims SCP-C-047, SCP-C-020): an event of the session that comes due
      during the failing event's backoff MUST still wait for it.
    Given: the same chart; P due at t0, Q at t0 + 0.5 s; P's first delivery fails.
    When: ticks run at t0 and t0 + 0.5 s, and then 6 times after 10,000 s each.
    Then: s1 has ended in c, and the queue is empty.
    Kind: regression
    Catches: a backoff that moves P's due time, so Q, due earlier, goes first.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _ordered_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "P")               # due at t0 (oldest)
    rt.enqueue("s1", "Q", delay=500)    # due at t0+0.5s — inside P's ~1s backoff window
    _fail_once(rt, "P")

    store.clock.advance(0.0); rt.tick()   # t0: P fails, is gated/backed off
    store.clock.advance(0.5); rt.tick()   # t0+0.5: Q is due but must not overtake P
    for _ in range(6):                    # let the backoff expire; P retries, then Q
        store.clock.advance(10_000.0)
        rt.tick()

    assert not rt.load("s1").running, (  # c is the only top-level final
        "a sibling due inside the backoff window must not overtake the failing head; "
        f"got {sorted(rt.load('s1').configuration)}"
    )
    assert store.next_due() is None
    store.close()


def test_durable_due_order_beats_id_order_across_a_failure():
    """
    Rule: fixed in #26 (claims SCP-C-048, SCP-C-021): a session's events MUST be delivered in the
      order of (due time, id), also across a failure.
    Given: the same chart; Q queued first (lower id) but due at t0 + 0.5 s, P queued second but
      due at t0; P's first delivery fails.
    When: ticks run at t0 and t0 + 0.5 s, and then 6 times after 10,000 s each.
    Then: s1 has ended in c, and the queue is empty.
    Kind: regression
    Catches: an order by id alone, so Q goes first.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _ordered_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "Q", delay=500)    # id=1, but due LATER (t0+0.5)
    rt.enqueue("s1", "P")               # id=2, but due NOW (t0) -> earliest by (due, id)
    _fail_once(rt, "P")

    store.clock.advance(0.0); rt.tick()   # t0: P (higher id, earlier due) fails, gated
    store.clock.advance(0.5); rt.tick()   # t0+0.5: Q (lower id) due but must not jump ahead
    for _ in range(6):
        store.clock.advance(10_000.0)
        rt.tick()

    assert not rt.load("s1").running, (  # c is the only top-level final
        "delivery must follow (due, id) schedule order across a failure, not raw id order; "
        f"got {sorted(rt.load('s1').configuration)}"
    )
    assert store.next_due() is None
    store.close()


def test_durable_unknown_session_event_gets_one_attempt_per_tick_not_all_at_once():
    """
    Rule: fixed in #26 (claim SCP-C-049): an event for a session not yet started MUST also wait
      after a failed attempt, so one tick makes one attempt.
    Given: go queued for ghost, which was never started.
    When: one tick runs.
    Then: the event is pending with 1 attempt, and there are no dead letters.
    Kind: regression
    Catches: no backoff for unknown sessions, so all 5 attempts go in one tick.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.enqueue("ghost", "go")   # never started -> UnknownSessionError (poison) on delivery

    rt.tick()   # a single fixed-clock tick

    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id=?", ("ghost",)).fetchone()
    assert row is not None, "the orphan event must survive one tick (not dead-lettered at once)"
    assert row["attempts"] == 1, f"one attempt per fixed-clock tick, got {row and row['attempts']}"
    assert store.dead_letters() == [], "must not burn all attempts back-to-back in a single tick"
    store.close()


def test_durable_unknown_session_event_is_delivered_by_a_late_start():
    """
    Rule: fixed in #26 (claims SCP-C-050, SCP-C-029): an event queued before its session starts
      MUST be delivered once the session starts, before it reaches the cap.
    Given: go queued for late, which is not started.
    When: tick runs; late starts; the clock advances 10,000 s and tick runs again.
    Then: no dead letter after the first tick; late is in b after the second, with no dead
      letters.
    Kind: regression
    Catches: the event dead-lettered in the first tick.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.enqueue("late", "go")   # enqueued before the session is started

    rt.tick()                  # attempt 1: unknown session, spaced-retried (not dead-lettered)
    assert store.dead_letters() == [], "must not dead-letter a late-startable event in one tick"
    rt.start("c", "late")      # the session starts (a little late)
    store.clock.advance(10_000.0)
    rt.tick()                  # now deliverable

    assert "b" in rt.load("late").configuration, rt.load("late").configuration
    assert store.dead_letters() == []
    store.close()


def test_durable_next_due_reflects_the_retry_gate_not_the_past_due():
    """
    Rule: fixed in #26 (claim SCP-C-051): while a session waits to retry, next_due MUST give the
      retry time, not the failed event's past due time.
    Given: s1 with go queued; delivery fails; the clock is at t0.
    When: one tick runs.
    Then: nothing is due at t0, and next_due is later than t0.
    Kind: regression
    Catches: next_due in the past, so a poller that sleeps until next_due spins.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down"))

    t0 = store.clock.now()
    rt.tick()   # one failure -> session gated into the future

    assert store.peek_one_due(t0) is None, "nothing is deliverable at t0 (the session is gated)"
    nd = store.next_due()
    assert nd is not None and nd > t0, f"next_due must reflect the gate's future retry time, got {nd}"
    store.close()


def test_durable_restart_preserves_a_failing_events_backoff():
    """
    Rule: fixed in #26 (claim SCP-C-052): starting a session again MUST keep the backoff of its
      failing queued event.
    Given: s1 with go queued; one failed attempt; the clock is fixed.
    When: s1 is started again, and tick runs.
    Then: nothing is due; the event has 1 attempt; no dead letters.
    Kind: regression
    Catches: start() clearing the session's retry gate, so each restart retries at once.
    """
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down"))
    rt.tick()   # fail once -> gated, attempts=1

    rt.start("c", "s1")   # restart at the fixed clock -> must NOT clear the backoff gate

    # The failing event is still gated at the fixed clock: not re-attempted after the restart.
    assert store.peek_one_due(store.clock.now()) is None, "restart must preserve the backoff gate"
    rt.tick()  # fixed clock; still gated -> no new attempt burned
    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id='s1'").fetchone()
    assert row is not None and row["attempts"] == 1, (
        f"restart must not burn an extra attempt on a backed-off event; got {row and row['attempts']}")
    assert store.dead_letters() == []
    store.close()


def test_durable_head_cancel_clears_the_retry_gate():
    """
    Rule: fixed in #26 (claim SCP-C-054): cancelling the failing event MUST end its session's
      wait, so a new event can be delivered.
    Given: s1 with go queued as send id h; its delivery has failed, so s1 waits.
    When: h is cancelled, delivery is restored, a new go is queued, and tick runs.
    Then: s1 is in b.
    Kind: regression
    Catches: a retry gate left after its event is gone, which blocks the session.
    """
    from statecharts import coerce_event
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    store.enqueue("s1", coerce_event("go"), store.clock.now(), sendid="h")  # the only/head timer
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down"))
    rt.tick()   # head fails -> s1 gated
    assert store.peek_one_due(store.clock.now()) is None, "precondition: s1 is gated"

    store.cancel("s1", "h")   # cancel the gated HEAD -> must clear the gate
    del rt._deliver           # restore the real delivery path

    store.enqueue("s1", coerce_event("go"), store.clock.now())
    rt.tick()   # fixed clock; delivers only if cancelling the head cleared the gate
    assert "b" in rt.load("s1").configuration, rt.load("s1").configuration
    store.close()


def test_durable_unrelated_cancel_does_not_clear_a_failing_heads_gate():
    """
    Rule: fixed in #26 (claim SCP-C-053): cancelling a send id that matches no timer MUST NOT end
      the failing event's wait.
    Given: s1 with go queued as send id head; its delivery has failed.
    When: "nonexistent-sendid" is cancelled, and tick runs.
    Then: nothing is due; the event has 1 attempt; no dead letters.
    Kind: regression
    Catches: any cancel clearing the gate, so cancels speed the event to the cap.
    """
    from statecharts import coerce_event
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    store.enqueue("s1", coerce_event("go"), store.clock.now(), sendid="head")  # the failing head
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down"))
    rt.tick()   # head fails -> gated, attempts=1

    store.cancel("s1", "nonexistent-sendid")   # unrelated cancel: matches no timer
    assert store.peek_one_due(store.clock.now()) is None, "an unrelated cancel must not un-gate the head"
    rt.tick()   # fixed clock; head still gated -> no extra attempt
    row = store.conn.execute("SELECT attempts FROM timers WHERE session_id='s1'").fetchone()
    assert row is not None and row["attempts"] == 1, (
        f"unrelated cancel must not accelerate the failing head; attempts={row and row['attempts']}")
    assert store.dead_letters() == []
    store.close()


def test_durable_delivers_at_a_negative_clock_epoch():
    """
    Rule: fixed in #26 (claim SCP-C-057): an event without a retry gate MUST be deliverable at any
      clock value, including a negative one.
    Given: the clock at -10 s; s1 with go queued.
    When: one tick runs.
    Then: it returns 1, and s1 is in b.
    Kind: regression
    Catches: COALESCE(retry_at, 0) <= now, which hides every event when now < 0.
    """
    store = SqliteStore(":memory:", clock=ManualClock(start=-10.0))
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    rt.enqueue("s1", "go")   # due at now = -10 (ungated)
    n = rt.tick()
    assert n == 1, "an ungated event must deliver at a negative clock epoch"
    assert "b" in rt.load("s1").configuration, rt.load("s1").configuration
    store.close()


def test_durable_cancelling_a_non_head_sibling_keeps_the_gate():
    """
    Rule: fixed in #26 (claim SCP-C-056): cancelling another timer of the session MUST NOT end
      the failing event's wait.
    Given: s1 with go (send id head, failing) and later (send id sib, due in 100 s).
    When: sib is cancelled.
    Then: s1's gate still exists, and nothing is due.
    Kind: regression
    Catches: cancel clearing the gate of the session whatever it removes.
    """
    from statecharts import coerce_event
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    store.enqueue("s1", coerce_event("go"), store.clock.now(), sendid="head")            # head
    store.enqueue("s1", coerce_event("later"), store.clock.now() + 100, sendid="sib")    # sibling
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down"))
    rt.tick()   # head fails -> gated

    store.cancel("s1", "sib")   # cancel the NON-head sibling -> gate must remain
    assert store.conn.execute(
        "SELECT 1 FROM session_gates WHERE session_id='s1'").fetchone() is not None, \
        "cancelling a non-head sibling must not clear the failing head's gate"
    assert store.peek_one_due(store.clock.now()) is None, "head still gated"
    store.close()


def test_durable_cancelling_an_earlier_due_sibling_does_not_ungate_the_failing_head():
    """
    Rule: fixed in #26 (claim SCP-C-055): the gate MUST belong to the event that failed, so
      cancelling a newer event that sorts before it MUST NOT end the wait.
    Given: s1 with go (send id head, due 0) that has failed; then later (send id skewed) queued
      with due -5 s, as after a clock change.
    When: skewed is cancelled.
    Then: s1's gate still exists; nothing is due; head has 1 attempt.
    Kind: regression
    Catches: a gate tied to whichever row sorts first, which skewed's cancel then clears.
    """
    from statecharts import coerce_event
    store = SqliteStore(":memory:", clock=ManualClock())
    reg = ChartRegistry().register("c", _poison_chart())
    rt = DurableRuntime(store, reg)
    rt.start("c", "s1")
    store.enqueue("s1", coerce_event("go"), store.clock.now(), sendid="head")   # head, due=0
    rt._deliver = lambda sid, ev: (_ for _ in ()).throw(RuntimeError("down"))
    rt.tick()   # head fails -> gated, attempts=1
    head_id = store.conn.execute("SELECT id FROM timers WHERE session_id='s1'").fetchone()["id"]

    # A newer event that (via clock skew) sorts AHEAD of the failing head.
    store.enqueue("s1", coerce_event("later"), -5.0, sendid="skewed")
    store.cancel("s1", "skewed")   # cancel the skewed sibling, NOT the failing head

    assert store.conn.execute(
        "SELECT 1 FROM session_gates WHERE session_id='s1'").fetchone() is not None, \
        "cancelling an earlier-due sibling must not clear the failing head's gate"
    assert store.peek_one_due(store.clock.now()) is None, "the failing head is still gated"
    row = store.conn.execute("SELECT attempts FROM timers WHERE id=?", (head_id,)).fetchone()
    assert row is not None and row["attempts"] == 1
    store.close()


def test_durable_duplicate_attempts_alter_is_the_guarded_error():
    """
    Rule: src/statecharts/durable.py, module docstring (claim SCP-C-016): opening a store from before the attempts column MUST add it, and
      a second process opening it at the same time MUST NOT fail on the duplicate column.
    Given: a timers table that has attempts; and a file with an old timers table without it.
    When: ALTER TABLE adds attempts to the first; two SqliteStores open the file one after the
      other.
    Then: the ALTER raises OperationalError with "duplicate column"; both opens succeed, and
      the table has attempts.
    Kind: project
    Catches: an upgrade that fails for the process that loses the race.
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE timers(id INTEGER PRIMARY KEY, attempts INTEGER NOT NULL DEFAULT 0)")
    try:
        conn.execute("ALTER TABLE timers ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        assert False, "expected a duplicate-column error"
    except sqlite3.OperationalError as exc:
        assert "duplicate column" in str(exc).lower()
    conn.close()

    # And opening an old-schema DB twice (winner then loser view) must not crash.
    path = tempfile.mktemp(suffix=".scdb")
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE timers(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, "
              "due REAL NOT NULL, event TEXT NOT NULL, sendid TEXT)")
    c.commit(); c.close()
    try:
        s1 = SqliteStore(path, clock=ManualClock())
        s2 = SqliteStore(path, clock=ManualClock())  # second opener: column already added
        cols = {r["name"] for r in s2.conn.execute("PRAGMA table_info(timers)")}
        assert "attempts" in cols
        s1.close(); s2.close()
    finally:
        if os.path.exists(path):
            os.remove(path)


def _open_while_locked(lock):
    """Another process has just created the file and is busy with it for a moment."""
    import sqlite3
    import tempfile
    import threading

    with tempfile.TemporaryDirectory() as d:
        path, result = os.path.join(d, "db"), []
        other = sqlite3.connect(path, isolation_level=None)
        other.execute("CREATE TABLE other (x)")
        other.execute(f"BEGIN {lock}")

        def open_store():
            try:
                SqliteStore(path).close()
                result.append("opened")
            except Exception as exc:
                result.append(exc)
        t = threading.Thread(target=open_store)
        t.start()
        t.join(0.2)
        early = list(result)
        other.execute("COMMIT")
        t.join(10)
        other.close()
        assert (early, result) == ([], ["opened"]), "it didn't wait"


def test_control_opening_waits_for_an_exclusive_lock():
    """
    Rule: src/statecharts/durable.py, module docstring: opening a store MUST wait while another connection holds a lock on the file.
    Given: another connection has created the file and holds BEGIN EXCLUSIVE.
    When: SqliteStore opens the file in a thread; after 0.2 s the other commits.
    Then: nothing happened after 0.2 s; afterwards the store opened.
    Kind: project
    Catches: a fix for write locks that breaks SQLite's own wait here (control arm).
    """
    _open_while_locked("EXCLUSIVE")


def test_prove_opening_waits_for_a_write_lock():
    """
    Rule: src/statecharts/durable.py, module docstring: opening a store MUST also wait while another connection holds a write lock, when
      opening switches the file to write-ahead logging.
    Given: another connection has created the file and holds BEGIN IMMEDIATE.
    When: SqliteStore opens the file in a thread; after 0.2 s the other commits.
    Then: nothing happened after 0.2 s; afterwards the store opened.
    Kind: project
    Catches: PRAGMA journal_mode=WAL failing at once with "database is locked".
    """
    _open_while_locked("IMMEDIATE")


def _retry_after(delivery_takes: float):
    """Fail one delivery that takes `delivery_takes` seconds; return (time it failed, next_due)."""
    store = SqliteStore(":memory:", clock=ManualClock())
    rt = DurableRuntime(store, ChartRegistry().register("c", _poison_chart()))
    rt.start("c", "s")
    rt.enqueue("s", "go")

    def slow_failure(sid, ev):
        store.clock.advance(delivery_takes)
        raise RuntimeError("down")

    rt._deliver = slow_failure
    rt.tick()
    result = (store.clock.now(), store.next_due())
    store.close()
    return result


def test_durable_quick_failure_waits_the_backoff():
    """
    Rule: src/statecharts/durable.py, module docstring: a failed delivery MUST be retried BACKOFF_BASE_S (1 s) after it failed.
    Given: s with go queued; delivery fails at once, at clock 0.
    When: one tick runs.
    Then: the clock is 0.0, and next_due is 1.0.
    Kind: project
    Catches: a fix for slow failures that changes quick ones (control arm).
    """
    assert _retry_after(0.0) == (0.0, 1.0)


def test_durable_backoff_counts_from_the_failure():
    """
    Rule: src/statecharts/durable.py, module docstring: the backoff MUST count from when the delivery failed, not from when it began.
    Given: s with go queued; delivery fails after 5 s.
    When: one tick runs.
    Then: the clock is 5.0, and next_due is 6.0.
    Kind: project
    Catches: a backoff counted from the start, so a slow failure is retried at once.
    """
    assert _retry_after(5.0) == (5.0, 6.0)
