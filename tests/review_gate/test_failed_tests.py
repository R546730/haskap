# tests/review_gate/test_failed_tests.py
# Purpose: Checks which tests a Python runner's output is read to name as failing
#   (harness.checks.failed_tests), subtests above all, and that the revert-and-rerun check
#   (harness.checks.efficacy) decides by them, on real runs of pytest and unittest: a test that
#   catches the reverted bug only inside ``self.subTest(...)`` verifies the change, one that does not
#   catch it does not, and neither does one already failing before the change.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess

import pytest

from harness.checks import efficacy
from harness.checks.failed_tests import failed
from harness.runtime.testing import failing_test_ids
from tests.host.host_world import TEST_COMMAND
from tests.host.test_host_jail import _bwrap_works

RULE = "=" * 70
PYTEST_9 = """=========================== short test summary info ============================
SUBFAILED(<subtest>) test_tax.py::TestTax::test_bare - AssertionError: no
SUBFAILED(region='BC') test_tax.py::TestTax::test_each - AssertionError: 1200...
SUBFAILED(region='AB ) x::y - z') test_tax.py::TestTax::test_each - Assertion...
SUBFAILED[a [b] (c) d] (n=1) test_tax.py::TestTax::test_msg - AssertionError: no
FAILED test_tax.py::TestTax::test_whole - AssertionError: see a.py::b
SUBFAILED[one two] (i=3) test_tax.py::test_fixture - assert 0
FAILED test_tax.py::test_fixture - contains 1 failed subtest
ERROR test_other.py
7 failed, 4 passed, 1 subtests passed in 0.03s
"""
PLUGIN = """(<subtest>) SUBFAIL test_tax.py::TestTax::test_bare - AssertionError: no
(region='AB ) x::y - z') SUBFAIL test_tax.py::TestTax::test_each - AssertionE...
[a [b] (c) d] (n=1) SUBFAIL test_tax.py::TestTax::test_msg - AssertionError: no
FAILED test_tax.py::TestTax::test_whole - AssertionError: no
"""
UNITTEST = "\n".join(f"{RULE}\n{head}\n{'-' * 70}\nTraceback (most recent call last):\n" for head in (
    "ERROR: test_gone (unittest.loader._FailedTest.test_gone)",
    "ERROR: setUpClass (test_setup.T)",
    "ERROR: test_b (test_setup.U.test_b)\nIt has words.",
    "FAIL: test_each (test_tax.TestTax.test_each) (region='BC')",
    "FAIL: test_each (test_tax.TestTax.test_each) (region='AB ) x')",
    "FAIL: test_old (test_tax.TestTax)")) + "\nRan 7 tests in 0.001s\n\nFAILED (failures=3, errors=3)\n"


# A failing subtest counts for the test it is in, whatever its own words say.
def test_failing_subtests_count_for_their_test():
    t = "test_tax.py::TestTax::test_"
    assert failed(PYTEST_9) == (f"{t}bare", f"{t}each", f"{t}msg", f"{t}whole",
                                "test_tax.py::test_fixture")
    assert failed(PLUGIN) == (f"{t}bare", f"{t}each", f"{t}msg", f"{t}whole")
    assert failing_test_ids(PYTEST_9) == (*failed(PYTEST_9), "test_other.py")


# unittest's report names its tests; a module it could not import and a class's set-up are no test,
# its closing count is no id, and what a test prints under pytest is not read as a report.
def test_unittests_own_report_names_its_tests():
    assert failed(UNITTEST) == ("test_setup.U.test_b", "test_tax.TestTax.test_each",
                                "test_tax.TestTax.test_old")
    assert failed("Ran 1 test in 0.1s\n\nFAILED (failures=1)\n") == ()
    assert failed(UNITTEST + "FAILED t.py::test_x - assert 0\n") == ("t.py::test_x",)
    assert failed(UNITTEST.replace("Ran 7 tests", "7 tests")) == ()


BASE = "RATES = {'BC': 12, 'AB': 5}\n\n\ndef tax(amount, region):\n    return amount * RATES[region]\n"
# (One test is red before the change, as when it mends a failing one.)
RED = ("import unittest\n\nimport tax\n\n\nclass Old(unittest.TestCase):\n    def test_old(self):\n"
       "        self.assertEqual(tax.tax(10, 'BC'), 1.2)\n")
CATCHES = ("import unittest\n\nimport tax\n\n\nclass New(unittest.TestCase):\n    def test_each(self):\n"
           "        for region, rate in tax.RATES.items():\n"
           "            with self.subTest(region=region):\n"
           "                self.assertAlmostEqual(tax.tax(100, region), rate)\n")
MISSES = CATCHES.replace("tax.tax(100, region), rate", "tax.RATES[region], rate")
UNITTEST_COMMAND = "python3 -m unittest"


@pytest.mark.skipif(not _bwrap_works(), reason="the sandbox the tests run in cannot start here")
@pytest.mark.parametrize("command", [TEST_COMMAND, UNITTEST_COMMAND])
@pytest.mark.parametrize("new,outcome", [(CATCHES, "verified"), (MISSES, "unverified")])
def test_the_check_sees_a_bug_caught_only_in_a_subtest(tmp_path, command, new, outcome):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in (("tax.py", BASE), ("test_old.py", RED)):
        (repo / name).write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "tax.py").write_text(BASE.replace("RATES[region]\n", "RATES[region] / 100\n"), encoding="utf-8")
    (repo / "test_new.py").write_text(new, encoding="utf-8")
    got = efficacy.check(worktree=repo, base_ref="HEAD", files=("tax.py", "test_new.py"),
                         test_command=command, timeout=120)
    assert got.outcome == outcome, got
    if outcome == "verified":
        [caught] = got.new_failures
        assert caught.endswith("test_each") and "New" in caught
    else:
        assert [i for i in got.already_failing if i.endswith("test_old")] and "did not catch" in got.reason
