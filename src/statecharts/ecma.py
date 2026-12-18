"""A small ECMAScript subset, for charts loaded from SCXML.

The W3C ecmascript tests embed JavaScript expressions in ``cond``/``expr`` attributes. They are
parsed here and evaluated by walking the result. Nothing is handed to Python's ``eval``, and an
expression can only touch plain data, so it cannot reach the interpreter.

Supported: literals, arrays, objects, member access, arithmetic, comparison, logic, ``?:``, ``in``,
``typeof``, ``In()``, ``Math``, and the common read-only string and array methods. Functions, regular
expressions, templates and assignments are not; using one is an :class:`EcmaError`, which a chart sees
as ``error.execution``.

Two differences from JavaScript: ``null`` and ``undefined`` are both ``None``, and arrays and objects
compare by content, because the engine builds system variables such as ``_event`` anew for each read.
"""
from __future__ import annotations

import math
import re
from decimal import Decimal
from functools import lru_cache
from typing import Any

#: Nesting limit, so hostile input cannot exhaust the stack.
MAX_DEPTH = 64


class EcmaError(Exception):
    pass


# --- Parser ------------------------------------------------------------------

_JS_SPACE = "\t\v\f \u00a0\ufeff\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u2028\u2029"
_TOKEN = re.compile(r"""
    (?P<space>[""" + _JS_SPACE + r"""]+|//[^\n\r\u2028\u2029]*|/\*.*?\*/)
  | (?P<num>0[xX][0-9a-fA-F]+|0[oO][0-7]+|0[bB][01]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(?![\w$])
  | (?P<str>'(?:[^'\\\n\r]|\\(?:\r\n|.))*'|"(?:[^"\\\n\r]|\\(?:\r\n|.))*")
  | (?P<name>[^\W\d][\w$]*|\$[\w$]*)
  | (?P<op>===|!==|==|!=|<=|>=|&&|\|\||\+\+|--|[-+*/%<>!?:.,()\[\]{}])
""", re.VERBOSE | re.DOTALL)
_ESCAPE = re.compile(r"\\(u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([0-3][0-7]{0,2}|[4-7][0-7]?)|\r\n|.)",
                     re.DOTALL)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v",
            "\n": "", "\r": "", "\r\n": "", "\u2028": "", "\u2029": ""}  # a backslash before a line end joins lines
_WORDS = {"true": True, "false": False, "null": None, "undefined": None, "NaN": math.nan, "Infinity": math.inf}
_RESERVED = frozenset("""await break case catch class const continue debugger default delete do else enum export extends
    finally for function if import instanceof let new return static super switch this throw try var void while with
    yield""".split())
_PRECEDENCE = {"||": 1, "&&": 2, "==": 3, "!=": 3, "===": 3, "!==": 3, "<": 4, "<=": 4, ">": 4, ">=": 4, "in": 4,
               "+": 5, "-": 5, "*": 6, "/": 6, "%": 6}


def _unescape(text: str) -> str:
    def one(m):
        code = m[2] or m[3] or m[4]
        if code:
            return chr(int(code, 16))
        if m[5]:  # legacy octal, as in '\0' and '\101'
            return chr(int(m[5], 8))
        if m[1] in "ux":
            raise EcmaError("invalid escape in a string")
        return _ESCAPES.get(m[1], m[1])
    out = _ESCAPE.sub(one, text)
    try:  # join surrogate pairs written as two \u escapes
        return out.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
    except UnicodeDecodeError:
        raise EcmaError("a lone surrogate in a string") from None


def _literal(text: str) -> Any:
    """The value of a number literal. A leading 0 makes the old octal form, as in sloppy JavaScript: 010 is 8, 019 is 19."""
    if text[:2].lower() in ("0x", "0o", "0b"):
        return _number(int(text, 0))
    if len(text) > 1 and text[0] == "0" and text[1].isdigit():
        if not text.isdigit():
            raise EcmaError(f"{text} is not a number")
        return _number(int(text, 8) if set(text) <= set("01234567") else int(text))
    return _number(float(text))


