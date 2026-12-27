# statecharts (Python)

[![CI](https://github.com/avidrucker/statecharts-py/actions/workflows/ci.yml/badge.svg)](https://github.com/avidrucker/statecharts-py/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)

A faithful Python 3 port of [`fulcrologic/statecharts`](https://github.com/fulcrologic/statecharts):
**W3C SCXML** structure and semantics without the XML, expressed as plain Python data,
with swappable `DataModel` / `ExecutionModel` / `EventQueue` seams.

👉 **New here? Start with the runnable demos in [`examples/`](./examples/)** — they're
numbered in a recommended order, from the core engine to the advanced layers.

👉 **Coming from the Clojure library?** See
[Porting from `fulcrologic/statecharts`](./docs/guide/porting-from-clojure.md) — the naming
map, the four seams, and the deliberate behavioral divergences.

👉 **Working on this repo (agent or human)?** See [`RULES.md`](./RULES.md) — the house
conventions for tickets, commits, the pmtools fleet workflow, labels, and the test gate.

See [`init_plan.md`](./init_plan.md) for the full feasibility analysis and roadmap that motivated this port.

## Status

A working, faithful core engine. Implemented:

- Compound, parallel, atomic, and final states; the W3C processing algorithm
  (microstep/macrostep, LCCA, exit/entry sets, run-to-completion).
- Shallow and deep **history** with default transitions.
- **Eventless** (automatic) transitions and `choice` decision states.
- Guards (`cond`) and executable content: `Script`, `Assign`, `Raise`, `Log`, `Send`, `Cancel`.
- Internal vs external transitions; dotted **event-name prefix matching** (`error.network` ⊇ `error.network.timeout`).
- `done.state.*` events for compound/parallel completion; machine halts on top-level `final`.
- **Delayed events** via an injectable clock (`send_after`, `ManualClock`).
- Immutable, serializable **working memory** — the value that *is* a session (persist it between events).

Also implemented: an **SCXML XML loader** + an **ECMAScript-subset expression
evaluator**, driving the **W3C conformance suite** (see below). Plus `<if>`/`<elseif>`/
`<else>`, `<foreach>`, `<send>`/`<cancel>` with delays, `<donedata>`, early/late
binding, `error.execution`/`error.communication` semantics, system variables
(`_event`, `_sessionid`, `_name`, `_ioprocessors`), and **`<invoke>`** — synchronous
in-process child statecharts with `#_parent`/`#_<invokeid>` event routing,
`done.invoke.*`, `param`/`namelist`, `autoforward`, and `finalize`.

Higher-level layers:

- **`AsyncSession`** (`aio.py`) — an asyncio runtime that drives a session over
  real time, waking exactly when the next delayed `<send>` is due.
- **Normalized store** (`store.py`) — the Fulcro-style app-state pattern: entities
  by ident, **actors** (named idents), and **aliases** (named attribute paths), with
  `assoc_alias`/`set_actor` ops and `resolve_actors`/`resolve_aliases` helpers. The
  path toward porting Fulcro-style statechart-driven apps to Python.
- **Visualization** (`viz.py`) — `to_mermaid` and `to_dot` renderers.
- **Durable sessions** (`durable.py` / `durable_postgres.py`) — a persistent event
  queue + session store, so a workflow can wait for hours/days **across process
  restarts**. Charts are registered by name (`ChartRegistry`); only JSON-able working
  memory and pending timers are persisted. Two backends: `SqliteStore` +
  `DurableRuntime` give single-host durability with **exactly-once** delivery, and
  `PostgresStore` + `PostgresRuntime` (the optional `postgres` extra,
  `pip install -e '.[postgres]'`) give multi-node **at-least-once** delivery via
  `SELECT ... FOR UPDATE SKIP LOCKED` lease claiming. See
  [`docs/guide/durability.md`](docs/guide/durability.md) for choosing a backend and the
  at-least-once idempotency contract, and `examples/05_durable_workflow.py` for a
  restart-survival demo.

The scope from the original plan is now complete, including the durable event queue.

## W3C conformance

The engine runs against the real **W3C SCXML IRP** mandatory automated ecmascript
tests (vendored under `tests/w3c/cases/`, from the
[alexzhornyak/SCXML-tutorial](https://github.com/alexzhornyak/SCXML-tutorial) mirror).
A test passes by reaching `<final id="pass">`.

```
make w3c-report                    # full report (W3C_ARGS=-v for INCOMPLETE/ERROR detail)
```

Current result: **154 / 156 runnable tests pass (98%)**, 0 errors. Only 3 tests are
skipped (`<script>` ecmascript bodies). The 2 remaining failures are narrow gaps:
inline `function(){...}` IIFEs in the expression evaluator, and using inline SCXML as a
data *value*.

The missing 2% is conformance of the *embedded scripting language*, not the
state-machine engine — a deliberate, reversible scope choice. See
[`why-98-percent-passing.md`](./why-98-percent-passing.md) for the full rationale.

Where the engine makes a **deliberate choice** at a corner of SCXML semantics — several
of which make this port *stricter* or more complete than upstream
`fulcrologic/statecharts` — those decisions are catalogued, with rationale and the test
that pins each, in the [behavior register](./docs/reference/behavior-register.md).

Driving the suite surfaced (and fixed) several real bugs in the port — most
notably **document order was numbered post-order instead of pre-order**, which had
silently reversed state entry/exit ordering; `<send>` with no target was routed to
the *internal* queue instead of the *external* one; and the same transition selected
from two parallel regions executed twice (the "optimally enabled set" must be a set).

## Install

The package has **zero runtime dependencies** and targets **Python ≥ 3.10**.

Install straight from GitHub with pip:

```bash
# latest on the main branch
pip install "git+https://github.com/avidrucker/statecharts-py.git"

# pinned to a released version (recommended — reproducible)
pip install "git+https://github.com/avidrucker/statecharts-py.git@v0.0.1"
```

To depend on it from another project, add one line to its `pyproject.toml`
(or `requirements.txt`):

```
statecharts @ git+https://github.com/avidrucker/statecharts-py.git@v0.0.1
```

For local development on statecharts itself, install it editable from a clone so
your edits take effect immediately:

```bash
git clone https://github.com/avidrucker/statecharts-py.git
cd statecharts-py
make install-dev          # editable, with pytest and the Postgres driver
```

Either way you import it as `statecharts`:

```python
import statecharts
```

## Quick start

```python
from statecharts import Session, statechart, state, on, handle, ops

chart = statechart({"initial": "idle"},
    state({"id": "idle"}, on("start", "working")),
    state({"id": "working"},
        handle("inc", lambda env, data: [ops.assign("n", data.get("n", 0) + 1)]),
        on("done", "idle")),
)

s = Session(chart)          # initialize() runs automatically
s.send("start")
s.send("inc").send("inc")
print(s.configuration)      # frozenset({'working'})
print(s.data["n"])          # 2
```

The core is functional — `Session` just wraps it:

```python
from statecharts import make_chart, make_env, initialize, process_event
env = make_env(make_chart(chart_root))
wm = initialize(env)                       # WorkingMemory (serializable)
wm = process_event(env, wm, "start")       # -> new WorkingMemory
```

## Architecture (the four seams)

| Seam | Protocol | Default impl | Swap it for |
|---|---|---|---|
| Data storage | `DataModel` | `LocalDataModel` (dict) | external/normalized store |
| Expression eval | `ExecutionModel` | `CallableExecutionModel` (host code, not sandboxed) | `EcmaExecutionModel` for JavaScript expressions from SCXML: parsed, never passed to `eval`. No limits on time or memory, so put your own around charts you don't trust. |
| Event delivery | `EventQueue` | `MemoryEventQueue` + `Clock` | durable / distributed queue |
| Step interface | `algorithm.process_event` | — | (the engine) |

## Run it

Every command (tests, conformance, benchmarks, mutation testing, examples) is a target in the
[`Makefile`](./Makefile): `make help` lists them, and CI runs nothing else apart from setting up Python.

```bash
make ci                            # what CI runs: test headers, pytest, W3C floor
make test-nodeps                   # full test suite, zero dependencies (RULES.md E1)
make w3c-report                    # W3C conformance report
make bench                         # throughput benchmark (BENCH_ARGS=--quick) — see bench/README.md
make mutate                        # mutation testing (needs pytest; see below)
```

### Test headers

Every test says why it exists in a header: the rule and its source, Given, When, Then, and the
defect it catches. `TESTING.md` defines it; `make test-headers` checks it, in CI
too. `scripts/test_matrix.py` records which planted bugs each test catches.

### Mutation testing

`scripts/mutate.py` plants one small bug at a time in `src/` and checks that a test fails, or that a W3C conformance
test ends differently (a bug that turns a FAIL into a PASS counts too). The same code always gives
the same bugs (2,447 now), in the same order, and the suite's own randomness is pinned. `make mutate MUTATE_ARGS="--sample
200 --seed 7"` tests a seeded sample, `MUTATE_ARGS="--files ecma.py"` one file and `SHARD=2/8` a fixed part. The bugs that no test catches yet are listed
in `scripts/mutation-baseline.txt`, and a run reports any that are new. Everything takes about 3.5 hours on two cores,
so the "mutation testing" workflow runs it on GitHub in 8 parts (about 15 minutes), only when started by hand. Set
`DATABASE_URL` and `REQUIRE_POSTGRES=1` locally to include the Postgres store.

### Examples

The [`examples/`](./examples/) folder has a runnable demo for every feature — each is
self-contained and needs no install. They're **numbered in a recommended reading
order** (core → structure → advanced); see [`examples/README.md`](./examples/README.md).

`make examples` runs them all, in this order:

- `01_payment_flow.py`: core: retries, timeout, guards
- `02_visualize.py`: Mermaid / Graphviz output
- `03_load_scxml.py`: load + run SCXML XML
- `04_async_traffic_light.py`: AsyncSession, real-time timers
- `05_durable_workflow.py`: SQLite durability across a restart
- `06_invoke_demo.py`: `<invoke>` child statechart
- `07_fulcro_store.py`: normalized store + actors/aliases

(`make test` runs the same `test_*` functions with pytest, as CI does.)

## Layout

```
src/statecharts/
  elements.py        # frozen-dataclass elements (states, transitions, executable content)
  chart.py           # builder DSL + indexed Chart (id->node, parent map, document order)
  events.py          # Event + dotted-prefix matching
  algorithm.py       # the W3C SCXML algorithm (the heart)
  working_memory.py  # serializable session value
  environment.py     # bundles chart + the four protocol impls
  protocols.py       # DataModel / ExecutionModel / EventQueue (typing.Protocol)
  data_model.py / execution_model.py / event_queue.py   # default impls
  ops.py             # data-model operations (assign/delete)
  convenience.py     # on / handle / choice / send_after
  simple.py          # Session facade
  ecma.py            # ECMAScript-subset execution model (for the W3C suite)
  invocations.py     # synchronous <invoke> child-statechart sessions
  aio.py             # AsyncSession: asyncio runtime (real-time delayed sends)
  store.py           # normalized store + actors/aliases (Fulcro-style app state)
  durable.py         # SQLite durable event queue + session store + DurableRuntime
  durable_postgres.py # Postgres backend: PostgresStore + PostgresRuntime (SKIP LOCKED lease)
  viz.py             # to_mermaid / to_dot chart renderers
  scxml/loader.py    # SCXML XML -> element tree
tests/
  test_*.py          # native engine tests + W3C smoke guard
  w3c/runner.py      # full W3C conformance runner
  w3c/cases/         # vendored W3C mandatory ecmascript tests
```
