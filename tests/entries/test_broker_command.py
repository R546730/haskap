# tests/entries/test_broker_command.py
# Purpose: Checks which command a run may start (harness.entries.broker._command_allowed): a
#   full path inside what it is given, or a system program named as on Linux, on every platform
#   (on Windows "/usr/bin/python3" has no drive, and the Windows jail gives it its own form);
#   and how a pack's programs are found on Windows (a Windows build by its .exe name, each
#   tool's own folder on PATH).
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


# On Windows a pack's setting or tool that names a program of its installation finds the
# program's Windows build (its name with .exe) when the installation has only that; on Linux
# and macOS the path stays as named. And the folders its tools are linked in for its PATH:
# Linux's one folder of links, or on Windows (no links) each tool's own folder.
def test_a_windows_build_is_found_by_its_name_with_exe(tmp_path, monkeypatch):
    import os

    from harness.entries import broker as b

    (tmp_path / "engine.exe").write_bytes(b"MZ")
    (tmp_path / "data").write_text("x", encoding="utf-8")
    plain = str(tmp_path / "engine")
    monkeypatch.setattr(b.sys, "platform", "win32")
    assert b._windows_build(plain) == plain + ".exe"
    assert b._windows_build(str(tmp_path / "data")) == str(tmp_path / "data")
    assert b._windows_build(str(tmp_path / "none")) == str(tmp_path / "none")
    links = [("--symlink", os.path.join("C:", "a", "typst.exe"), "/run/haskap-pack-tools/typst"),
             ("--symlink", os.path.join("C:", "a", "x.exe"), "/run/haskap-pack-tools/x"),
             ("--symlink", os.path.join("C:", "b", "node.exe"), "/run/haskap-pack-tools/node"),
             ("--ro-bind", "C:/c", "C:/c")]
    assert b._tools_path(links) == [os.path.join("C:", "a"), os.path.join("C:", "b")]
    monkeypatch.setattr(b.sys, "platform", "linux")
    assert b._windows_build(plain) == plain
    assert b._tools_path(links) == ["/run/haskap-pack-tools"]
