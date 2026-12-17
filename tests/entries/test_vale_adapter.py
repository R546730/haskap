# tests/entries/test_vale_adapter.py
# Purpose: Checks the Vale adapter's own launch logic that tests/entries/test_code_quality_
#   entries.py does not: that a "vale: --config <file>" line names the project's configuration
#   wherever in the working copy it is (treated as its own, not Haskap's Microsoft default),
#   that the person's Library files are a second lint target beside the working copy when the
#   project has its own configuration, that the new `test` entry point runs `vale test`, and
#   that acting as a check --config is refused. These exercise prepare()/argv and interpret, so
#   they need no installed Vale except where noted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from adapters.vale_adapter import runner as mod
from harness.entries import install, registry
from harness.entries.contract import RunContext


def _entry():
    e = registry.get("vale")
    if e is None or install.installed(e) is None:
        pytest.skip("vale is not installed here")
    return e


def _ctx(tmp_path: Path, *, point: str = "lint", task: str | None = None,
         library: Path | None = None, as_check: bool = False) -> RunContext:
    e = _entry()
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    inputs: dict = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task)
        inputs["task"] = tmp_path / "task.md"
    if library is not None:
        inputs["library"] = library
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                if p.id == point),
                      install_dir=install.installed(e), workspace=ws, outputs_dir=out,
                      scratch=scratch, inputs=inputs, connection="api_key", model="",
                      proxy_port=0, proxy_token="", as_check=as_check)


# A vale: --config line names the project's configuration where it is not at the top; it is
# passed to Vale (not Haskap's own Microsoft-style ini).
def test_a_persons_config_is_used_as_the_project_config(tmp_path):
    ctx = _ctx(tmp_path, task="vale: --config docs/.vale.ini\n")
    (ctx.workspace / "docs").mkdir()
    (ctx.workspace / "docs" / ".vale.ini").write_text(
        "StylesPath = styles\n\n[*.md]\nBasedOnStyles = Vale\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert a[a.index("--config") + 1] == str(ctx.workspace / "docs" / ".vale.ini")
    assert not any("haskap-vale.ini" in x for x in a)


# With a project configuration, the person's Library files are a second target besides ".".
def test_the_library_is_a_second_lint_target(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    ctx = _ctx(tmp_path, library=lib)
    (ctx.workspace / ".vale.ini").write_text("StylesPath = styles\n\n[*.md]\nBasedOnStyles = Vale\n")
    plan = mod.RUNNER.prepare(ctx)
    a = list(plan.argv)
    assert a[-2:] == [".", str(lib.resolve())], a[-3:]
    assert Path(lib) in plan.ro


# The new test entry point runs `vale test` with JSON output on the working copy.
def test_the_test_entry_point_runs_vale_test(tmp_path):
    ctx = _ctx(tmp_path, point="test")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert a[-1] == "." and "test" in a
    assert a[a.index("--output") + 1] == "JSON" and "--no-global" in a


# A --coverage option on the test entry point is passed through.
def test_the_test_entry_point_takes_coverage(tmp_path):
    ctx = _ctx(tmp_path, point="test", task="vale: --coverage\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert "--coverage" in a and a[-1] == "."


# Its interpret reads `vale test`: 0 and 1 are a completed run (cases ran), 2 is a broken
# configuration.
def test_test_interpret_reads_the_report(tmp_path):
    ctx = _ctx(tmp_path, point="test")
    (ctx.outputs_dir / mod.TEST_REPORT).write_text(
        '{"passed": 2, "failed": 1, "results": [], "uncovered": ["A.B"]}')
    done = mod.RUNNER.interpret(ctx, 1, (), ())
    assert done.status == "completed" and "2 passed, 1 failed" in done.detail
    assert "1 rules uncovered" in done.detail
    broken = mod.RUNNER.interpret(ctx, 2, (), ())
    assert broken.status == "failed" and "status 2" in broken.detail


# Acting as a check, --config is refused (the checked project cannot point Vale elsewhere).
def test_acting_as_a_check_refuses_config(tmp_path):
    ctx = dataclasses.replace(_ctx(tmp_path, task="vale: --config docs/.vale.ini\n"),
                              as_check=True)
    with pytest.raises(ValueError, match="Haskap sets"):
        mod.RUNNER.prepare(ctx)


# A --config outside the working copy is refused.
def test_a_config_outside_the_working_copy_is_refused(tmp_path):
    ctx = _ctx(tmp_path, task="vale: --config ../outside.ini\n")
    with pytest.raises(ValueError, match="not a file of the working copy"):
        mod.RUNNER.prepare(ctx)


# The take_config and config_file helpers.
def test_config_helpers(tmp_path):
    assert mod.take_config(["--config", "a.ini", "--glob", "*"]) == (["--glob", "*"], "a.ini")
    assert mod.take_config(["--config=b.ini"]) == ([], "b.ini")
    assert mod.take_config(["--glob", "*"]) == (["--glob", "*"], None)
    ws = tmp_path / "w"
    ws.mkdir()
    (ws / "c.ini").write_text("x\n")
    assert mod.config_file(ws, "c.ini") == (ws / "c.ini").resolve()
