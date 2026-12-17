"""The zero-dependency test runner itself (#47, SCP-C-067).

``control`` tests are the same setup without the trigger: they pass with and without the fix.
``prove`` tests are the bug: they fail without it.
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def run_tests(**files):
    """Run a copy of run_tests.py on the given test files."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(os.path.join(ROOT, "run_tests.py"), tmp)
        os.mkdir(os.path.join(tmp, "tests"))
        for name, text in files.items():
            with open(os.path.join(tmp, "tests", f"{name}.py"), "w") as f:
                f.write(text)
        r = subprocess.run([sys.executable, "run_tests.py"], cwd=tmp, capture_output=True, text=True)
    return r.returncode, r.stdout


GOOD = "def test_ok(): pass\n"


def test_control_good_files():
    code, out = run_tests(test_a=GOOD, test_z=GOOD)
    assert code == 0 and "2 passed, 0 failed" in out


def test_control_a_failing_test():
    code, out = run_tests(test_a="def test_bad(): assert False\n", test_z=GOOD)
    assert code == 1 and "1 passed, 1 failed" in out


@each("bad", ["raise ImportError('gone')", "import no_such_module", "def broken(:", "raise SystemExit(0)"])
def test_prove_an_import_error_does_not_stop_the_run(bad):
    code, out = run_tests(test_a=bad + "\n", test_z=GOOD)
    assert code == 1 and "PASS test_z.py::test_ok" in out and "1 passed, 1 failed" in out and "test_a.py" in out
