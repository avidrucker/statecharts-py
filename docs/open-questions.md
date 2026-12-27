# Open questions

Questions about how [fulcrologic/statecharts](https://github.com/fulcrologic/statecharts)
(Tony Kay's library) works, and why, that the ports follow for now but don't yet understand.
Each one says what we know, what we decided, and what is left to find out.

| # | Question | Opened | Status |
|---|---|---|---|
| 1 | Why does a session that has ended leave all its states? | 2026-12-18 | Open |
| 2 | Under late binding, when does top-level data get its value? | 2026-12-23 | Open |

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

**Note (2026-12-27):** Avi did not approve this "Decision"; Claude wrote it. The first point matches Tony and the
standard and stays. `final_state` is not in Tony's engine: it is now idea 5 in `docs/claude-ideas.md`, and its
removal is #91.

**To find out**

- Is it only fidelity to the W3C pseudocode, or does something rely on the empty configuration
  (persistence, Fulcro integration, restarting a session with the same id)?
- How are Tony's users meant to learn which final state ended a session: the done event, its
  done data, `::sc/running?`, or something else?
- Does the async engine end the same way?
- Would Tony take a `final-state` field upstream, or is there a reason not to keep it?

## 2. Under late binding, when does top-level data get its value?

Top-level data is the `<data>` in the `<datamodel>` that is a child of `<scxml>` (W3C SCXML 5.3.2).

**What we know**

- W3C SCXML 5.3.3: with late binding, the processor MUST create the data at initialization, and
  give each `<data>` its value when "the state that contains it" is first entered. `<scxml>` is
  not a state.
- Appendix D: `interpret` calls `initializeDatamodel(datamodel, doc)` only `if doc.binding ==
  "early"`; `enterStates` gives a state's data its value `if binding == "late" and s.isFirstEntry`.
  Nothing gives top-level data its value under late binding.
- Tony's engine follows that: with `:binding :late`, a `data-model` directly under the chart is
  never given its value (checked on nbb, 2026-12-23: `Var1` absent after start; with early
  binding it is 0).
- statecharts-py (`initialize()`, the `sid != root.id` branch) and statecharts-rs (`start()`,
  `i != ROOT`) give it its value at startup.
- No W3C test tells the two apart: test280's top-level `Var1` has no `expr`.

**Decision**

- None yet. The ports keep their behavior until this is decided.

**To find out**

- Did the W3C working group mean top-level data to be given its value at startup under late
  binding? The errata, the www-voice mailing list and other implementations (scion, uscxml,
  Apache Commons SCXML) may say.
- Does any of Tony's users rely on late binding with top-level data?

