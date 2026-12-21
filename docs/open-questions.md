# Open questions

Questions about how [fulcrologic/statecharts](https://github.com/fulcrologic/statecharts)
(Tony Kay's library) works, and why, that the ports follow for now but don't yet understand.
Each one says what we know, what we decided, and what is left to find out.

| # | Question | Opened | Status |
|---|---|---|---|
| 1 | Why does a session that has ended leave all its states? | 2026-12-18 | Open |

## 1. Why does a session that has ended leave all its states?

**What we know**

- W3C SCXML, Appendix D, `exitInterpreter`: every active state is exited and removed from the
  configuration, so a session that has ended is in no state.
- Tony's `exit-interpreter!` (`algorithms/v20150901_impl.cljc`) does exactly that.
- His W3C test runner (`irp/runner.cljc`) therefore can't look at the configuration afterwards.
  It watches the configuration while the chart runs, and records `:pass` when it appears.
- statecharts-py and statecharts-rs kept the final configuration instead. Python documented
  this as a deviation, "so callers can still inspect which final state was reached". The shared
  storage scenarios expected `["z"]`, and statecharts-sql rewrote that to `[]` for Tony's engine.

**Decision (2026-12-18)**

- The ports follow Tony and the standard: an ended session is in no state.
- They add `final_state`, the top-level `<final>` that ended the session, so callers can still
  tell how it ended. Tony's engine has no such field.
- The storage scenarios expect `[]`, and statecharts-sql no longer rewrites them.

**To find out**

- Is it only fidelity to the W3C pseudocode, or does something rely on the empty configuration
  (persistence, Fulcro integration, restarting a session with the same id)?
- How are Tony's users meant to learn which final state ended a session: the done event, its
  done data, `::sc/running?`, or something else?
- Does the async engine end the same way?
- Would Tony take a `final-state` field upstream, or is there a reason not to keep it?
