"""Findings of an independent review of statecharts.ecma.

Each finding has ``control`` cases, which were right before the fix, and ``prove`` cases, which were wrong. The expected
values are what Node 22 gives; ``test_node_agrees`` checks every one of them against Node when Node is available.
"""
import json
import math
import os
import shutil
import subprocess
import sys


from statecharts import ecma
from statecharts.ecma import EcmaError, EcmaExecutionModel, js_eval

NODE = shutil.which("node") or ("/opt/node22/bin/node" if os.path.exists("/opt/node22/bin/node") else None)
VARS = {"n": 3, "s": "abc", "a": [1, 2, 3], "o": {"k": 1}, "e": "\U0001F600", "big": "9" * 4301}
THROW = object()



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

def js(src, **extra):
    try:
        return EcmaExecutionModel().run(None, {**VARS, **extra}, src)
    except EcmaError:
        return THROW


def same(got, want):
    if isinstance(want, float) and want != want:
        return isinstance(got, float) and got != got
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        return (_num(got) and got == want and math.copysign(1, got) == math.copysign(1, want))
    return got is want if want is THROW or isinstance(want, bool) else got == want and type(got) is type(want)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# (finding, arm, src, value Node gives)
CASES = [
    # F1: second arguments of string/array search methods are ignored
    ("F1", "control", "'abc'.startsWith('a')", True),
    ("F1", "prove", "'abc'.startsWith('b', 1)", True),
    ("F1", "control", "'abc'.endsWith('c')", True),
    ("F1", "prove", "'abc'.endsWith('a', 1)", True),
    ("F1", "control", "'abc'.includes('a')", True),
    ("F1", "prove", "'abc'.includes('a', 1)", False),
    ("F1", "control", "'abca'.indexOf('a')", 0),
    ("F1", "prove", "'abca'.indexOf('a', 1)", 3),
    ("F1", "control", "'abca'.lastIndexOf('a')", 3),
    ("F1", "prove", "'abca'.lastIndexOf('a', 2)", 0),
    ("F1", "control", "'a,b,c'.split(',')", ["a", "b", "c"]),
    ("F1", "prove", "'a,b,c'.split(',', 2)", ["a", "b"]),
    ("F1", "control", "[1, 2, 1].indexOf(1)", 0),
    ("F1", "prove", "[1, 2, 1].indexOf(1, 1)", 2),
    ("F1", "control", "[1, 2, 3].includes(1)", True),
    ("F1", "prove", "[1, 2, 3].includes(1, 1)", False),
    # F2: a non-BMP character rebuilt from its two halves is not equal to itself
    ("F2", "control", "e.length", 2),
    ("F2", "control", "e.slice(0, 2) === e", True),
    ("F2", "prove", "e[0] + e[1] === e", True),
    ("F2", "prove", "e.split('').join('') === e", True),
    ("F2", "prove", "(e.charAt(0) + e.charAt(1)).indexOf(e)", 0),
    # F3: -0 as an index of an array or string
    ("F3", "control", "a[0]", 1),
    ("F3", "control", "o[-0]", None),  # o has no key "0"
    ("F3", "prove", "a[-0]", 1),
    ("F3", "prove", "'abc'[-0]", "a"),
    ("F3", "prove", "-0 in a", True),
    ("F3", "prove", "a[Math.round(-0.2)]", 1),
    # F4: parseInt radix outside +-99 falls back to 10
    ("F4", "control", "parseInt('11', 37)", math.nan),
    ("F4", "control", "parseInt('11', 98)", math.nan),
    ("F4", "prove", "parseInt('11', 99)", math.nan),
    ("F4", "prove", "parseInt('11', 100)", math.nan),
    ("F4", "prove", "parseInt('11', 4294967298)", 3),
    # F5: parseInt of a long digit string hits Python's int digit limit
    ("F5", "control", "parseInt(big.slice(1))", math.inf),  # 4300 digits
    ("F5", "prove", "parseInt(big)", math.inf),  # 4301 digits
    # F6: JavaScript line terminators other than \n
    ("F6", "control", "1 // c\n+ 2", 3),
    ("F6", "prove", "1 // c\r+ 2", 3),
    ("F6", "prove", "1 // c\u2028+ 2", 3),
    ("F6", "control", "1\t+ 2", 3),
    ("F6", "prove", "1\x1c+ 2", THROW),  # not JS whitespace
    ("F6", "prove", "'a\rb'", THROW),  # a raw CR cannot be in a JS string
    ("F6", "prove", "'a\\\r\nb'", "ab"),  # line continuation with CRLF
    # F7: legacy octal forms are read as decimal / NUL
    ("F7", "control", "0o10", 8),
    ("F7", "prove", "010", 8),
    ("F7", "control", "'a\\0'", "a\0"),
    ("F7", "prove", "'a\\01'", "a\x01"),
    # F8: numeric keys in object literals, as JS writes them
    ("F8", "control", "({1e3: 1})['1000']", 1),
    ("F8", "prove", "({0x10: 1})['16']", 1),
    # F9: typeof of the supported globals
    ("F9", "control", "typeof parseInt", "function"),
    ("F9", "prove", "typeof Math", "object"),
    ("F9", "prove", "typeof Array", "function"),
    ("F9", "prove", "typeof Object", "function"),
    # F10: syntax that JavaScript rejects is accepted
    ("F10", "control", "1..toString()", "1"),
    ("F10", "prove", "1.toString()", THROW),
]


