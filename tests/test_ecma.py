"""The expression evaluator: JavaScript semantics, strings (#44, SCP-C-062), and no way out to Python (#41).

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
import json
import os
import shutil
import subprocess

from statecharts.ecma import EcmaError, EcmaExecutionModel


def _skip(reason: str) -> None:
    """Skip under pytest; a silent pass under run_tests.py, which has no pytest (RULES E1).
    With ``REQUIRE_NODE`` set (as in CI) a missing Node is a failure instead."""
    if os.environ.get("REQUIRE_NODE"):
        raise AssertionError(f"REQUIRE_NODE is set: {reason}")
    if "PYTEST_CURRENT_TEST" in os.environ:
        import pytest

        pytest.skip(reason)


def each(names, cases):
    """Run a test once for each case: pytest's parametrize, without needing pytest (RULES E1)."""
    names = names.split(",")

    def wrap(test):
        def run(**outer):
            for case in cases:
                args = dict(zip(names, case if len(names) > 1 else (case,)), **outer)
                try:
                    test(**args)
                except Exception as exc:
                    raise AssertionError(f"{args}: {exc!r}") from exc
        run.__name__, run.__doc__ = test.__name__, test.__doc__
        return run
    return wrap


VARS = {"n": 3, "s": "abc", "a": [1, 2, 3], "o": {"k": 1}, "u": None}


def js(src):
    """Evaluate the way a chart does, not through the inner function."""
    return EcmaExecutionModel().run(None, {**VARS, "_configuration": {"here"}}, src)


def error(src):
    try:
        js(src)
    except EcmaError:
        return True
    return False


def exactly(got, want):
    """Equal and of the same type: 3 is not 3.0 or True, because Python code sees the difference."""
    return got == want and type(got) is type(want)


@each("src,want", [("1 + 2 * 3", 7), ("n === 3 && s !== 'x'", True), ("!n", False), ("a.length", 3), ("o.k", 1),
    ("o['k']", 1), ("In('here')", True), ("typeof n", "number"), ("true + 1", 2), ("1 == true", True), ("'10' < '9'", True), ("a.slice(-1)", [3]),
    ("5 && 0 || 'd'", "d"), ("null == undefined", True), ("7 / 2", 3.5), ("6 / 2", 3), ("[1].concat([2])", [1, 2]),
    ("'a' + 'b'", "ab"), ("a.indexOf(2)", 1), ("a[1]", 2), ("Math.floor(2.5)", 2), ("n == 3 || missing", True)])
def test_control_expressions_that_were_right(src, want):
    """
    Rule: W3C SCXML B.2; ECMA-262. Each expression MUST evaluate to the value ECMAScript defines, with the Python
      type that matches it (3 is int, not 3.0 or True).
    Given: 22 expressions over n = 3, s = "abc", a = [1, 2, 3], o = {k: 1}: arithmetic,
      comparisons, In(), typeof, loose equality, slice, concat, indexOf, Math.floor.
    When: each is evaluated as a chart evaluates it.
    Then: each gives its value in the table, of the same type.
    Kind: standard
    Catches: a fix for the JavaScript semantics that breaks expressions which were right
      (control arm).
    """
    assert exactly(js(src), want)


@each("src", ["", "1 +", "missing", "u.x", "(1", "1 2", "f(1)"])
def test_control_errors_stay_errors(src):
    """
    Rule: W3C SCXML B.2; ECMA-262. An expression that is a syntax error, or reads an undeclared name or a property
      of undefined, MUST raise (an EcmaError, which a chart sees as error.execution).
    Given: "", "1 +", missing, u.x (u is null), "(1", "1 2" and f(1).
    When: each is evaluated.
    Then: each raises EcmaError.
    Kind: standard
    Catches: a fix that turns real errors into values (control arm).
    """
    assert error(src)


