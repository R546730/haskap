# tests/infra/test_suite_part.py
# Purpose: Checks that the parts the suite is run in on GitHub (scripts/suite_part.py) hold every test
#   file exactly once, are balanced by the recorded times, and that the workflow runs all of them.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys

import yaml

from harness.paths import harness_root
from scripts import suite_part

WORKFLOW = harness_root() / ".github" / "workflows" / "linux-tests.yml"


def test_every_test_file_is_in_exactly_one_part():
    files = suite_part.test_files()
    assert "tests/infra/test_suite_part.py" in files
    assert not any(f.startswith("tests/fixtures/") or f.endswith("conftest.py") for f in files)
    for count in (1, 6, 7):
        got = suite_part.parts(files, {}, count)
        assert len(got) == count and sorted(f for p in got for f in p) == files


def test_the_parts_are_balanced_by_the_recorded_times():
    seconds = {"a": 60.0, "b": 30.0, "c": 20.0, "d": 10.0}
    assert suite_part.parts(["a", "b", "c", "d"], seconds, 2) == [["a"], ["b", "c", "d"]]


def test_the_workflow_runs_every_part():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["tests"]
    numbers = job["strategy"]["matrix"]["part"]
    assert numbers == list(range(1, len(numbers) + 1))
    run = "\n".join(s.get("run", "") for s in job["steps"])
    assert f"suite_part.py ${{{{ matrix.part }}}}/{len(numbers)}" in run


def test_a_part_that_is_not_one_is_refused():
    script = harness_root() / "scripts" / "suite_part.py"
    for bad in ("0/6", "7/6", "x"):
        p = subprocess.run([sys.executable, str(script), bad], capture_output=True, text=True,
                           check=False)
        assert p.returncode == 2 and "usage" in p.stderr
