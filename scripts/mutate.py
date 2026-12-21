#!/usr/bin/env python3
"""Mutation testing: plant one small bug at a time in src/ and check that a test fails.

Repeatable: the same code always gives the same list of bugs, in the same order, and each
one is tested against the same suite. Nothing is random unless you ask for a sample, and a
sample is picked with a seed. The test suite's own randomness is pinned too
(PYTHONHASHSEED=0, the fixed default FUZZ_SEED).

    python3 scripts/mutate.py                      # every bug, compared with the baseline
    python3 scripts/mutate.py --files ecma.py      # only files whose path contains this
    python3 scripts/mutate.py --sample 200 --seed 7
    python3 scripts/mutate.py --shard 2/8          # every 8th bug from the 2nd: the same part
                                                   # every time, to split a run between machines
    python3 scripts/mutate.py --out survivors.txt  # also write this run's survivors to a file
    python3 scripts/mutate.py --list               # just list the bugs
    python3 scripts/mutate.py --update-baseline    # accept the current survivors

A bug "survives" when the whole suite still passes with it, and every W3C conformance test
(tests/w3c) ends as it does without the bug: PASS, FAIL, SKIP or ERROR alike. The survivors of the last full
run are in scripts/mutation-baseline.txt. A run reports the survivors that are new and the
ones that are now caught, and exits with 3 if there are new ones (2 if the suite fails without
any bug; other codes are crashes). Survivors are named by
file, kind, the code before and after, and which occurrence of that change in the file it
is, so line numbers that move don't change them.

Set DATABASE_URL (and REQUIRE_POSTGRES=1) to include the Postgres tests, which matters for
durable_postgres.py. Needs pytest. Takes about an hour for everything on two cores.
"""
import argparse
import ast
import copy
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "statecharts")
BASELINE = os.path.join(ROOT, "scripts", "mutation-baseline.txt")
SKIP_FILES = ("__init__.py", "protocols.py")

COMPARE = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt,
           ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
           ast.In: ast.NotIn, ast.NotIn: ast.In}
ARITH = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
         ast.FloorDiv: ast.Mult, ast.Mod: ast.FloorDiv}


def _ignored(tree):
    """Nodes inside log calls, f-strings and docstrings: changing them only changes text."""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr) or (
                isinstance(n, ast.Call) and "logger" in ast.unparse(n.func)):
            out |= {id(x) for x in ast.walk(n)}
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = n.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                out |= {id(x) for x in ast.walk(body[0])}
    return out


def _changes(node):
    """(kind, replacement node) for each bug that can be planted at this node."""
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in COMPARE:
        m = copy.deepcopy(node)
        m.ops[0] = COMPARE[type(node.ops[0])]()
        yield "compare", m
    elif isinstance(node, ast.BinOp) and type(node.op) in ARITH:
        m = copy.deepcopy(node)
        m.op = ARITH[type(node.op)]()
        yield "arith", m
    elif isinstance(node, ast.BoolOp):
        m = copy.deepcopy(node)
        m.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        yield "and/or", m
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield "drop not", copy.deepcopy(node.operand)
    elif isinstance(node, (ast.If, ast.While)) and not isinstance(node.test, ast.Constant):
        yield "condition true", ast.Constant(True)
        if isinstance(node, ast.If):
            yield "condition false", ast.Constant(False)
    elif isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None):
        yield "return None", ast.Return(None)
    elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        yield "drop call", ast.Pass()
    elif isinstance(node, ast.Constant) and type(node.value) is bool:
        yield "flip bool", ast.Constant(not node.value)
    elif isinstance(node, ast.Constant) and type(node.value) is int:
        yield "constant + 1", ast.Constant(node.value + 1)


def _span(src, node):
    lines = src.split("\n")
    start = sum(len(x) + 1 for x in lines[:node.lineno - 1]) + len(
        lines[node.lineno - 1].encode()[:node.col_offset].decode())
    end = sum(len(x) + 1 for x in lines[:node.end_lineno - 1]) + len(
        lines[node.end_lineno - 1].encode()[:node.end_col_offset].decode())
    return start, end


