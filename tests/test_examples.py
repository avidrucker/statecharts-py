import glob
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_every_example_runs():
    """
    Rule: #88: every example in examples/ MUST run to completion with its own asserts passing
      (examples/README.md: each file is self-contained and runnable).
    Given: the seven numbered scripts examples/0*.py.
    When: each runs with this Python, from the repo root, with no arguments.
    Then: every one exits with code 0.
    Kind: regression
    Catches: an example left out of date by an engine change, like examples/06_invoke_demo.py
      asserting "finished" in the configuration after 51760ae made an ended session leave every state.
    """
    scripts = sorted(glob.glob(os.path.join(ROOT, "examples", "0*.py")))
    assert len(scripts) == 7, scripts
    failed = []
    for path in scripts:
        r = subprocess.run([sys.executable, path], cwd=ROOT, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            failed.append(f"{os.path.basename(path)}: exit {r.returncode}\n{r.stderr[-600:]}")
    assert not failed, "\n".join(failed)
