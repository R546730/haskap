# tests/entries/test_ruff_adapter.py
# Purpose: Checks the ruff adapter's own launch logic that tests/entries/test_lint_entries.py
#   does not: that in a person's own run Haskap adds its rule set only when the project
#   configures ruff nowhere in the tree (a sub-folder's config counts, as in a monorepo), that
#   it never forces --target-version when a pyproject sets requires-python, and that the fix
#   entry point's --add-noqa writes noqa comments without --fix (which ruff refuses together)
#   and without a findings report. These exercise prepare()/argv only, so they need no
#   installed ruff.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import types
from pathlib import Path

from adapters._shared import scanner
from adapters.ruff_adapter import runner as mod
from tests.entries.test_sbom_config_doc_entries import _ctx


def _rules(argv: list[str]) -> list[str]:
    return argv[argv.index("--select") + 1 : argv.index("--select") + 2] if "--select" in argv \
        else []


# A monorepo whose only ruff configuration sits in a sub-folder: Haskap adds none of its own.
def test_a_subfolder_ruff_config_counts_as_the_projects_own(tmp_path):
    ctx = _ctx("ruff", tmp_path)
    ws = ctx.workspace
    (ws / "packages" / "a").mkdir(parents=True)
    (ws / "packages" / "a" / "pyproject.toml").write_text(
        "[tool.ruff.lint]\nselect = [\"F401\"]\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert "--select" not in a and "--target-version" not in a
    assert mod.has_config(ws) is True


# A top pyproject with requires-python but no [tool.ruff]: Haskap's rules apply, but its
# target version does not (ruff infers it from requires-python).
def test_requires_python_is_not_overridden(tmp_path):
    ctx = _ctx("ruff", tmp_path)
    ws = ctx.workspace
    (ws / "pyproject.toml").write_text("[project]\nname = \"x\"\nrequires-python = \">=3.9\"\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert _rules(a) == [mod.SELECT] and "--ignore" in a
    assert "--target-version" not in a
    assert mod.has_requires_python(ws) is True


# With no ruff configuration and no requires-python anywhere, Haskap adds its rules and newest
# target; a config under an environment folder is not the project's.
def test_no_config_anywhere_gets_haskaps_rules_and_target(tmp_path):
    ctx = _ctx("ruff", tmp_path)
    ws = ctx.workspace
    (ws / ".venv").mkdir()
    (ws / ".venv" / "ruff.toml").write_text("line-length = 10\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert _rules(a) == [mod.SELECT]
    assert a[a.index("--target-version") + 1] == "py314"
    assert mod.has_config(ws) is False


# Acting as a check: Haskap's rules in isolation, newest target, whatever the project holds.
def test_acting_as_a_check_forces_the_rules(tmp_path):
    ctx = dataclasses.replace(_ctx("ruff", tmp_path), as_check=True)
    (ctx.workspace / "ruff.toml").write_text("[lint]\nselect = []\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert _rules(a) == [mod.SELECT] and "--isolated" in a and "--ignore-noqa" in a
    assert a[a.index("--target-version") + 1] == "py314"


# The fix entry point's --add-noqa: no --fix (ruff refuses the pair), no report written.
def test_add_noqa_on_fix_drops_fix_and_writes_no_report(tmp_path):
    ctx = _ctx("ruff", tmp_path, point="fix", task="ruff: --add-noqa\n")
    plan = mod.RUNNER.prepare(ctx)
    a = list(plan.argv)
    assert "--add-noqa" in a
    assert "--fix" not in a and "--no-fix" not in a
    assert "--output-file" not in a and "--output-format" not in a
    assert ctx.workspace in plan.rw
    assert mod.wants_add_noqa(ctx) is True


# Its interpret reads an --add-noqa run by its status (it writes no findings).
def test_add_noqa_interpret_completes_without_findings(tmp_path):
    ctx = _ctx("ruff", tmp_path, point="fix", task="ruff: --add-noqa\n")
    outcome = mod.RUNNER.interpret(ctx, 0, (), ("findings: not produced",))
    assert outcome.status == "completed" and "noqa" in outcome.detail
    bad = mod.RUNNER.interpret(ctx, 2, (), ())
    assert bad.status == "failed" and "status 2" in bad.detail


# A plain fix run (no --add-noqa) still passes --fix and writes findings, as before.
def test_plain_fix_still_passes_fix(tmp_path):
    ctx = _ctx("ruff", tmp_path, point="fix")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert "--fix" in a and a[a.index("--output-format") + 1] == "sarif"
    assert Path(a[a.index("--output-file") + 1]).name == scanner.FINDINGS


# has_config reads a ruff.toml at the top too (and types are as expected).
def test_has_config_top_level(tmp_path):
    ws = tmp_path
    assert mod.has_config(ws) is False
    (ws / "ruff.toml").write_text("line-length = 100\n")
    assert mod.has_config(ws) is True
    assert isinstance(types.SimpleNamespace(), object)