def mutants(only=None):
    """Every bug, in a fixed order: (key, path, line, mutated source)."""
    out = []
    for dirpath, dirs, files in os.walk(SRC):
        dirs.sort()
        for f in sorted(files):
            path = os.path.join(dirpath, f)
            rel = os.path.relpath(path, ROOT)
            if not f.endswith(".py") or f in SKIP_FILES or (only and not any(o in rel for o in only)):
                continue
            src = open(path, encoding="utf-8").read()
            tree = ast.parse(src)
            ignored = _ignored(tree)
            seen = Counter()
            parent = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
            nodes = sorted((n for n in ast.walk(tree) if hasattr(n, "lineno") and id(n) not in ignored),
                           key=lambda n: (n.lineno, n.col_offset, -n.end_lineno, -n.end_col_offset))
            for node in nodes:
                for kind, repl in _changes(node):
                    target = node.test if kind.startswith("condition") else node
                    start, end = _span(src, target)
                    before = src[start:end]
                    after = ast.unparse(repl)
                    if kind in ("compare", "arith", "and/or", "drop not"):
                        after = "(" + after + ")"
                    new = src[:start] + after + src[end:]
                    try:
                        compile(new, path, "exec")
                    except SyntaxError:
                        continue
                    # A literal is named with the code around it on its line, so the name says where.
                    shown = target
                    if kind in ("flip bool", "constant + 1"):
                        up = parent.get(id(target))
                        while up is not None and getattr(up, "lineno", None) == target.lineno \
                                and getattr(up, "end_lineno", None) == target.lineno:
                            shown = up
                            up = parent.get(id(up))
                    a0, b0 = _span(src, shown)
                    was = src[a0:b0]
                    now = new[a0:b0 + len(after) - (end - start)]
                    short = " ".join(was.split())[:70] + " -> " + " ".join(now.split())[:70]
                    seen[(kind, short)] += 1
                    key = f"{rel} {kind} #{seen[(kind, short)]}: {short}"
                    out.append((key, rel, target.lineno, new))
    return out


def _env():
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
    env.pop("FUZZ_SEED", None)
    env.pop("FUZZ_COUNT", None)
    return env


#: Prints each W3C test's name and how it ended, one per line.
_W3C = ("import contextlib, io, os, sys; sys.path.insert(0, os.path.join('tests', 'w3c')); import runner\n"
        "with contextlib.redirect_stdout(io.StringIO()): results = runner.run_all()\n"
        "print('\\n'.join(f'{r.name} {r.status}' for r in results))")


def _w3c(cwd, timeout):
    """Each W3C test's result, or "timeout"."""
    try:
        r = subprocess.run([sys.executable, "-c", _W3C], cwd=cwd, env=_env(), capture_output=True,
                           timeout=timeout, text=True)
        return r.stdout if r.returncode == 0 else f"exit {r.returncode}"
    except subprocess.TimeoutExpired:
        return "timeout"


