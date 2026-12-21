#!/usr/bin/env python3
"""Which planted bugs does each test catch?

Plants every bug that scripts/mutate.py plants, one at a time, and runs the tests that execute
the changed line (all tests, for a line that runs when a module is imported). Records which
tests fail. A test that never runs a line cannot fail because of a change to it, so the result
is the same as running every test, in a fraction of the time.

Needs pytest-cov and pytest-timeout (pip install pytest-cov pytest-timeout), which the
default install does not. Usage (from the repo root, with Postgres and Node available, as for
mutate.py):

    python3 scripts/test_matrix.py [--files algorithm.py ...] [-j 2] [--out matrix.json]

Writes JSON: {"bugs": {bug: [test, ...]}, "timeouts": [bug, ...]}. A test is a pytest node id
without its parameters. Then

    python3 scripts/test_matrix.py --report matrix.json

lists, for each test, how many bugs it catches and how many of those no other test catches.
TESTING.md says how the "Catches:" line of a test header uses this.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import mutate  # noqa: E402

PY = sys.executable
PER_TEST = 3  # seconds; a test that hangs on a bug fails, and so catches it (needs pytest-timeout)


def _env():
    env = dict(os.environ, PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTEST_ADDOPTS", None)
    return env


def _test(node):
    """tests/test_x.py::test_y[3]|run -> tests/test_x.py::test_y"""
    return re.sub(r"\[.*$", "", node.split("|")[0])


def coverage():
    """{(path, line): set of tests that run it}; '*' stands for every test."""
    data = os.path.join(tempfile.mkdtemp(), "cov.json")
    subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
                    "--cov=src/statecharts", "--cov-context=test", "--cov-report=", "tests"],
                   cwd=ROOT, env=_env(), check=True, stdout=subprocess.DEVNULL)
    subprocess.run([PY, "-m", "coverage", "json", "-q", "--show-contexts", "-o", data],
                   cwd=ROOT, check=True)
    os.remove(os.path.join(ROOT, ".coverage"))
    out = {}
    for path, f in json.load(open(data))["files"].items():
        for line, ctxs in f["contexts"].items():
            tests = {"*" if c == "" else _test(c) for c in ctxs}
            out[(path, int(line))] = {"*"} if "*" in tests else tests
    return out


def _copy():
    d = os.path.join(tempfile.mkdtemp(prefix="matrix-"), "repo")
    shutil.copytree(ROOT, d, ignore=shutil.ignore_patterns(".git", "__pycache__", ".coverage", "*.json.tmp"))
    return d


def _failing(cwd, tests, timeout):
    args = ["tests"] if tests == {"*"} else sorted(tests)
    try:
        r = subprocess.run([PY, "-m", "pytest", "-q", "-rfE", "--continue-on-collection-errors", "-p", "no:cacheprovider",
                            "--timeout", str(PER_TEST),
                            "-p", "no:randomly", *args],
                           cwd=cwd, env=_env(), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    return sorted({_test(m) for m in re.findall(r"^(?:FAILED|ERROR) (\S+)", r.stdout, re.M)})


def build(only, jobs, timeout):
    cov = coverage()
    bugs = [(k, rel, line, new) for k, rel, line, new in mutate.mutants(only)]
    copies = [_copy() for _ in range(jobs)]
    result, timeouts = {}, []

    def work(i):
        cwd = copies[i % jobs]
        for k, rel, line, new in bugs[i::jobs]:
            tests = cov.get((rel, line), set())
            if not tests:
                result[k] = []
                continue
            path = os.path.join(cwd, rel)
            old = open(path, encoding="utf-8").read()
            open(path, "w", encoding="utf-8").write(new)
            try:
                got = _failing(cwd, tests, timeout)
            finally:
                open(path, "w", encoding="utf-8").write(old)
            if got is None:
                timeouts.append(k)
            else:
                result[k] = got
            done = len(result) + len(timeouts)
            if done % 25 < jobs:
                print(f"{done}/{len(bugs)}", file=sys.stderr, flush=True)

    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(work, range(jobs)))
    for c in copies:
        shutil.rmtree(os.path.dirname(c), ignore_errors=True)
    return {"bugs": dict(sorted(result.items())), "timeouts": sorted(timeouts)}


_ONE = """
import importlib, sys
mod, name = sys.argv[1], sys.argv[2]
sys.path.insert(0, "tests")
try:
    getattr(importlib.import_module(mod), name)()
