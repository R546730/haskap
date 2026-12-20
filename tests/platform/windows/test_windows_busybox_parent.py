# tests/platform/windows/test_windows_busybox_parent.py
# Purpose: A Windows jail whose first program is BusyBox's shell given -c
#   (harness.platform.windows.windows_launch.busybox_parent): it is started by a BusyBox shell of its
#   own, which runs it exactly as given and exits with its code, so the command its script ends
#   with (a lone `python3 script.py`) runs and is waited for, its output and code its own; no
#   other program is changed. In a real AppContainer of this PC, the pinned BusyBox's sh -c with
#   a single command runs it, as it did not when the jail's first program took itself for
#   orphaned (it never sees the launcher outside its container).
# Used by: pytest (scripts/run_tests.py collects it). The command it starts is checked anywhere;
#   the jail only on a Windows PC whose sandbox passes its checks and that has the pinned
#   BusyBox.

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from harness.platform.windows import windows_jail, windows_launch
from harness.runtime import jail, toolchains

WRAP = windows_launch.BUSYBOX_PARENT


# BusyBox's shell given -c, by busybox.exe sh or one of its POSIX names, is started by one of
# its own that runs the same command line; anything else is started as it is.
@pytest.mark.skipif(sys.platform != "win32", reason="the launcher of a Windows jail")
def test_a_busybox_shell_given_c_is_started_by_a_shell_of_its_own():
    bb = r"C:\t\busybox.exe"
    for argv, applet in (([bb, "sh", "-c", "python3 x.py"], ["sh"]),
                         ([r"C:\t\busybox", "bash", "-ec", "python3 x.py", "a0", "a1"], ["bash"]),
                         ([r"C:\t\posix\sh.exe", "-c", "pdftotext -v"], []),
                         ([r"C:\t\posix\BASH.EXE", "-x", "-c", "ls"], [])):
        assert windows_launch.busybox_parent(argv) == [argv[0], *applet, "-c", WRAP, *argv]
    for argv in ([bb, "sh", "script.sh"], [bb, "ls", "-c"], [bb, "sh", "-o", "c"],
                 [r"C:\t\python.exe", "-c", "print(1)"], [r"C:\W\System32\cmd.exe", "/c", "x"],
                 [bb, "sh", "--", "-c"], []):
        assert windows_launch.busybox_parent(argv) == argv


# Off Windows no launcher of this kind starts anything: the command is left as it is.
@pytest.mark.skipif(sys.platform == "win32", reason="the check off Windows")
def test_off_windows_the_command_is_left_as_it_is():
    argv = ["/bin/busybox", "sh", "-c", "python3 x.py"]
    assert windows_launch.busybox_parent(argv) == argv


# In a real AppContainer: the pinned BusyBox's sh -c whose one command is Python runs it, its
# output and exit code passed back, a file it writes there; a script that ends with another
# command runs as before.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem())
                    or toolchains.busybox() is None,
                    reason="Windows' sandbox, or the pinned BusyBox is not installed")
def test_in_the_jail_a_lone_command_of_busybox_sh_runs_and_is_waited_for(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    bb = shutil.copy2(toolchains.busybox(), work / "busybox.exe")
    py = sys.executable.replace("\\", "/")
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(sys.base_prefix),
                                               jail.ro(os.path.dirname(os.path.dirname(
                                                   sys.executable))),
                                               ("--unshare-net",)))
    got = {}
    for name, script in (("lone", (f"{py} -c \"open('made.txt','w').write('x'); print('ran'); "
                                   "raise SystemExit(3)\"")),
                         ("last", f"echo first; {py} -c \"print('then')\"")):
        argv = jail.argv(layout, [str(bb), "sh", "-c", script], missing=RuntimeError("no jail"))
        got[name] = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env,
                                   cwd=work, check=False)
    lone, last = got["lone"], got["last"]
    assert (lone.returncode, lone.stdout.strip()) == (3, "ran"), lone.stderr[-1500:]
    assert (work / "made.txt").read_text(encoding="utf-8") == "x"
    assert (last.returncode, last.stdout.split()) == (0, ["first", "then"]), last.stderr[-1500:]