@each("src,want", [("typeof missing", "undefined"), ("![]", False), ("0 == ''", True), ("-1 % 1000", -1), ("0 in a", True), ("3 in a", False),
    ("String(a)", "1,2,3"), ("String(!1)", "false"), ("[] ? 1 : 2", 1), ("!{}", False), ("'1' + 1", "11"), ("1 + '1'", "11"),
    ("'5' * '2'", 10), ("'b' > 'a' ? 'y' : 'n'", "y"), ("s.length", 3), ("1 === true", False),
    ("'10' < 9", False), ("1/0", float("inf")), ("parseInt('12px')", 12), ("s.slice(1)", "bc"),
    ])
def test_prove_expressions_match_javascript(src, want):
    """
    Rule: W3C SCXML B.2; ECMA-262. Each expression MUST evaluate to the value ECMAScript defines.
    Given: 20 expressions where the evaluator used to differ from JavaScript: typeof of a
      missing name, truthiness of [] and {}, loose equality, %, in, String(), + with
      strings, * on strings, comparing a string with a number, 1/0, parseInt, slice.
    When: each is evaluated.
    Then: each gives its value in the table, of the same type.
    Kind: standard
    Catches: Python semantics leaking through: ![] is True in Python, -1 % 1000 is 999,
      "10" < 9 raises.
    """
    assert exactly(js(src), want)


@each("zero", ["Math.round(-0.2)", "Math.round(-0.5)", "Math.ceil(-0.5)", "Math.trunc(-0.5)", "Math.floor(-0)", "parseInt('-0')",
    "Math.min(0, -0)", "Math.min(-0, 0)", "-0", "0 * -1", "Number('-0')", "-4 % 2"])
def test_prove_negative_zero_keeps_its_sign(zero):
    """
    Rule: W3C SCXML B.2; ECMA-262. Each of these MUST give -0, which String() writes as "0".
    Given: 12 expressions such as Math.round(-0.2), Math.ceil(-0.5), Math.min(0, -0), 0 * -1,
      Number("-0") and -4 % 2.
    When: 1 / x and String(x) are evaluated for each.
    Then: 1 / x is -Infinity, and String(x) is "0".
    Kind: standard
    Catches: functions that return Python's 0 (an int, with no sign) where JavaScript gives -0.
    """
    assert js(f"1 / {zero}" if zero != "-4 % 2" else "1 / (-4 % 2)") == float("-inf") and js(f"String({zero})") == "0"


@each("zero", ["Math.round(0.2)", "Math.max(0, -0)", "Math.max(-0, 0)", "Math.abs(-0)", "parseInt('0')", "-0 + 0", "Math.floor(0.5)"])
def test_prove_other_zeros_are_positive(zero):
    """
    Rule: W3C SCXML B.2; ECMA-262. Each of these MUST give +0.
    Given: 7 expressions such as Math.round(0.2), Math.max(0, -0), Math.abs(-0), -0 + 0.
    When: 1 / x is evaluated for each.
    Then: it is +Infinity.
    Kind: standard
    Catches: a fix for -0 that gives -0 where JavaScript gives +0.
    """
    assert js(f"1 / ({zero})") == float("inf")


def test_prove_a_number_too_large_for_a_double_is_infinite():
    """
    Rule: W3C SCXML B.2; ECMA-262. A number beyond the range of a double MUST be Infinity.
    Given: a string of 400 nines, and the literal 1e400.
    When: parseInt of the string and the literal are evaluated.
    Then: both are float("inf").
    Kind: standard
    Catches: parseInt returning a Python int of unlimited size.
    """
    assert js("parseInt('" + "9" * 400 + "')") == js("1e400") == float("inf")


