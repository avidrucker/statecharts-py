"""scripts/check_test_headers.py, which checks the test headers that TESTING.md defines.

``control`` tests give it a valid header; ``prove`` tests give it each kind of defect.
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "check_test_headers.py")

GOOD = '''
Rule: W3C SCXML 3.7. Entering a <final> child MUST raise done.state for its parent.
Given: outer > final f.
When: the session starts.
Then: done.state.outer is raised.
Kind: standard
Catches: done.state not raised.
'''

DEFECTS = [
    ("", "no header"),
    (GOOD.replace("Given: outer > final f.\n", ""), "missing Given"),
    (GOOD.replace("Kind: standard\n", "") + "Kind: standard\n", "fields out of order"),
    (GOOD.replace("Kind: standard", "Kind: unit"), "unknown Kind"),
    (GOOD.replace("W3C SCXML 3.7. ", ""), "must cite its source"),
    (GOOD.replace("MUST raise", "raises"), "no BCP 14 keyword"),
    (GOOD.replace("is raised", "is raised correctly"), "banned word 'correctly'"),
    (GOOD.replace("Catches:", "Note: x\nCatches:"), "neither a field nor indented"),
    (GOOD.replace("Kind: standard", "Kind: regression"), "must cite its source"),
]


def check(header, name="test_x.py", body="    pass\n", rust=None):
    """Run the checker on one Python test with this docstring, or a Rust test with this doc comment."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, name)
        with open(path, "w") as f:
            if name.endswith(".py"):
                doc = '    """' + header.replace("\n", "\n    ") + '"""\n' if header else ""
                f.write("def test_one():\n" + doc + body)
            else:
                doc = "".join(f"/// {line}\n" for line in header.strip("\n").split("\n")) if header else ""
                f.write(rust(doc) if rust else doc + "#[test]\nfn one() {}\n")
        r = subprocess.run([sys.executable, SCRIPT, path], capture_output=True, text=True)
    return r.returncode, r.stdout


def test_control_a_valid_python_header_passes():
    """
    Rule: TESTING.md: check_test_headers.py MUST accept a header with every field, in order,
      with a cited source, a BCP 14 keyword and no banned word.
    Given: a Python test whose docstring is such a header.
    When: the checker runs on its file.
    Then: it exits 0 and reports "1 tests, 0 problems".
    Kind: tooling
    Catches: a checker that rejects valid headers, which would push writers to vaguer text.
    """
    code, out = check(GOOD)
    assert code == 0 and "1 tests, 0 problems" in out, out


def test_control_a_valid_rust_header_passes():
    """
    Rule: TESTING.md: the checker MUST read a Rust test's /// comment as its header.
    Given: a Rust #[test] fn whose /// lines hold the same valid header.
    When: the checker runs on its file.
    Then: it exits 0 and reports "1 tests, 0 problems".
    Kind: tooling
    Catches: a checker that does not find Rust tests or their doc comments.
    """
    code, out = check(GOOD, name="t.rs")
    assert code == 0 and "1 tests, 0 problems" in out, out


def test_prove_each_defect_is_reported():
    """
    Rule: TESTING.md: the checker MUST exit 1 and name the problem for a header that is
      missing, lacks a field, has fields out of order, has an unknown Kind, cites no source
      for its Kind, has no BCP 14 keyword, uses a banned word, or has a stray line.
    Given: the valid header with one defect each (9 cases).
    When: the checker runs on each.
    Then: each run exits 1, and its output contains the expected problem.
    Kind: tooling
    Catches: a check that was dropped or weakened, so a defect passes.
    """
    for header, problem in DEFECTS:
        code, out = check(header)
        assert code == 1 and problem in out, (problem, out)


ON_EACH = """macro_rules! on_each { ($($name:ident)*) => { $(#[test] fn $name() { super::$name() })* }; }
on_each! { one }
%sfn one() {}
"""


def test_prove_a_test_made_by_on_each_needs_its_header():
    """
    Rule: TESTING.md (statecharts-rs): a test that on_each! makes MUST have its header on the
      generic function it names; the #[test] inside the macro definition is not a test.
    Given: a Rust file with the macro, on_each! { one }, and fn one, with and without the
      valid header.
    When: the checker runs on each.
    Then: with the header it reports "1 tests, 0 problems"; without it, "one: no header".
    Kind: tooling
    Catches: a checker that misses on_each! tests, or counts the macro's #[test] as one.
    """
    code, out = check(GOOD, name="t.rs", rust=lambda doc: ON_EACH % doc)
    assert code == 0 and "1 tests, 0 problems" in out, out
    code, out = check("", name="t.rs", rust=lambda doc: ON_EACH % doc)
    assert code == 1 and "one: no header" in out, out
