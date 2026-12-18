"""Durable event queue + session store, backed by **PostgreSQL** for multi-node use.

Where :mod:`statecharts.durable` (SQLite) gives single-node **exactly-once** delivery, this
backend gives multi-worker **at-least-once** delivery via a ``FOR UPDATE SKIP LOCKED`` lease.
It is the Postgres port designed in ``docs/design/postgres-durability.md`` (research #6).

The store keeps the same two-table shape as SQLite — ``sessions`` (working memory as JSON) and
``timers`` (the durable mailbox) — and the backend-agnostic methods (:meth:`~PostgresStore.save_session`
/ :meth:`~PostgresStore.load_session` / :meth:`~PostgresStore.session_ids` / :meth:`~PostgresStore.enqueue`
/ :meth:`~PostgresStore.cancel` / :meth:`~PostgresStore.next_due`) behave identically. What differs
is **delivery**: SQLite's peek-deliver-delete cycle is replaced by a lease ``claim``.

Delivery contract — **at-least-once** (RQ2(b)/RQ3 of the design doc)
--------------------------------------------------------------------
Instead of deleting a due timer on claim, a worker marks it ``status='in_flight',
claimed_at=now`` under ``FOR UPDATE SKIP LOCKED`` (:meth:`~PostgresStore.claim`), processes it,
and only :meth:`~PostgresStore.delete_timer` on a successful ``save_session``. A worker that
crashes mid-delivery leaves an in-flight row whose **lease** expires
(``claimed_at <= now - lease``); another worker then re-claims it. Consequences the caller
**must** design for:

1. **Delivery is at-least-once** — the same event may be delivered more than once (a crash
   after the side effect but before ``delete_timer``, or a lease that expired while a slow
   handler was still running, both cause a redelivery). Handlers must be **idempotent** or
   externally deduplicated (SCP-C-015; same requirement the SQLite docstring flags for
   external side effects, here promoted to the default for *all* delivery).
2. **Non-deterministic executable content is re-run, not replayed.** We persist only JSON-able
   working memory + pending timers — there is no deterministic replay ("Absurd" model, not
   Temporal's replay-workflow-code model). I/O, wall-clock reads, and RNG in a guard/action
   re-execute on redelivery.
3. **The unit of progress is ``(process_event -> save_session)``.** Only committed working
   memory survives a restart; an in-flight step that didn't commit is retried from the last
   committed WM.

**Not ported from the SQLite backend** (single-node-specific; see the design doc):

* The exactly-once machinery (``recover``, delivery inside one transaction). The lease model
  relies on the visibility timeout + idempotent handlers instead. The **dead-letter** cap is
  here (#36): an event whose delivery fails ``DurableRuntime.DEAD_LETTER_CAP`` times moves to
  ``dead_letters``. Retries are spaced by the lease, without SQLite's backoff. A worker that dies
  during a delivery doesn't count as a failed attempt, since nothing is left to record it.
* The #26 per-session **retry-gate** (``session_gates`` / ``gate_session`` / ``clear_gate``).
  The claim does its job across workers (#35): one event per session is in flight at a time, and
  the next one is deliverable only when that row is gone. So a session's events are delivered in
  order and one by one, while other sessions run in parallel. A failing event holds up its own
  session until it succeeds or is dead-lettered. The exception is a worker that outlives its
  lease: another worker then delivers the same event next to it, so size the lease generously.

Driver: `psycopg` v3, an optional dependency (``pip install -e '.[postgres]'``). The default
install stays zero-dependency; importing this module without psycopg raises a clear error.
"""
from __future__ import annotations

import json
import logging
from typing import List, Optional

try:
    import psycopg
    from psycopg.rows import dict_row
except ModuleNotFoundError as exc:  # pragma: no cover - exercised only without the extra
    raise ModuleNotFoundError(
        "PostgresStore requires the 'postgres' extra: pip install -e '.[postgres]' "
        "(installs psycopg[binary])"
    ) from exc

