# What went wrong

Mistakes made while working on this repo, oldest first. Each entry says what happened, what it caused, how
it was caught, how it was fixed, and what prevents it. A mistake gets its entry on the day it is found
(avidrucker/cross-repo-experiments#8). Ideas these entries suggest are in `docs/claude-ideas.md`. They are not rules, and none goes into `RULES.md`
unless Avi approves it.

To add one, copy the template at the end and give it the next number.

## WWG-1: A PR comment overcounted the mistakes it caught (2026-12-19)

- **What happened:** the results comment on PR #69 (test headers) gave a larger number of mistakes caught
  before commit than had actually been caught.
- **Effect:** a reader would have overrated how much the checks had found.
- **How it was caught:** recounting from the commit history.
- **Fix:** the comment was edited to say 8.
- **Prevention:** H2 in `RULES.md` (verify live state before asserting it). Claude's addition to it is idea 2
  in `docs/claude-ideas.md` (not approved).

## WWG-2: "#60" was read as #70 (2026-12-19)

- **What happened:** asked to merge "#60", I merged #70 (the baseline refresh). #60 had been merged days
  earlier, so #70 was the likely meaning.
- **Effect:** none. #70 was the PR waiting to merge. But the request was interpreted, not followed as
  written.
- **How it was caught:** I said so in the same reply.
- **Fix:** none needed.
- **Prevention:** idea 3 in `docs/claude-ideas.md` (not approved). This one was flagged in time.

## WWG-3: A pytest run without the source on its path (2026-12-23)

- **What happened:** while timing the suites, `python3 -m pytest` ran without `PYTHONPATH=src`, and finished
  in 0.98 s.
- **Effect:** none reported. The time was clearly wrong, so it was rerun before being used. With `src` on the
  path, 284 tests take 8 to 9 s with Postgres.
- **How it was caught:** 0.98 s for 284 tests was not believable, and its log showed import errors.
- **Fix:** reran with `PYTHONPATH=src`, as CI does.
- **Prevention:** F2 in `RULES.md` is close. Claude's extension of it is idea 4 in `docs/claude-ideas.md` (not approved).

## WWG-4: A missing driver looked like a Postgres failure (2026-12-23)

- **What happened:** with `REQUIRE_POSTGRES=1`, `test_pg_plays_every_scenario` failed with "Postgres
  unavailable". The server was running; `psycopg` was not installed in this environment.
- **Effect:** none reported. It was checked before being called a failure.
- **How it was caught:** `pg_ctl status` showed the server running, and `import psycopg` failed.
- **Fix:** installed `psycopg[binary]`: 284 passed.
- **Prevention:** idea 1 in `docs/claude-ideas.md` (not approved).

## Template

```
## WWG-N: <what went wrong, in a few words> (<date>)

- **What happened:**
- **Effect:**
- **How it was caught:**
- **Fix:**
- **Prevention:** <a rule in `RULES.md`, an idea in `docs/claude-ideas.md`, or why none is needed>
```
