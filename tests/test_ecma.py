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
    assert exactly(js(src), want)


@each("src", ["", "1 +", "missing", "u.x", "(1", "1 2", "f(1)"])
def test_control_errors_stay_errors(src):
    assert error(src)


@each("src,want", [("typeof missing", "undefined"), ("![]", False), ("0 == ''", True), ("-1 % 1000", -1), ("0 in a", True), ("3 in a", False),
    ("String(a)", "1,2,3"), ("String(!1)", "false"), ("[] ? 1 : 2", 1), ("!{}", False), ("'1' + 1", "11"), ("1 + '1'", "11"),
    ("'5' * '2'", 10), ("'b' > 'a' ? 'y' : 'n'", "y"), ("s.length", 3), ("1 === true", False),
    ("'10' < 9", False), ("1/0", float("inf")), ("parseInt('12px')", 12), ("s.slice(1)", "bc"),
    ])
def test_prove_expressions_match_javascript(src, want):
    assert exactly(js(src), want)


@each("zero", ["Math.round(-0.2)", "Math.round(-0.5)", "Math.ceil(-0.5)", "Math.trunc(-0.5)", "Math.floor(-0)", "parseInt('-0')",
    "Math.min(0, -0)", "Math.min(-0, 0)", "-0", "0 * -1", "Number('-0')", "-4 % 2"])
def test_prove_negative_zero_keeps_its_sign(zero):
    assert js(f"1 / {zero}" if zero != "-4 % 2" else "1 / (-4 % 2)") == float("-inf") and js(f"String({zero})") == "0"


@each("zero", ["Math.round(0.2)", "Math.max(0, -0)", "Math.max(-0, 0)", "Math.abs(-0)", "parseInt('0')", "-0 + 0", "Math.floor(0.5)"])
def test_prove_other_zeros_are_positive(zero):
    assert js(f"1 / ({zero})") == float("inf")


def test_prove_a_number_too_large_for_a_double_is_infinite():
    assert js("parseInt('" + "9" * 400 + "')") == js("1e400") == float("inf")


def test_prove_random_expressions_match_node():
    """Needs Node. FUZZ_SEED and FUZZ_COUNT choose other expressions."""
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
    """SCP-C-058 (#41)."""
    assert error(ESCAPES[0])


@each("src", ESCAPES[1:])
def test_prove_no_expression_reaches_python(src):
    assert rejected_or_harmless(src), js(src)


@each("src,want", [("1 + 2", 3), ("n > 2", True), ("In('here')", True), ("o.k", 1)])
def test_control_ordinary_expressions_still_work(src, want):
    assert js(src) == want


@each("src", BLOCKED_BEFORE)
def test_control_payloads_that_never_worked(src):
    assert rejected_or_harmless(src), js(src)


def test_control_hostile_nesting_is_an_error_not_a_crash():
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
    assert js("'abc' == 'abc'") is True


@each("text", ["a&&b!c", "x||y", "a===b", "!", "typeof x", "a!==b", "&& ||"])
@each("quote", ["'", '"'])
def test_prove_operators_in_strings_are_kept(text, quote):
    assert js(f"{quote}{text}{quote}") == text


@each("text", ["// no comment", "/* nor this */"])
def test_control_comment_marks_in_strings_are_kept(text):
    assert js(f"'{text}'") == text


def test_prove_escaped_quotes():
    assert js(r"'it\'s && \"ok\"' + '\\'") == "it's && \"ok\"\\"