from .durable import (
    DurableRuntime,
    SessionRecord,
    StoreError,
    event_from_jsonable,
    event_to_jsonable,
    wm_from_jsonable,
    wm_to_jsonable,
)
from .event_queue import Clock, WallClock
from .events import Event
from .working_memory import WorkingMemory

logger = logging.getLogger(__name__)

__all__ = ["PostgresStore", "PostgresRuntime"]


# The mailbox has two extra columns vs. SQLite — ``status`` ('ready' | 'in_flight') and
# ``claimed_at`` — that carry the lease (RQ2(b)). The claim scan is served by a **partial**
# index on ``(due, id) WHERE status='ready'`` (RQ1) so leased/in-flight rows don't bloat it;
# a second partial index keeps the expired-lease reclaim scan cheap.
_PG_DDL = (
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        chart      TEXT NOT NULL,
        wm         TEXT NOT NULL,
        updated    DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS timers (
        id         BIGSERIAL PRIMARY KEY,
        session_id TEXT NOT NULL,
        due        DOUBLE PRECISION NOT NULL,
        event      TEXT NOT NULL,
        sendid     TEXT,
        attempts   INTEGER NOT NULL DEFAULT 0,
        status     TEXT NOT NULL DEFAULT 'ready',
        claimed_at DOUBLE PRECISION
    )
    """,
    "CREATE INDEX IF NOT EXISTS timers_due_ready ON timers(due, id) WHERE status='ready'",
    "CREATE INDEX IF NOT EXISTS timers_inflight ON timers(claimed_at) WHERE status='in_flight'",
    "CREATE INDEX IF NOT EXISTS timers_session_due ON timers(session_id, due, id)",
    """
    CREATE TABLE IF NOT EXISTS dead_letters (
        id         BIGSERIAL PRIMARY KEY,
        session_id TEXT NOT NULL,
        due        DOUBLE PRECISION NOT NULL,
        event      TEXT NOT NULL,
        attempts   INTEGER NOT NULL,
        last_error TEXT,
        dead_at    DOUBLE PRECISION NOT NULL
    )
    """,
)

# Two claims at the same moment can't see each other, so the database enforces that a session has
# one event in flight (#35). Stores from before may have more: those become ready again first.
_PG_ONE_PER_SESSION = (
    """
    UPDATE timers t SET status='ready', claimed_at=NULL WHERE status='in_flight' AND EXISTS (
        SELECT 1 FROM timers e WHERE e.session_id=t.session_id AND e.status='in_flight'
        AND (e.due, e.id) < (t.due, t.id))
    """,
    "CREATE UNIQUE INDEX timers_one_per_session ON timers(session_id) WHERE status='in_flight'",
)

# One statement: pick a row whose lease has expired, else the oldest 'ready' one that is the first
# of its session while none of that session is in flight. FOR UPDATE SKIP LOCKED lets N workers
# take disjoint rows without blocking on a shared head. Mark it in-flight with a fresh lease;
# RETURNING hands it back. Runs as its own (autocommit) transaction — the lock is held only for
# this statement. Two subqueries, because a single one with OR would read the whole table.
_CLAIM_SQL = """
UPDATE timers SET status='in_flight', claimed_at=%(now)s
WHERE id = COALESCE(
    (SELECT id FROM timers
     WHERE status='in_flight' AND claimed_at <= %(now)s - %(lease)s AND due <= %(now)s
     ORDER BY due, id FOR UPDATE SKIP LOCKED LIMIT 1),
    (SELECT id FROM timers t
     WHERE status='ready' AND due <= %(now)s
       AND NOT EXISTS (SELECT 1 FROM timers e WHERE e.session_id = t.session_id AND e.status='in_flight')
       AND id = (SELECT e.id FROM timers e WHERE e.session_id = t.session_id ORDER BY e.due, e.id LIMIT 1)
     ORDER BY due, id FOR UPDATE SKIP LOCKED LIMIT 1)
)
RETURNING id, session_id, due, event, attempts, claimed_at
"""


class PostgresStore:
    """A durable store backed by PostgreSQL with lease-based (at-least-once) claim delivery.

    The backend-agnostic methods match :class:`statecharts.durable.SqliteStore`; delivery is
    driven by :meth:`claim` + :meth:`delete_timer` (see :class:`PostgresRuntime`) rather than the
    SQLite peek/delete cycle. ``schema`` isolates the tables (handy for tests): the store creates
    it and sets ``search_path`` to it. Every psycopg error from the store's own DB operations is
    wrapped in :class:`~statecharts.durable.StoreError` so callers classify infrastructure
    failures by *authority*, exactly as the SQLite store does.
    """

    #: Default visibility timeout (seconds): an in-flight row older than this is re-claimable.
    DEFAULT_LEASE_S = 30.0

    def __init__(self, dsn: str, clock: Optional[Clock] = None, *, schema: Optional[str] = None):
        try:
            self.conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
            if schema is not None:
                # Quote to allow a generated per-test schema name; identifiers can't be bound as
                # parameters, so validate it is a plain identifier to keep this injection-safe.
                if not schema.replace("_", "").isalnum():
                    raise ValueError(f"invalid schema name: {schema!r}")
                self.conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                self.conn.execute(f'SET search_path TO "{schema}"')
            for stmt in _PG_DDL:
                self.conn.execute(stmt)
            if self.conn.execute("SELECT to_regclass('timers_one_per_session') AS i").fetchone()["i"] is None:
                with self.conn.transaction():
                    self.conn.execute("LOCK TABLE timers IN SHARE ROW EXCLUSIVE MODE")
                    if self.conn.execute("SELECT to_regclass('timers_one_per_session') AS i").fetchone()["i"] is None:
                        for stmt in _PG_ONE_PER_SESSION:
                            self.conn.execute(stmt)
        except psycopg.Error as exc:
            raise StoreError(str(exc)) from exc
        self.schema = schema
        self.clock = clock or WallClock()

    def close(self) -> None:
        self.conn.close()

    # -- error-translating helpers -----------------------------------------
    def _exec(self, sql: str, params=()):
        """Run a statement (autocommit), wrapping the store's own ``psycopg.Error`` as
        :class:`StoreError` so an infrastructure failure is told apart from a poison one by
        authority, not exception type (mirrors ``SqliteStore._exec``)."""
        try:
            return self.conn.execute(sql, params)
        except psycopg.Error as exc:
            raise StoreError(str(exc)) from exc

    def _query_one(self, sql: str, params=()):
        try:
            return self.conn.execute(sql, params).fetchone()
        except psycopg.Error as exc:
            raise StoreError(str(exc)) from exc

    def _query_all(self, sql: str, params=()):
        try:
            return self.conn.execute(sql, params).fetchall()
        except psycopg.Error as exc:
            raise StoreError(str(exc)) from exc

    # -- sessions -----------------------------------------------------------
    def save_session(self, session_id: str, chart: str, wm: WorkingMemory) -> None:
        # json.dumps(wm_to_jsonable(wm)) is evaluated *before* _exec, so an unserializable
        # working memory raises TypeError/ValueError (poison), never StoreError (SCP-C-027).
        payload = json.dumps(wm_to_jsonable(wm))
        self._exec(
            "INSERT INTO sessions(session_id, chart, wm, updated) VALUES(%s,%s,%s,%s) "
            "ON CONFLICT(session_id) DO UPDATE SET chart=excluded.chart, "
            "wm=excluded.wm, updated=excluded.updated",
            (session_id, chart, payload, self.clock.now()),
        )

    def load_session(self, session_id: str) -> Optional[SessionRecord]:
        # The SELECT is guarded (a read failure is StoreError = infra); decoding the blob is
        # separate, so a corrupt/undecodable wm raises json/KeyError = poison (SCP-C-028).
        row = self._query_one(
            "SELECT chart, wm FROM sessions WHERE session_id=%s", (session_id,)
        )
        if row is None:
            return None
        return SessionRecord(session_id, row["chart"], wm_from_jsonable(json.loads(row["wm"])))

    def session_ids(self) -> List[str]:
        return [r["session_id"] for r in self._query_all("SELECT session_id FROM sessions")]

    # -- timers (the durable mailbox) --------------------------------------
    def enqueue(self, session_id: str, event: Event, due: float, sendid: Optional[str] = None) -> None:
        self._exec(
            "INSERT INTO timers(session_id, due, event, sendid) VALUES(%s,%s,%s,%s)",
            (session_id, due, json.dumps(event_to_jsonable(event)), sendid),
        )

    def cancel(self, session_id: str, sendid: str) -> None:
        self._exec("DELETE FROM timers WHERE session_id=%s AND sendid=%s", (session_id, sendid))

    def next_due(self) -> Optional[float]:
        """The earliest ``due`` among **ready** timers, or ``None`` if none are ready.

        In-flight (leased) rows are excluded, and so are the rows that wait behind one of their
        session: a poller waking on ``next_due()`` wants the next *fresh* delivery time. A crashed worker's row reappears
        only after its lease expires — reclaiming it is the worker loop's job
        (:meth:`PostgresRuntime.tick`), not this scheduling hint's."""
        row = self._query_one(
            "SELECT MIN(due) AS d FROM timers t WHERE status='ready' AND NOT EXISTS (SELECT 1 FROM "
            "timers e WHERE e.session_id=t.session_id AND e.status='in_flight')"
        )
        return row["d"] if row and row["d"] is not None else None

    def claim(self, now: float, lease: Optional[float] = None) -> Optional[dict]:
        """Lease the single oldest deliverable timer, or ``None`` if none is available.

        Deliverable = a ``ready`` row with ``due <= now`` that is the first of its session while no
        other event of that session is in flight, **or** an ``in_flight`` row whose
        lease has expired (``claimed_at <= now - lease`` — a crashed/slow worker's row). The row
        is marked ``in_flight`` with ``claimed_at = now`` and returned. ``FOR UPDATE SKIP LOCKED``
        lets concurrent workers take **disjoint** rows without blocking on a shared queue head.
        The caller processes the event and calls :meth:`delete_timer` on success; if it crashes,
        the lease expires and another worker re-claims (at-least-once)."""
        lease = self.DEFAULT_LEASE_S if lease is None else lease
        while True:
            try:
                return self.conn.execute(_CLAIM_SQL, {"now": now, "lease": lease}).fetchone()
            except psycopg.errors.UniqueViolation:
                continue  # another worker just claimed an event of that session; now it's visible
            except psycopg.Error as exc:
                raise StoreError(str(exc)) from exc

    def delete_timer(self, timer_id: int) -> None:
        self._exec("DELETE FROM timers WHERE id=%s", (timer_id,))

    # Both check `claimed_at`, so a slow worker whose lease ran out can't change a row that another
    # worker has claimed since.
    def bump_attempts(self, row: dict, failed_at: Optional[float] = None) -> None:
        """Record a failed delivery of a claimed row. It stays leased, which spaces the retries.
        The lease starts again at ``failed_at``, so a slow failure still waits a whole lease."""
        self._exec(
            "UPDATE timers SET attempts=attempts+1, claimed_at=GREATEST(claimed_at, %s) "
            "WHERE id=%s AND claimed_at=%s",
            (row["claimed_at"] if failed_at is None else failed_at, row["id"], row["claimed_at"]),
        )

    def dead_letter(self, row: dict, error: str) -> None:
        """Move a claimed row to ``dead_letters``, counting the attempt that just failed. One
        statement, so a crash can neither lose the event nor leave it in both tables."""
        self._exec(
            "WITH gone AS (DELETE FROM timers WHERE id=%s AND claimed_at=%s "
            "RETURNING session_id, due, event, attempts) "
            "INSERT INTO dead_letters(session_id, due, event, attempts, last_error, dead_at) "
            "SELECT session_id, due, event, attempts+1, %s, %s FROM gone",
            (row["id"], row["claimed_at"], error.replace("\0", ""), self.clock.now()),
        )

    def dead_letters(self) -> List[dict]:
        """Events that failed too often, as in :meth:`SqliteStore.dead_letters`."""
        return self._query_all(
            "SELECT session_id, due, event, attempts, last_error, dead_at FROM dead_letters ORDER BY id"
        )

    def ready_count(self) -> int:
        """Number of timers currently in the ``ready`` state (test/introspection helper)."""
        row = self._query_one("SELECT COUNT(*) AS n FROM timers WHERE status='ready'")
        return int(row["n"]) if row else 0


class PostgresRuntime(DurableRuntime):
    """At-least-once delivery over :class:`PostgresStore`.

    Reuses :class:`~statecharts.durable.DurableRuntime` for the backend-agnostic parts
    (:meth:`~DurableRuntime.start` / :meth:`~DurableRuntime.enqueue` / :meth:`~DurableRuntime.load`
    / ``_deliver`` — all of which use only ported store methods) and replaces
    :meth:`~DurableRuntime.tick` with a lease **claim** loop. A failed delivery leaves its row
    in-flight to be re-claimed after the lease, up to ``DEAD_LETTER_CAP`` attempts. A
    session's later events wait meanwhile (see the module docstring).
    """

    def tick(self, now: Optional[float] = None, max_steps: int = 10_000,
             lease: Optional[float] = None) -> int:
        """Claim and deliver every currently-deliverable timer, returning the count delivered.

        Each iteration claims one row (marking it in-flight), delivers it, and deletes it on
        success. On a **poison** failure (bad handler/data) or an undecodable payload the row is
        left in-flight — its lease will expire and a later tick re-claims it, until the attempt
        that reaches ``DEAD_LETTER_CAP`` moves it to ``dead_letters``. On a :class:`StoreError` (infrastructure) the tick stops and
        the caller re-polls, exactly as the SQLite runtime does. A row just claimed keeps a fresh
        lease, so it is not re-claimed within the same tick — the loop advances to the next
        ready row and terminates when :meth:`PostgresStore.claim` returns ``None``."""
        delivered = 0
        for _ in range(max_steps):
            t = self.store.clock.now() if now is None else now
            try:
                row = self.store.claim(t, lease)
            except StoreError as exc:
                logger.warning("durable(pg): store unavailable, will retry on the next tick: %s", exc)
                break
            if row is None:
                break

            timer_id = row["id"]
            session_id = row["session_id"]
            try:
                event = event_from_jsonable(json.loads(row["event"]))
                status = self._deliver(session_id, event)
            except StoreError as exc:
                # Infrastructure: leave the row in-flight (its lease will let it be reclaimed),
                # stop this tick, let the caller re-poll. Never dead-lettered, never raised.
                logger.warning("durable(pg): store unavailable, will retry on the next tick: %s", exc)
                break
            except Exception as exc:  # noqa: BLE001 — poison (handler / data / decode / unknown)
                try:
                    self._count_failure(row, exc, self._failed_at(t, now))
                except StoreError as err:
                    logger.warning("durable(pg): store unavailable, will retry on the next tick: %s", err)
                    break
                continue

            # Success (or a moot event for a stopped session): the timer's work is done, delete it.
            self.store.delete_timer(timer_id)
            if status == "delivered":
                delivered += 1
            elif status == "dropped":
                logger.debug("durable(pg): dropped event for stopped session %r", session_id)
        return delivered

    def _count_failure(self, row: dict, exc: Exception, failed_at: Optional[float] = None) -> None:
        attempt = row["attempts"] + 1
        dead = attempt >= self.DEAD_LETTER_CAP
        if dead:
            self.store.dead_letter(row, str(exc))
        else:
            self.store.bump_attempts(row, failed_at)
        logger.warning(
            "durable(pg): delivery failed for session %r (id=%s, attempt %d/%d), %s: %s",
            row["session_id"], row["id"], attempt, self.DEAD_LETTER_CAP,
            "dead-lettered" if dead else "will retry after lease", exc,
        )
