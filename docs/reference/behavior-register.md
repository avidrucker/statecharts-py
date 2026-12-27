# Behavior register — deliberate divergences

Where `statecharts-py` makes a **deliberate choice** about a corner of SCXML semantics,
this table records it: what the W3C spec (and upstream
[`fulcrologic/statecharts`](https://github.com/fulcrologic/statecharts)) say, what we do,
why, and the test that pins it. These are decisions, not accidents — several make this port
*stricter* / more complete than the Clojure library it was ported from.

For the separate question of the 3 non-green W3C tests (embedded-scripting scope), see
[`why-98-percent-passing.md`](../../why-98-percent-passing.md).

| # | Concern | Spec / upstream position | Our behavior | Anchor | Pinned by |
|---|---|---|---|---|---|
| 1 | Executable-content error semantics | W3C §4.9: on error, queue `error.execution` **and abort the rest of the block**. Upstream makes the abort **opt-in** (`(simple/strict-env)`). | **Strict by default** — an error queues `error.execution` and aborts the remaining sibling content. | `algorithm.py:646` (`_run_block` except) | `test_semantics.py::test_system_variable_write_raises_and_aborts_block`, `::test_error_execution_precedes_done_state_event` |
| 2 | Writing a system variable | W3C §5.10: assigning to `_sessionid`/`_name`/`_event`/`_ioprocessors` must raise `error.execution`. Upstream does **not** enforce it (pluggable DataModel). | **Enforced** — the `<assign>` raises `error.execution`. | `algorithm.py:689` | `test_semantics.py::test_system_variable_write_raises_and_aborts_block` |
| 3 | `error.communication` | An unreachable/unknown send target should raise `error.communication`. Upstream does **not** implement it (skips W3C test 496). | **Implemented, async, non-block-aborting** — the sibling content after a failing `<send>` still runs; the error is delivered afterward. | `algorithm.py:742`, `769`–`770` | `test_semantics.py::test_error_communication_is_async_and_non_aborting` |
| 4 | `_ioprocessors` system variable | Optional; upstream does **not** expose it. | **Populated** in the data view with the SCXML event-processor entry. | `algorithm.py:92` | `test_semantics.py::test_ioprocessors_system_variable_populated` |
| 5 | Data binding | W3C allows `binding="early"` or `"late"`. Upstream supports **early only**. | **Both** — with `_binding="late"`, a declared `<data>` is `None` until its owning state is entered. | `algorithm.py:125` | `test_semantics.py::test_late_binding_defers_data_until_entry` |
| 6 | Embedded scripting corners: `<script>` flow control, inline `<scxml>` as a data value | Large embedded-JS surface. | **Unsupported** (deliberate, reversible via the `ExecutionModel` seam). | — | [`why-98-percent-passing.md`](../../why-98-percent-passing.md) (W3C tests 302/303/304 SKIP; 224/530 FAIL) |
| 7 | Durable delivery guarantee | W3C is silent on persistence across restarts; upstream has no persistent backend. | **Backend-dependent.** `SqliteStore` (single-node) is **exactly-once** for working memory — a crash mid-delivery rolls the event back and redelivers it, applied once (#21). `PostgresStore` (multi-node, `FOR UPDATE SKIP LOCKED` lease) is **at-least-once** — a crash after a side effect but before the row is deleted, or a lease that expires under a slow handler, redelivers the event, so **handlers must be idempotent** or externally deduplicated. Neither replays deterministically (only JSON-able WM + pending timers are persisted — the "Absurd" model, not Temporal's replay). | `durable.py` module docstring; `durable_postgres.py` module docstring | `test_durable.py` (exactly-once: `::..._crash_between_claim_and_persist_does_not_lose_event`); `test_durable_postgres.py` (at-least-once: `::test_pg_crash_between_claim_and_persist_redelivers`, `::test_pg_at_least_once_can_duplicate_side_effects`) |
| 8 | State of an ended session | W3C Appendix D `exitInterpreter` leaves every active state, so the configuration ends empty; upstream does the same. | **The same** since #67: an ended session is in no state. `WorkingMemory.final_state` names the top-level `<final>` that ended it, which upstream has no field for. Why upstream works this way is [open question 1](../open-questions.md). | `algorithm.py` (`_exit_interpreter`) | `test_ended_sessions.py` |
| 9 | Which final ended a session (supersedes row 8's sentence on `final_state`) | Upstream has no field for it: an invoked child sends `done.invoke` with its top-level `<final>`'s `<donedata>` as it exits it (`send-done-event!` in `exit-interpreter!`). | **The same** since #91: `final_state` is removed (Avi did not approve it: `docs/claude-ideas.md` idea 5). The child sends `done.invoke` from `_exit_interpreter`; the W3C runner wraps each chart in `_root`, as upstream's IRP README says. | `algorithm.py` (`_exit_interpreter`, `_send_done_event`), `tests/w3c/runner.py` (`wrap_in_root`) | `test_public_api.py` (`test_done_invoke_carries_the_donedata_of_the_top_level_final_state`), `test_ended_sessions.py` |

## Notes

- **Rows 1–5 make us diverge from upstream by being *stricter* or *more complete*.** A
  developer porting a chart from `fulcrologic/statecharts` should read
  [`docs/guide/porting-from-clojure.md`](../guide/porting-from-clojure.md), which links back
  here for the authoritative list.
- **Row 1 vs Row 2 interact:** because block-abort is strict by default (row 1), the illegal
  system-variable write in row 2 also prevents the *rest of that entry/exit block* from
  running. The `error.communication` path (row 3) is the deliberate exception — it does
  **not** abort the block.
- Every "chosen behavior" row above links to a test that can actually fail. The
  system-variable and `error.communication` guards were both proven non-vacuous when their
  tests were written (a legal assign / reachable target flips the assertions).
