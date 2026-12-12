# tests/entries/test_broker_command.py
# Purpose: Checks which command a run may start (harness.entries.broker._command_allowed): a
#   full path inside what it is given, or a system program named as on Linux, on every platform
#   (on Windows "/usr/bin/python3" has no drive, and the Windows jail gives it its own form).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

from harness.entries import broker


# Checks that a program inside what the run is given, and a system program, may be started,
# and that a relative name or a program anywhere else may not.
def test_a_run_starts_a_program_it_is_given_or_a_system_one_only(tmp_path):
    given = [(tmp_path / "inst").resolve()]
    (tmp_path / "inst" / "bin").mkdir(parents=True)
    assert broker._command_allowed(str(tmp_path / "inst" / "bin" / "tool"), given)
    assert broker._command_allowed("/usr/bin/python3", given)
    assert broker._command_allowed("/bin/sh", given)
    assert not broker._command_allowed("python3", given)
    assert not broker._command_allowed("bin/tool", given)
    assert not broker._command_allowed(str(tmp_path / "elsewhere" / "tool"), given)
    assert not broker._command_allowed("/opt/tool/run", given)
    assert not broker._command_allowed(str(Path(tmp_path, "inst", "..", "x", "tool")), given)