def test_prove_random_expressions_match_node():
    """
    Rule: W3C SCXML B.2; ECMA-262. Random expressions MUST evaluate to the values Node gives, or throw where Node
      throws.
    Given: Node (skipped without it; an error with REQUIRE_NODE); tests/ecma_gen.js makes
      10,000 expressions from seed 1216 (FUZZ_SEED and FUZZ_COUNT change them), more than 80%
      of which Node evaluates without throwing.
    When: each is evaluated here.
    Then: every value is equal to Node's (numbers compared as doubles), or both throw.
    Kind: standard
    Catches: any difference from JavaScript in the operators and functions the generator uses.
    """
    if not shutil.which("node"):
        return _skip("needs node")
    seed, count = int(os.environ.get("FUZZ_SEED", 1216)), int(os.environ.get("FUZZ_COUNT", 10000))
    out = subprocess.run(["node", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ecma_gen.js"), str(seed), str(count)],
                         capture_output=True, encoding="utf-8", check=True).stdout
    cases = [json.loads(line) for line in out.splitlines()]
    assert len(cases) == count and sum(c["ok"] for c in cases) > count * .8
    wrong = []
    for c in cases:
        try:
            got = enc(js(c["src"]))
        except EcmaError:
            got = "throw"
        want = c["val"] if c["ok"] else "throw"
        if not near(got, want):
            wrong.append((c["src"], want, got))
    assert not wrong, f"seed {seed}: {len(wrong)} of {count} differ, e.g. {sorted(wrong, key=lambda w: len(w[0]))[:5]}"


def enc(v):
    """The same encoding that jsgen.js uses."""
    if v is None:
        return "undefined"
    if isinstance(v, bool):
        return ["b", v]
    if isinstance(v, (int, float)):
        return ["n", "NaN" if v != v else "inf" if v == float("inf") else "-inf" if v == float("-inf") else float(v)]
    return ["s", v] if isinstance(v, str) else ["a", [enc(x) for x in v]]


def near(a, b):
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(near(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return float(a) == float(b)  # JSON writes a large whole number with digits that a double doesn't have
    return a == b


ESCAPES = [
    "[c for c in ().__class__.__base__.__subclasses__() if c.__name__=='catch_warnings'][0]()._module.__builtins__['__import__']('os').getcwd()",
    "s.__class__", "a.__class__.__mro__", "Math.__dict__", "String.__globals__", "In.__globals__",
    "In.__closure__", "s.format(1)", "s.__init__", "o.__class__", "(1).__class__", "lambda: 1", "[x for x in a]", 
    "a.__iadd__([1])", "n.real", "{**o}", "f'{n}'",
    "(x := 1)", 
]

BLOCKED_BEFORE = [
    "s['__class__']", "a['__len__']()", "__import__('os')", "eval('1')", "open('/etc/passwd')", "print(1)", "`${1}`", "a.append(1)", "globals()",
    "s.constructor.constructor('return 1')()", "Math['__loader__']",
]


def rejected_or_harmless(src):
    """JavaScript gives undefined for an unknown property, so that is fine too. Reaching a Python object is not."""
    try:
        v = js(src)
    except EcmaError:
        return True
    return v is None


def test_prove_the_sandbox_escape_is_closed():
    """
    Rule: #41 (claim SCP-C-058): an expression MUST NOT reach Python objects.
    Given: the known escape through ().__class__.__base__.__subclasses__() to __import__.
    When: it is evaluated.
    Then: it raises EcmaError.
    Kind: regression
    Catches: evaluation through Python's eval, or any path to dunder attributes.
    """
    assert error(ESCAPES[0])


@each("src", ESCAPES[1:])
def test_prove_no_expression_reaches_python(src):
    """
    Rule: #41: an expression MUST NOT be able to reach a Python object or Python syntax.
    Given: 17 attempts: dunder attributes of strings, lists, Math, String and In; str.format;
      lambda; comprehensions; {**o}; f-strings; :=; n.real.
    When: each is evaluated.
    Then: each raises EcmaError or gives undefined (None).
    Kind: regression
    Catches: an evaluator that passes Python syntax or attributes through.
    """
    assert rejected_or_harmless(src), js(src)


@each("src,want", [("1 + 2", 3), ("n > 2", True), ("In('here')", True), ("o.k", 1)])
def test_control_ordinary_expressions_still_work(src, want):
    """
    Rule: #41: closing the sandbox MUST NOT stop ordinary expressions.
    Given: 1 + 2, n > 2, In('here'), o.k.
    When: each is evaluated.
    Then: they give 3, True, True and 1.
    Kind: regression
    Catches: a sandbox that rejects valid expressions (control arm).
    """
    assert js(src) == want


@each("src", BLOCKED_BEFORE)
def test_control_payloads_that_never_worked(src):
    """
    Rule: #41: payloads that the old evaluator already refused MUST stay refused.
    Given: 11 payloads: s['__class__'], __import__('os'), eval, open, print, a template string,
      a.append, globals(), constructor.constructor, Math['__loader__'].
    When: each is evaluated.
    Then: each raises EcmaError or gives undefined (None).
    Kind: regression
    Catches: a rewrite of the evaluator that opens one of these (control arm).
    """
    assert rejected_or_harmless(src), js(src)


def test_control_hostile_nesting_is_an_error_not_a_crash():
    """
    Rule: src/statecharts/ecma.py: deeply nested or very long input MUST raise EcmaError, and
      MUST NOT crash the process or hit Python's recursion limit.
    Given: 50,000 "(", "[", "!", or "1+"; 50,000 "[0]"; and 300 levels of () and [].
    When: each is evaluated.
    Then: each raises EcmaError or gives a value; the 300-level ones raise EcmaError with
      "nested too deeply".
    Kind: project
    Catches: a parser without a depth limit, which overflows the stack.
    """
    for src in ("(" * 50_000, "[" * 50_000, "!" * 50_000 + "1", "-" * 3 + "1", "1+" * 50_000 + "1", "a" + "[0]" * 50_000):
        try:
            js(src)
        except EcmaError:
            pass
    # The parser's own limit stops deep nesting, well before Python's recursion limit would.
    for src in ("(" * 300 + "1" + ")" * 300, "[" * 300 + "]" * 300):
        try:
            js(src)
        except EcmaError as exc:
            assert "nested too deeply" in str(exc), exc
        else:
            raise AssertionError(f"{src[:20]}... was accepted")


def test_control_strings_without_operators():
    """
    Rule: ECMA-262: comparing two equal string literals MUST give true.
    Given: 'abc' == 'abc'.
    When: it is evaluated.
    Then: it is True.
    Kind: standard
    Catches: a fix for #44 that breaks plain string literals (control arm).
    """
    assert js("'abc' == 'abc'") is True


@each("text", ["a&&b!c", "x||y", "a===b", "!", "typeof x", "a!==b", "&& ||"])
@each("quote", ["'", '"'])
def test_prove_operators_in_strings_are_kept(text, quote):
    """
    Rule: ECMA-262; fixed in #44 (claim SCP-C-062). Operator characters inside a string
      literal MUST stay part of the string.
    Given: the texts a&&b!c, x||y, a===b, !, typeof x, a!==b, "&& ||", each in single and in
      double quotes.
    When: each literal is evaluated.
    Then: it gives the text unchanged.
    Kind: regression
    Catches: operators rewritten before the string is read (&& to "and"), which changes the text.
    """
    assert js(f"{quote}{text}{quote}") == text


@each("text", ["// no comment", "/* nor this */"])
def test_control_comment_marks_in_strings_are_kept(text):
    """
    Rule: ECMA-262: comment marks inside a string literal MUST stay part of the string.
    Given: '// no comment' and '/* nor this */'.
    When: each is evaluated.
    Then: it gives the text unchanged.
    Kind: standard
    Catches: comments stripped before the string is read (control arm for #44).
    """
    assert js(f"'{text}'") == text


def test_prove_escaped_quotes():
    """
    Rule: ECMA-262; fixed in #44. Escapes in a string literal MUST give the quote or backslash.
    Given: 'it\\'s && \\"ok\\"' + '\\\\' (as a raw string in the test).
    When: it is evaluated.
    Then: it gives it's && "ok"\\.
    Kind: regression
    Catches: an escaped quote that ends the string.
    """
    assert js(r"'it\'s && \"ok\"' + '\\'") == "it's && \"ok\"\\"