@each("finding,arm,src,want", CASES)
def test_matches_javascript(finding, arm, src, want):
    """
    Rule: W3C SCXML B.2; ECMA-262. An expression of the ECMAScript data model MUST evaluate to
      the value that ECMAScript defines; Node 22 serves as the reference.
    Given: the 53 cases in CASES, for findings F1 to F10 of the review: second arguments of
      search methods, non-BMP characters, -0 as an index, parseInt radix and long input, line
      terminators, legacy octal, numeric object keys, typeof of globals, 1.toString().
    When: each expression is evaluated with n, s, a, o, e and big in scope.
    Then: each gives the value in CASES (the same type, and the same sign for 0), or throws
      where Node throws.
    Kind: standard
    Catches: each of the 10 findings: a control case that changes with a fix, or a prove case
      that still differs from Node.
    """
    assert same(js(src), want), f"{src!r}: got {js(src)!r}, Node gives {want!r}"


def test_node_agrees():
    """
    Rule: the values in CASES MUST be the ones Node 22 gives, so that test_matches_javascript
      measures against ECMA-262 (W3C SCXML B.2) and not against this implementation.
    Given: Node (skipped without it; an error when REQUIRE_NODE is set).
    When: Node evaluates every expression in CASES with the same variables.
    Then: every value equals the expected one in CASES.
    Kind: standard
    Catches: an expected value written from this implementation's output instead of from Node.
    """
    if NODE is None:
        return _skip("Node not available")
    prog = r"""
const {cases, vars} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const f = c => { try { return {v: (0, eval)('(function(' + Object.keys(vars) + '){return (' + c + '\n)})')(...Object.values(vars))}; }
                 catch (x) { return {t: 1}; } };
const enc = r => r.t ? 'THROW' : typeof r.v === 'number' ? (r.v !== r.v ? 'NaN' : r.v === Infinity ? 'inf' : Object.is(r.v, -0) ? '-0' : r.v) : r.v === undefined ? null : r.v;
process.stdout.write(JSON.stringify(cases.map(c => enc(f(c)))));
"""
    srcs = [c[2] for c in CASES]
    out = subprocess.run([NODE, "-e", prog], input=json.dumps({"cases": srcs, "vars": VARS}), capture_output=True,
                         encoding="utf-8", check=True).stdout
    got = json.loads(out)

    def enc(v):
        if v is THROW:
            return "THROW"
        if _num(v) and v != v:
            return "NaN"
        if v == math.inf:
            return "inf"
        return v
    wrong = [(s, n, w) for s, n, (*_, w) in zip(srcs, got, CASES) if n != enc(w) and not (_num(n) and n == w)]
    assert not wrong


# F11: Object.keys on a host dict gives back non-string keys, which then do not index the dict.
def test_F11_control_object_keys_of_string_keys():
    """
    Rule: ECMA-262, Object.keys: o[Object.keys(o)[0]] MUST give the value of the
      first key of o.
    Given: o = {"k": 1}.
    When: o[Object.keys(o)[0]] is evaluated.
    Then: it is 1.
    Kind: standard
    Catches: a fix for F11 that breaks Object.keys on string keys (control arm).
    """
    assert js("o[Object.keys(o)[0]]") == 1


def test_F11_prove_object_keys_are_strings():
    """
    Rule: ECMA-262, Object.keys: Object.keys MUST return strings, so that they index
      the object.
    Given: h = {1: "x"}, a dict from Python with an int key.
    When: typeof Object.keys(h)[0] and h[Object.keys(h)[0]] are evaluated.
    Then: they are "string" and "x".
    Kind: standard
    Catches: Object.keys returning the int key, which then does not index h.
    """
    assert js("typeof Object.keys(h)[0]", h={1: "x"}) == "string"
    assert js("h[Object.keys(h)[0]]", h={1: "x"}) == "x"


# No test reached host objects that aren't plain data. With the check in _member removed, `g.__class__` gave the class.
class _Leaky:
    secret = "s"

    def __getattr__(self, k):
        return ("leak", k)


@each("src", ["g.secret", "g['__class__']", "g.x()", "String(g)", "d.__class__", "d.get", "t.__class__",
                                 "(t.upper)()", "t['format']", "l.append", "Object.keys(g)"])
def test_host_objects_stay_out_of_reach(src):
    """
    Rule: src/statecharts/ecma.py: an expression MUST NOT read attributes or methods of Python
      objects that are not plain data (dict, list, str, numbers, bool, None), including
      subclasses of dict, str and list.
    Given: g, an object whose __getattr__ answers anything; d, t and l, subclasses of dict, str
      and list.
    When: each of 11 expressions reads secret, __class__, get, upper, format, append or keys.
    Then: each throws or gives undefined.
    Kind: project
    Catches: a member check removed from ecma._member, so g.__class__ gives the class.
    """
    class D(dict):
        pass

    class T(str):
        pass

    class L(list):
        pass
    v = js(src, g=_Leaky(), d=D(k=1), t=T("x"), l=L([1]))
    assert v is THROW or v is None


def test_a_host_objects_class_stays_out_of_reach():
    """
    Rule: src/statecharts/ecma.py: reading __class__ of a host object MUST throw.
    Given: g, an object whose __getattr__ answers anything.
    When: typeof g.__class__ is evaluated.
    Then: it throws.
    Kind: project
    Catches: a member check that returns undefined for g.__class__ instead of refusing it.
    """
    assert js("typeof g.__class__", g=_Leaky()) is THROW
