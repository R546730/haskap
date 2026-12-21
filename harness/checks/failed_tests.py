# harness/checks/failed_tests.py
# Purpose: The ids of the failing tests a Python runner's output names: pytest's FAILED lines, its
#   lines for a failing subtest (each counts for the test it is in), and unittest's own report.
# Used by: harness.checks.efficacy (which tests newly fail), harness.runtime.testing (which failed).
#
# A failing subtest (unittest's ``with self.subTest(...)``, pytest's ``subtests`` fixture) has a line
# of its own and, for a unittest test, the only one: "SUBFAILED(region='BC') tests/t.py::T::test_x -
# ..." (pytest 9) or "(region='BC') SUBFAIL tests/t.py::T::test_x - ..." (the pytest-subtests plugin).
# What it says of the subtest is the test's own words, so it is never part of an id. unittest prints
# "FAIL: test_x (pkg.T.test_x) (region='BC')" under a rule of 70 "="; its closing "FAILED
# (failures=2)" names no test.

from __future__ import annotations

import re

_FAILED = re.compile(r"^FAILED\s+(?!\()(\S+)", re.MULTILINE)
_SUBFAILED = re.compile(r"^SUBFAILED[\[(].*?[\])] ([^\s:]+\.py::\S+)", re.MULTILINE)
_SUBFAIL = re.compile(r"^[\[(].*?[\])] SUBFAIL ([^\s:]+\.py::\S+)", re.MULTILINE)
_UNITTEST = re.compile(r"^={70}\n(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", re.MULTILINE)
_UNITTEST_RAN = re.compile(r"^Ran \d+ tests? in ", re.MULTILINE)
# What unittest reports as an error that is no test's: a module it could not import, and what is run
# before and after a class's or a module's tests.
_NOT_IMPORTED = "unittest.loader._FailedTest"
_AROUND = frozenset({"setUpClass", "tearDownClass", "setUpModule", "tearDownModule"})


# Returns: The ids of the tests ``output`` says failed, in the order named, each once. Those of
#   unittest's report are read only when pytest named none.
def failed(output: str) -> tuple[str, ...]:
    named = sorted((m.start(), m.group(1)) for rx in (_FAILED, _SUBFAILED, _SUBFAIL)
                   for m in rx.finditer(output))
    ids = [i for _at, i in named]
    if not ids and _UNITTEST_RAN.search(output):
        for m in _UNITTEST.finditer(output):
            name, where = m.group(1), m.group(2)
            if where.startswith(_NOT_IMPORTED) or name in _AROUND:
                continue
            # (Python 3.11 and later names the test itself there, earlier ones its class.)
            ids.append(where if where.endswith("." + name) else f"{where}.{name}")
    return tuple(dict.fromkeys(ids))


__all__ = ("failed",)