except BaseException:
    sys.exit(1)
"""


def first_catch(only, jobs, timeout):
    """For each test, the first planted bug that makes it fail, trying bugs on the lines it runs
    (the rarest lines first). Faster than build() when the question is only "does each test catch
    something?". A test is run alone, by calling its function, as run_tests.py does."""
    cov = coverage()
    by_line = {}
    for k, rel, line, new in mutate.mutants(only):
        by_line.setdefault((rel, line), []).append((k, rel, new))
    users = {}
    for where, tests in cov.items():
        for t in tests:
            users.setdefault(t, []).append(where)
    rarity = {w: (10**6 if "*" in ts else len(ts)) for w, ts in cov.items()}
    tests = sorted(t for t in users if t != "*")
    copies = [_copy() for _ in range(jobs)]
    result = {}

    def work(i):
        cwd = copies[i % jobs]
        for t in tests[i::jobs]:
            path, name = t.split("::")
            mod = os.path.basename(path)[:-3]
            lines = sorted(set(users[t]) | set(users.get("*", [])), key=lambda w: rarity.get(w, 0))
            found = None
            for where in lines:
                for k, rel, new in by_line.get(where, ()):
                    target = os.path.join(cwd, rel)
                    old = open(target, encoding="utf-8").read()
                    open(target, "w", encoding="utf-8").write(new)
                    try:
                        r = subprocess.run([PY, "-c", _ONE, mod, name], cwd=cwd, env=_env(),
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           timeout=timeout, start_new_session=True)
                        failed = r.returncode != 0
                    except subprocess.TimeoutExpired:
                        failed = True  # it hangs on this bug, so it would not pass either
                    finally:
                        open(target, "w", encoding="utf-8").write(old)
                    if failed:
                        found = k
                        break
                if found:
                    break
            result[t] = found
            print(f"{len(result)}/{len(tests)} {t}: {found or 'NONE'}", file=sys.stderr, flush=True)

    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(work, range(jobs)))
    for c in copies:
        shutil.rmtree(os.path.dirname(c), ignore_errors=True)
    return {"first_catch": dict(sorted(result.items()))}


def report(m):
    per, only = {}, {}
    for bug, tests in m["bugs"].items():
        for t in tests:
            per.setdefault(t, []).append(bug)
        if len(tests) == 1:
            only.setdefault(tests[0], []).append(bug)
    return per, only


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--files", nargs="*")
    ap.add_argument("-j", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--out", default="matrix.json")
    ap.add_argument("--report")
    ap.add_argument("--first", action="store_true",
                    help="only find, for each test, one planted bug that makes it fail")
    a = ap.parse_args()
    if a.first:
        m = first_catch(a.files, a.j, a.timeout)
        json.dump(m, open(a.out, "w"), indent=1)
        idle = [t for t, k in m["first_catch"].items() if k is None]
        print(f"{len(m['first_catch']) - len(idle)} of {len(m['first_catch'])} tests catch a planted bug; "
              f"none for: {', '.join(idle) or '-'}")
        return
    if a.report:
        per, only = report(json.load(open(a.report)))
        for t in sorted(per, key=lambda t: (len(only.get(t, [])), len(per[t]))):
            print(f"{len(only.get(t, [])):4} only {len(per[t]):5} caught  {t}")
        return
    m = build(a.files, a.j, a.timeout)
    json.dump(m, open(a.out, "w"), indent=1)
    caught = sum(1 for v in m["bugs"].values() if v)
    print(f"{caught} of {len(m['bugs']) + len(m['timeouts'])} bugs caught by a test, "
          f"{len(m['timeouts'])} timed out. Written to {a.out}")


if __name__ == "__main__":
    main()