def _suite(cwd, timeout, w3c=None):
    """0 when the tests pass and, if ``w3c`` is given, every W3C test ends as in ``w3c``."""
    cmd = [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
           "tests"]
    try:
        r = subprocess.run(cmd, cwd=cwd, env=_env(), capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout"
    if r.returncode != 0 or w3c is None:
        return r.returncode
    got = _w3c(cwd, timeout)
    return 0 if got == w3c else ("timeout" if got == "timeout" else "w3c")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--files", nargs="*", help="only files whose path contains one of these")
    ap.add_argument("--sample", type=int, help="test only this many bugs, picked with --seed")
    ap.add_argument("--seed", type=int, default=1216)
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--shard", help="k/n: only every n-th bug, starting with the k-th")
    ap.add_argument("--out", help="also write this run's survivors to this file")
    ap.add_argument("--list", action="store_true", help="list the bugs and stop")
    ap.add_argument("--update-baseline", action="store_true")
    a = ap.parse_args()

    todo = mutants(a.files)
    if a.sample:
        todo = sorted(random.Random(a.seed).sample(todo, min(a.sample, len(todo))), key=lambda m: m[0])
    if a.shard:
        k, n = map(int, a.shard.split("/"))
        todo = todo[k - 1::n]
    if a.list:
        for key, *_ in todo:
            print(key)
        print(f"{len(todo)} bugs", file=sys.stderr)
        return 0

    workdirs = []
    for i in range(a.jobs):
        d = os.path.join(tempfile.mkdtemp(prefix=f"mutate{i}_"), "repo")
        shutil.copytree(ROOT, d, ignore=shutil.ignore_patterns(
            ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "*.egg-info", "build", "dist"))
        workdirs.append(d)

    started = time.time()
    if _suite(workdirs[0], 1800) != 0:
        print("The suite fails without any planted bug; fix that first. To see why, run:\n"
              "  PYTHONPATH=src python3 -m pytest -x -q tests", file=sys.stderr)
        return 2
    timeout = 3 * (time.time() - started) + 10
    w3c = _w3c(workdirs[0], timeout)
    if w3c == "timeout" or w3c.startswith("exit "):
        print(f"The W3C runner fails without any planted bug: {w3c}", file=sys.stderr)
        return 2
    print(f"{len(todo)} bugs, {a.jobs} at a time, {timeout:.0f} s each at most", file=sys.stderr)

    free = list(workdirs)
    results = {}

    def run(m):
        key, rel, line, new = m
        d = free.pop()
        try:
            path = os.path.join(d, rel)
            original = open(path, encoding="utf-8").read()
            open(path, "w", encoding="utf-8").write(new)
            try:
                results[key] = _suite(d, timeout, w3c)
            finally:
                open(path, "w", encoding="utf-8").write(original)
        finally:
            free.append(d)
        done = len(results)
        if done % 50 == 0:
            print(f"  {done}/{len(todo)}", file=sys.stderr)

    try:
        with ThreadPoolExecutor(a.jobs) as pool:
            list(pool.map(run, todo))
    finally:
        for d in workdirs:
            shutil.rmtree(os.path.dirname(d), ignore_errors=True)

    survivors = sorted(k for k, r in results.items() if r == 0)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.writelines(k + "\n" for k in survivors)
    caught = len(todo) - len(survivors)
    print(f"\n{caught} of {len(todo)} bugs caught ({100 * caught / max(1, len(todo)):.1f}%), "
          f"{sum(r == 'timeout' for r in results.values())} of them by a timeout, "
          f"{sum(r == 'w3c' for r in results.values())} only by a W3C test")

    old = set()
    if os.path.exists(BASELINE):
        old = {l.rstrip("\n") for l in open(BASELINE, encoding="utf-8") if l.strip() and not l.startswith("#")}
    tested = set(results)
    new = [k for k in survivors if k not in old]
    fixed = sorted(k for k in old if k in tested and k not in survivors)
    for title, keys in (("New survivors", new), ("Now caught", fixed)):
        if keys:
            print(f"\n{title} ({len(keys)}):")
            for k in keys:
                print("  " + k)
    if a.update_baseline:
        if a.sample or a.files or a.shard:
            print("\nThe baseline is only updated by a full run.", file=sys.stderr)
            return 2
        with open(BASELINE, "w", encoding="utf-8") as f:
            f.write("# Bugs that no test catches, from: python3 scripts/mutate.py --update-baseline\n")
            f.writelines(k + "\n" for k in survivors)
        print(f"\nWrote {len(survivors)} survivors to {os.path.relpath(BASELINE, ROOT)}")
        return 0
    return 3 if new else 0


if __name__ == "__main__":
    sys.exit(main())
