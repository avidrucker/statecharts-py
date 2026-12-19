# Test headers

Every test states why it exists, in a header with fixed fields. A reader learns from the header
alone what rule the test enforces, where the rule comes from, what the test does, and what
breakage it detects. `scripts/check_test_headers.py` checks the format; CI runs it.

## Format

In Python the header is the test's docstring. In statecharts-rs it is the `///` comment of the
test. Fields come in this order, each on its own line, and a field may continue on lines
indented under it.

```python
def test_done_state_reaches_only_the_parent_of_a_final_state():
    """
    Rule: W3C SCXML 3.7, Appendix D enterStates. Entering a <final> child of a compound
      state MUST raise done.state.<that state>. It MUST NOT raise done.state for an
      ancestor further up that is compound.
    Given: a compound state outer, whose child inner starts in its final child f.
    When: the session starts.
    Then: done.state.inner is raised; done.state.outer is not.
    Kind: standard
    Catches: done.state raised for every ancestor of the final state, not only its parent.
    """
```

| Field | Required | Content |
|---|---|---|
| Rule | yes | The source of the rule, then the rule as a prescription (see "Wording") |
| Given | yes | The starting state: the chart, the data, the clock, the store |
| When | yes | One action: the event sent, the call made, the time advanced |
| Then | yes | What is observed after it, as concrete values |
| Kind | yes | One of `standard`, `project`, `regression`, `tooling` (below) |
| Catches | yes | The defect that makes this test fail (below) |

A test that runs one check over many cases (a table, every W3C chart, random charts) says so in
Given and When ("for each of the 159 W3C charts…"), and Then states what must hold for each.

### Kind

| Kind | The rule comes from | Rule cites |
|---|---|---|
| `standard` | The W3C SCXML recommendation (2015-09-01), or ECMAScript for the data model | the section, e.g. `W3C SCXML 6.2.4` or `ECMA-262 13.15` |
| `project` | A choice this project made where the standard is silent or leaves latitude: storage, timers, the Python API, error reporting | the doc that records it: a row of `docs/reference/behavior-register.md`, a guide section, `docs/open-questions.md`, or the docstring of a public function (`src/statecharts/convenience.py, send_after`) |
| `regression` | A bug that was found and fixed; the rule is the behavior the fix restored | the issue or PR, e.g. `#35` |
| `tooling` | The test harness, the benchmark, the W3C runner, the mutation scripts | the script or doc it guards |

When a regression test also enforces a standard rule, its Kind is `standard`, and the Rule
names both: `W3C SCXML 4.6; fixed in #35`.

### Catches

`Catches` names the defect in the code that makes this test fail, in words: "done.state raised
for every ancestor", not "the test fails". It is the test's reason to exist. A test whose
defect no other test detects is never deleted without a replacement.

`scripts/test_matrix.py` measures which planted bugs (from `scripts/mutate.py`) make each test
fail. Use it to choose the defect to name, and to check the claim:

    python3 scripts/test_matrix.py --files algorithm.py --out matrix.json
    python3 scripts/check_test_headers.py --matrix matrix.json

To ask only whether each test catches something, which is much faster (minutes, not hours),
run `python3 scripts/test_matrix.py --first --timeout 15`: for each test it tries the bugs on the
lines that the test runs, rarest lines first, and stops at the first that makes it fail.

With `--matrix`, the check lists every test that no planted bug makes fail. Such a test either
detects a defect that mutation does not plant (a wrong SQL statement, a missing file, a
regression from a past bug: say which), or it is a control arm, or it is a candidate to
strengthen or delete.

A control arm (a test named `test_control_…`) passes both before and after the fix that its
prove arm (`test_prove_…`) checks. Its Catches line says what it guards that the fix must keep,
for example "a fix that also stops delivering events to other sessions".

## Wording

The Rule line prescribes; Given, When and Then describe. Keep the two apart.

- **Rule** uses the keywords of [BCP 14](https://www.rfc-editor.org/info/bcp14) (RFC 2119,
  RFC 8174) in capitals, with their meanings there: MUST, MUST NOT, SHOULD, SHOULD NOT, MAY.
  A `standard` rule keeps the keyword the standard uses.
- **Given, When, Then** are in the present tense and say what is, with concrete values: state
  ids, event names, numbers, the exact error event. "The configuration is {p, a, x}", not "the
  right states are active".
- **When** holds one action. A test that needs two actions to show one rule puts the first in
  Given ("Given … after the event go").
- **Then** names everything the test asserts, and nothing it does not.

The check rejects these words in a header, because they hide what is meant: *correctly*,
*properly*, *as expected*, *works*, *handles* (as verbs; `work` and `handle` are also names here), *appropriate*, *should* in lower case, *etc.*,
*various*. Say instead what the result is.

## Names

The test name is the Then in a few words, as a statement: `test_an_ended_session_is_in_no_state`.
Prefixes `test_control_` and `test_prove_` mark the two arms of a red-green check (RULES F2).