class _Parser:
    """Nodes are tuples. Chains (``a + b + c``, ``a.b.c``, ``!!a``) are flat lists, so only real
    nesting counts towards the depth limit."""

    def __init__(self, src: str):
        self.tokens, pos = [], 0
        while pos < len(src):
            m = _TOKEN.match(src, pos)
            if m is None:
                raise EcmaError(f"unexpected {src[pos]!r}")
            if m.lastgroup == "num" and src[m.end():m.end() + 1] == "." and m[0].isdigit():
                # JavaScript reads "1." as the number, so "1.toString()" is an error; "1..toString()" is fine.
                raise EcmaError(f"unexpected {src[m.end() + 1:m.end() + 2] or 'end'!r} after {m[0]}.")
            if m.lastgroup != "space":
                self.tokens.append((m.lastgroup, m[0]))
            pos = m.end()
        self.tokens.append(("end", "the end"))
        self.i = self.depth = 0

    def peek(self, *ops: str) -> bool:
        kind, text = self.tokens[self.i]
        return kind == "op" and text in ops

    def accept(self, *ops: str):
        if self.peek(*ops):
            self.i += 1
            return self.tokens[self.i - 1][1]
        return None

    def expect(self, op: str) -> None:
        if not self.accept(op):
            raise EcmaError(f"expected {op!r}, not {self.tokens[self.i][1]!r}")

    def program(self):
        node = self.expression()
        if self.tokens[self.i][0] != "end":
            raise EcmaError(f"unexpected {self.tokens[self.i][1]!r}")
        return node

    def expression(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise EcmaError("nested too deeply")
        node = self.binary(1)
        if self.accept("?"):
            yes = self.expression()
            self.expect(":")
            node = ("cond", node, yes, self.expression())
        self.depth -= 1
        return node

    def binary(self, level: int):
        if level > 6:
            return self.unary()
        first, rest = self.binary(level + 1), []
        while True:
            kind, text = self.tokens[self.i]
            if kind not in ("op", "name") or _PRECEDENCE.get(text) != level:
                break
            self.i += 1
            rest.append((text, self.binary(level + 1)))
        if not rest:
            return first
        return ("logic", rest[0][0], [first] + [r for _, r in rest]) if level < 3 else ("binary", first, rest)

    def unary(self):
        ops = []
        while True:
            op = self.accept("!", "-", "+")
            if not op and self.tokens[self.i] == ("name", "typeof"):
                self.i += 1
                op = "typeof"
            if not op:
                break
            ops.append(op)
        node = self.postfix()
        return ("unary", ops[::-1], node) if ops else node

    def postfix(self):
        node, links = self.primary(), []
        while True:
            if self.accept("."):
                kind, text = self.tokens[self.i]
                if kind != "name":
                    raise EcmaError(f"expected a name after '.', not {text!r}")
                self.i += 1
                links.append(("member", ("value", text)))
            elif self.accept("["):
                links.append(("member", self.expression()))
                self.expect("]")
            elif self.accept("("):
                links.append(("call", self.items(")")))
            else:
                return ("chain", node, links) if links else node

    def items(self, close: str) -> list:
        out = []
        while not self.accept(close):
            out.append(self.expression())
            if not self.peek(close):
                self.expect(",")
        return out

    def primary(self):
        kind, text = self.tokens[self.i]
        self.i += 1
        if kind == "num":
            return ("value", _literal(text))
        if kind == "str":
            return ("value", _unescape(text[1:-1]))
        if kind == "name":
            if text in _WORDS:
                return ("value", _WORDS[text])
            if text in _RESERVED:
                raise EcmaError(f"{text!r} is not supported")
            return ("name", text)
        if text == "(" and kind == "op":
            node = self.expression()
            self.expect(")")
            return node
        if text == "[" and kind == "op":
            return ("array", self.items("]"))
        if text == "{" and kind == "op":
            return ("object", self.fields())
        raise EcmaError(f"unexpected {text!r}")

    def fields(self) -> list:
        out = []
        while not self.accept("}"):
            kind, text = self.tokens[self.i]
            self.i += 1
            if kind not in ("name", "str", "num"):
                raise EcmaError(f"unexpected {text!r} in an object")
            key = _unescape(text[1:-1]) if kind == "str" else text if kind == "name" else to_string(_literal(text))
            self.expect(":")
            out.append((key, self.expression()))
            if not self.peek("}"):
                self.expect(",")
        return out


# --- Conversions -----------------------------------------------------------------

_SPACE = " \t\n\r\v\f\u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff" + "".join(map(chr, range(0x2000, 0x200B)))
_DECIMAL = re.compile(r"[+-]?(?:Infinity|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", re.ASCII)
_RADIX = re.compile(r"0(?:[xX][0-9a-fA-F]+|[oO][0-7]+|[bB][01]+)", re.ASCII)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _number(x: Any) -> Any:
    """JavaScript numbers are doubles. Whole ones are kept as ``int``, which is what Python code expects."""
    try:
        x = float(x)
    except OverflowError:
        return math.inf if x > 0 else -math.inf
    if x.is_integer() and abs(x) <= 2 ** 53 and not (x == 0 and math.copysign(1, x) < 0):
        return int(x)
    return x


def to_number(v: Any) -> Any:
    if isinstance(v, bool):
        return int(v)
    if _is_number(v):
        return _number(v)
    if v is None:
        return math.nan
    s = to_string(v).strip(_SPACE)
    if not s:
        return 0
    if _RADIX.fullmatch(s):
        return _number(int(s, 0))
    return _number(float(s)) if _DECIMAL.fullmatch(s) else math.nan


def to_string(v: Any) -> str:
    if isinstance(v, str):
        return v
    if v is None:
        return "undefined"
    if isinstance(v, bool):
        return "true" if v else "false"
    if _is_number(v):
        return _number_to_string(_number(v))
    if isinstance(v, (list, tuple)):
        return _join(v, ",")
    if isinstance(v, dict):
        return "[object Object]"
    raise EcmaError(f"cannot use a {type(v).__name__} in an expression")


def _number_to_string(x: Any) -> str:
    if x != x:
        return "NaN"
    if x in (math.inf, -math.inf):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "0"
    sign, digits, exponent = Decimal(repr(x)).normalize().as_tuple()
    text, point = "".join(map(str, digits)), len(digits) + exponent
    if point > 21 or point < -5:
        mantissa = text[0] + ("." + text[1:] if len(text) > 1 else "")
        out = f"{mantissa}e{'+' if point > 0 else '-'}{abs(point - 1)}"
    elif point <= 0:
        out = "0." + "0" * -point + text
    elif exponent >= 0:
        out = text + "0" * exponent
    else:
        out = text[:point] + "." + text[point:]
    return "-" + out if sign else out


def _join(items, sep: str) -> str:
    return sep.join("" if x is None else to_string(x) for x in items)


def truthy(v: Any) -> bool:
    if v is None or isinstance(v, (bool, str)):
        return bool(v)
    return v == v and v != 0 if _is_number(v) else True


def _primitive(v: Any) -> Any:
    return v if v is None or isinstance(v, (bool, str, int, float)) else to_string(v)


def _strict_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return a is b
    if isinstance(a, str) and isinstance(b, str):
        return a == b or _paired(a) == _paired(b)
    if _is_number(a) and _is_number(b):
        return a == b
    return not isinstance(a, (int, float, str)) and not isinstance(b, (int, float, str)) and a == b


def _loose_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is b
    simple = (bool, int, float, str)
    if isinstance(a, simple) != isinstance(b, simple):
        a, b = _primitive(a), _primitive(b)
    elif not isinstance(a, simple):
        return a == b
    return _strict_eq(a, b) if isinstance(a, str) and isinstance(b, str) else to_number(a) == to_number(b)


def _units(s: str) -> bytes:
    """JavaScript strings are UTF-16: two bytes for each position."""
    return s.encode("utf-16-le", "surrogatepass")


def _text(units: bytes) -> str:
    return units.decode("utf-16-le", "surrogatepass")


def _paired(s: str) -> str:
    """``s`` with each high and low half of a UTF-16 pair joined into one character, as JavaScript sees them."""
    return _text(_units(s)) if any("\ud800" <= c <= "\udfff" for c in s) else s


def _find(hay: bytes, needle: bytes, start: int) -> int:
    """The first UTF-16 position at or after ``start`` where ``needle`` is, or -1."""
    i = hay.find(needle, 2 * start)
    while i % 2 and i != -1:
        i = hay.find(needle, i + 1)
    return -1 if i < 0 else i // 2


def _rfind(hay: bytes, needle: bytes, start: int) -> int:
    """The last UTF-16 position at or before ``start`` where ``needle`` is, or -1."""
    i = hay.rfind(needle, 0, 2 * start + len(needle))
    while i % 2 and i != -1:
        i = hay.rfind(needle, 0, i + len(needle) - 1)
    return -1 if i < 0 else i // 2


def _uint32(v: Any) -> int:
    n = to_number(v)
    return 0 if n != n or n in (math.inf, -math.inf) else int(n) % 2 ** 32


def _int32(v: Any) -> int:
    n = _uint32(v)
    return n - 2 ** 32 if n >= 2 ** 31 else n


# --- Operators and methods ----------------------------------------------------------

def _divide(x, y):
    if x != x or y != y or (y == 0 and x == 0):
        return math.nan
    return math.copysign(math.inf, x) * math.copysign(1, y) if y == 0 else x / y


def _remainder(x, y):
    return math.nan if y == 0 or x in (math.inf, -math.inf) else math.fmod(x, y)


_ARITHMETIC = {"-": lambda x, y: x - y, "*": lambda x, y: x * y, "/": _divide, "%": _remainder}
_COMPARE = {"<": lambda x, y: x < y, "<=": lambda x, y: x <= y, ">": lambda x, y: x > y, ">=": lambda x, y: x >= y}


def _binary(op: str, a: Any, b: Any) -> Any:
    if op in ("==", "!="):
        return _loose_eq(a, b) == (op == "==")
    if op in ("===", "!=="):
        return _strict_eq(a, b) == (op == "===")
    if op == "in":
        if isinstance(b, dict):
            return _has(b, a)
        if isinstance(b, (list, tuple)):
            return to_string(a) == "length" or _index(a, len(b)) is not None
        raise EcmaError("'in' needs an object or an array")
    if op in _ARITHMETIC:
        return _number(_ARITHMETIC[op](float(to_number(a)), float(to_number(b))))
    a, b = _primitive(a), _primitive(b)
    if op == "+":
        if isinstance(a, str) or isinstance(b, str):
            return _paired(to_string(a) + to_string(b))
        return _number(float(to_number(a)) + float(to_number(b)))
    if isinstance(a, str) and isinstance(b, str):
        return _COMPARE[op](a.encode("utf-16-be", "surrogatepass"), b.encode("utf-16-be", "surrogatepass"))
    return _COMPARE[op](to_number(a), to_number(b))


def _index(key: Any, length: int):
    """The position that ``key`` stands for, or None. As in JavaScript, the key counts by its name: ``a[-0]`` and
    ``a['1']`` are elements, ``a['01']``, ``a[true]`` and ``a['']`` are not."""
    name = key if isinstance(key, str) else to_string(key)
    if 0 < len(name) <= 16 and name.isdigit() and name.isascii() and (name == "0" or name[0] != "0"):
        n = int(name)
        return n if n < length else None
    return None


def _lookup(d: dict, key: Any) -> Any:
    """``d[key]``, by the key's name as in JavaScript. A host dict may have keys that aren't strings, such as 1."""
    name = to_string(key)
    if name in d:
        return d[name]
    return next((v for k, v in d.items() if not isinstance(k, str) and to_string(k) == name), None)


def _has(d: dict, key: Any) -> bool:
    name = to_string(key)
    return name in d or any(not isinstance(k, str) and to_string(k) == name for k in d)


def _member(obj: Any, key: Any) -> Any:
    if obj is None:
        raise EcmaError(f"cannot read {to_string(key)!r} of undefined")
    if isinstance(obj, dict):
        return _lookup(obj, key)
    if isinstance(obj, (list, tuple)):
        if key == "length":
            return len(obj)
        i = _index(key, len(obj))
        return None if i is None else obj[i]
    if isinstance(obj, str):
        units = _units(obj)
        if key == "length":
            return len(units) // 2
        i = _index(key, len(units) // 2)
        return None if i is None else _text(units[2 * i:2 * i + 2])
    if isinstance(obj, (bool, int, float)):
        return None
    raise EcmaError(f"cannot read a property of a {type(obj).__name__}")


def _integer(v: Any, default: int, length: int) -> int:
    """A position argument, cut to ``-length..length``."""
    if v is None:
        return default
    n = to_number(v)
    return 0 if n != n else int(max(-length, min(length, n)))


def _slice(length: int, args) -> slice:
    def at(i, default):
        n = _integer(args[i] if len(args) > i else None, default, length)
        return n + length if n < 0 else n
    start = at(0, 0)
    return slice(start, max(start, at(1, length)))


def _string_method(s: str, name: str, args: list) -> Any:
    arg = to_string(args[0]) if args else "undefined"
    second = args[1] if len(args) > 1 else None
    simple = {"toString": lambda: s, "toUpperCase": s.upper, "toLowerCase": s.lower, "trim": lambda: s.strip(_SPACE),
              "concat": lambda: _paired(s + "".join(map(to_string, args)))}
    if name in simple:
        return simple[name]()
    units = _units(s)
    length = len(units) // 2
    needle = _units(arg)
    if name in ("indexOf", "includes"):
        at = _find(units, needle, max(0, _integer(second, 0, length)))
        return at >= 0 if name == "includes" else at
    if name == "lastIndexOf":
        n = to_number(second) if second is not None else math.nan
        start = length if n != n else max(0, _integer(n, length, length))
        return _rfind(units, needle, start)
    if name == "startsWith":
        start = max(0, _integer(second, 0, length))
        return units[2 * start:2 * start + len(needle)] == needle
    if name == "endsWith":
        end = max(0, _integer(second, length, length))
        return 2 * end >= len(needle) and units[2 * end - len(needle):2 * end] == needle
    if name == "charAt":
        n = to_number(args[0] if args else 0)
        n = 0 if n != n else n
        if not -1 < n < length:
            return ""
        return _text(units[2 * int(n):2 * int(n) + 2])
    if name == "slice":
        cut = _slice(length, args)
        return _text(units[2 * cut.start:2 * cut.stop])
    if name == "substring":  # clamps negatives to zero and swaps reversed bounds
        a = max(0, _integer(args[0] if args else None, 0, length))
        b = max(0, _integer(args[1] if len(args) > 1 else None, length, length))
        return _text(units[2 * min(a, b):2 * max(a, b)])
    if name == "split":
        limit = 2 ** 32 - 1 if second is None else _uint32(second)
        if not args or args[0] is None:
            return [s][:limit]
        if arg == "":
            return [_text(units[i:i + 2]) for i in range(0, min(len(units), 2 * limit), 2)]
        return s.split(arg)[:limit]
    raise EcmaError(f"String.{name} is not supported")


def _array_method(a, name: str, args: list) -> Any:
    target = args[0] if args else None
    if name == "concat":
        out = list(a)
        for x in args:
            out.extend(x) if isinstance(x, (list, tuple)) else out.append(x)
        return out
    if name == "slice":
        return list(a[_slice(len(a), args)])
    start = _integer(args[1] if len(args) > 1 else None, 0, len(a))
    start = max(0, start + len(a) if start < 0 else start)
    if name == "indexOf":
        return next((i for i in range(start, len(a)) if _strict_eq(a[i], target)), -1)
    if name == "includes":
        return any(_strict_eq(x, target) or (x != x and target != target) for x in a[start:])
    if name in ("join", "toString"):
        return _paired(_join(a, "," if name == "toString" or target is None else to_string(target)))
    raise EcmaError(f"Array.{name} is not supported")


def _whole(f):
    # The sign survives, also of a zero: Math.round(-0.2) is -0
    return lambda x: x if x != x or x in (math.inf, -math.inf) else math.copysign(f(x), x)


def _extreme(choose, empty):
    def key(x):  # -0 is less than 0
        return x, math.copysign(1, x)
    return lambda *xs: math.nan if any(x != x for x in xs) else choose(xs, default=empty, key=key)


_MATH = {"abs": abs, "floor": _whole(math.floor), "ceil": _whole(math.ceil), "trunc": _whole(math.trunc),
         "round": _whole(lambda x: math.floor(x) + (x - math.floor(x) >= 0.5)),  # halves go up
         "sqrt": lambda x: math.sqrt(x) if x >= 0 else math.nan,
         "min": _extreme(min, math.inf), "max": _extreme(max, -math.inf)}


def _parse_int(v: Any = None, radix: Any = None) -> Any:
    s = to_string(v).lstrip(_SPACE)
    sign = -1 if s[:1] == "-" else 1
    s = s[1:] if s[:1] in ("+", "-") and s else s
    base = _int32(radix)
    if base in (0, 16) and s[:2] in ("0x", "0X"):
        s, base = s[2:], 16
    base = base or 10
    if not 2 <= base <= 36:
        return math.nan
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"[:base]
    end = next((i for i, c in enumerate(s) if c.lower() not in digits or not c.isascii()), len(s))
    if not end:
        return math.nan
    digits = s[:end].lstrip("0") or "0"
    if len(digits) * math.log2(base) > 1100:  # beyond the largest double; Python also refuses huge digit strings
        return math.copysign(math.inf, sign)
    return _number(math.copysign(_number(int(digits, base)), sign))


def _parse_float(v: Any = None) -> Any:
    m = _DECIMAL.match(to_string(v).lstrip(_SPACE))
    return _number(float(m[0])) if m else math.nan


_FUNCTIONS = {"String": lambda v="": to_string(v), "Number": lambda v=0: to_number(v), "Boolean": lambda v=None: truthy(v),
              "parseInt": _parse_int, "parseFloat": _parse_float,
              "isNaN": lambda v=None: (lambda n: n != n)(to_number(v))}
_STATIC = {("Array", "isArray"): lambda v=None: isinstance(v, (list, tuple)),
           ("Object", "keys"): lambda v: [to_string(k) for k in v] if isinstance(v, dict) else [str(i) for i in range(len(v))]}


# --- Evaluation ------------------------------------------------------------------------

class _Evaluator:
    def __init__(self, variables: dict, In):
        self.variables, self.In = variables, In

    def run(self, node) -> Any:
        return getattr(self, "on_" + node[0])(*node[1:])  # node[0] comes from the parser, never from the source

    def on_value(self, v):
        return v

    def on_name(self, name):
        if name in self.variables:
            return self.variables[name]
        raise EcmaError(f"{name} is not defined")

    def on_array(self, items):
        return [self.run(i) for i in items]

    def on_object(self, fields):
        return {k: self.run(v) for k, v in fields}

    def on_cond(self, test, yes, no):
        return self.run(yes if truthy(self.run(test)) else no)

    def on_logic(self, op, items):
        for item in items:
            v = self.run(item)
            if truthy(v) == (op == "||"):
                break
        return v

    def on_binary(self, first, rest):
        v = self.run(first)
        for op, node in rest:
            v = _binary(op, v, self.run(node))
        return v

    def on_unary(self, ops, node):
        if ops[0] == "typeof" and node[0] == "name" and node[1] not in self.variables:
            v = ("function" if node[1] in _FUNCTIONS or node[1] in ("Array", "Object") or node[1] == "In" and self.In
                 else "object" if node[1] == "Math" else "undefined")
            ops = ops[1:]
        else:
            v = self.run(node)
        for op in ops:
            v = not truthy(v) if op == "!" else _typeof(v) if op == "typeof" else _number(-float(to_number(v))) if op == "-" else to_number(v)
        return v

    def on_chain(self, node, links):
        """``a.b[c](d)``. A method is looked up by name here, never on the Python object."""
        i, name = 0, node[1] if node[0] == "name" and node[1] not in self.variables else None
        if name is not None:
            v, i = self.builtin(name, links)
        else:
            v = self.run(node)
        while i < len(links):
            kind, arg = links[i]
            if kind == "call":  # a function that the host put into the data
                if not callable(v):
                    raise EcmaError("not a function")
                v = v(*[self.run(a) for a in arg])
            elif i + 1 < len(links) and links[i + 1][0] == "call":
                key = to_string(self.run(arg))
                v = self.method(v, key, [self.run(a) for a in links[i + 1][1]])
                i += 1
            else:
                v = _member(v, self.run(arg))
            i += 1
        return v

    def builtin(self, name, links):
        """``f(..)``, ``Math.f(..)`` and the like. Returns the value and how many links it used."""
        if links[0][0] == "call":
            f = self.In if name == "In" else _FUNCTIONS.get(name)
            if f is None:
                raise EcmaError(f"{name} is not a function")
            args = [self.run(a) for a in links[0][1]]
            return bool(f(*map(to_string, args[:1]))) if name == "In" else f(*args[:2 if name == "parseInt" else 1]), 1
        key = self.run(links[0][1])
        if name == "Math" and key == "PI":
            return math.pi, 1
        if len(links) > 1 and links[1][0] == "call":
            args = [self.run(a) for a in links[1][1]]
            if name == "Math" and key in _MATH:
                numbers = [to_number(a) for a in args]
                return _number(_MATH[key](*(numbers if key in ("min", "max") else (numbers + [math.nan])[:1]))), 2
            if (name, key) in _STATIC:
                return _STATIC[name, key](*args[:1]), 2
        raise EcmaError(f"{name} is not defined" if name not in ("Math", "Array", "Object") else f"{name}.{key} is not supported")

    def method(self, v, name, args):
        if isinstance(v, str):
            return _string_method(v, name, args)
        if isinstance(v, (list, tuple)):
            return _array_method(v, name, args)
        if isinstance(v, dict) and callable(v.get(name)):
            return v[name](*args)
        if isinstance(v, dict) and name == "hasOwnProperty":
            return bool(args) and to_string(args[0]) in v
        if name == "toString" and isinstance(v, (bool, int, float, dict)) and not args:
            return to_string(v)
        raise EcmaError(f"no method {name!r} on {_typeof(v)}")


def _typeof(v: Any) -> str:
    if v is None:
        return "undefined"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, str):
        return "string"
    return "number" if _is_number(v) else "function" if callable(v) else "object"


@lru_cache(maxsize=1024)
def _parse(src: str):
    return _Parser(src).program()


def js_eval(src: str, variables: dict, In=None) -> Any:
    """Evaluate an expression. Every failure is an :class:`EcmaError`."""
    try:
        return _Evaluator(variables, In).run(_parse(src))
    except EcmaError as exc:
        raise EcmaError(f"{src[:200]!r}: {exc}") from None
    except Exception as exc:  # noqa: BLE001  (e.g. a host function that raised)
        raise EcmaError(f"{src[:200]!r}: {exc}") from exc


_SYSTEM_VARIABLES = ("_event", "_name", "_sessionid", "_ioprocessors")


class EcmaExecutionModel:
    """Evaluates strings as JavaScript expressions, and calls callables.

    A string can only reach the data of its session. A callable is code of the host application, and
    runs as ordinary Python without any sandbox, like with the default ``CallableExecutionModel``.
    """

    def run(self, env: Any, data: dict, expr: Any) -> Any:
        if callable(expr):
            return expr(env, data)
        if isinstance(expr, str):
            variables = {k: v for k, v in data.items() if not k.startswith("_") or k in _SYSTEM_VARIABLES}
            config = data.get("_configuration", frozenset())
            return js_eval(expr, variables, In=lambda sid: sid in config)
        return expr
