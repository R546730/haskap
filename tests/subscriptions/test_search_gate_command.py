# tests/subscriptions/test_search_gate_command.py
# Purpose: Checks the command a runtime runs Haskap's search hook with
#   (search_gate_check.hook_command) and how the start check runs it (run_argv): POSIX
#   quoting, Windows' command line, and the PowerShell form the pinned Codex runs on Windows.
# Used by: pytest (scripts/run_tests.py collects it).
# On Windows the PowerShell form is run for real (outside any sandbox): the hook's input
# reaches the program byte for byte, its exit code is the command's, and a program that
# cannot start fails the command rather than letting it pass.

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from harness.subscription import search_gate_check as g

ARGS = ["/opt/a b/python3", "-I", "/x/it's here/hook.py", "/g"]


# Checks that every form reads back as the arguments it was made from.
def test_the_command_reads_back_as_its_arguments():
    assert g.run_argv(g.hook_command(ARGS)) == ARGS
    if sys.platform == "win32":
        assert g.run_argv(g.hook_command(ARGS, windows_shell="cmd")) == ARGS
        shell, *flags, command = g.run_argv(g.hook_command(ARGS, windows_shell="powershell"))
        assert shell.lower().endswith("powershell.exe") and flags == ["-NoProfile", "-Command"]
        assert "& '/opt/a b/python3' '-I' '/x/it''s here/hook.py' '/g'" in command
    else:
        # Off Windows the shell named does not matter: a POSIX shell runs it.
        assert g.hook_command(ARGS, windows_shell="powershell") == g.hook_command(ARGS)
    assert g.run_argv("") == []


# Checks the PowerShell form as Codex runs it: stdin passed on unchanged (non-ASCII too),
# the program's exit code kept, and a program that cannot start ending it with 1, not 0.
@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell runs hooks on Windows alone")
def test_the_powershell_form_passes_input_and_exit_codes_and_fails_when_it_cannot_start(tmp_path):
    code = ("import sys; d = sys.stdin.buffer.read(); sys.stdout.write(d.hex()); "
            "sys.exit(int(sys.argv[1]))")
    data = '{"q": "haskap ü"}'.encode()
    for rc in (0, 2, 7):
        argv = g.run_argv(g.hook_command((sys.executable, "-c", code, str(rc)),
                                          windows_shell="powershell"))
        p = subprocess.run(argv, check=False, input=data, capture_output=True, timeout=60, cwd=tmp_path)
        assert p.returncode == rc and bytes.fromhex(p.stdout.decode().strip()) == data
    missing = os.path.join(str(tmp_path), "nonexistent", "python.exe")
    p = subprocess.run(g.run_argv(g.hook_command((missing, "-c", "0"),
                                                 windows_shell="powershell")),
                       check=False, input=data, capture_output=True, timeout=60, cwd=tmp_path)
    assert p.returncode == 1
