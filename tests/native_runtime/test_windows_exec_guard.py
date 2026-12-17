# tests/native_runtime/test_windows_exec_guard.py
# Purpose: The exec check on Windows (harness.runtime.windows_exec_guard): every program a
#   jail starts is held before it runs and decided on; a refused one never runs; one started out
#   of the check's sight ends the jail; and the commands are read as on Linux (a shell's script,
#   else the program's name and arguments). The real ones run Python in a real AppContainer.

from __future__ import annotations

import base64
import os
import shutil
import sys
import tempfile
import threading
import time

import pytest

from harness.runtime import execve_guard
from harness.runtime import windows_exec_guard as weg

windows = pytest.mark.skipif(sys.platform != "win32", reason="the Windows exec check")


def test_names_are_classified_without_exe_and_case():
    assert weg.plain_name(r"C:\Python\Python.EXE") == "python"
    assert weg.plain_name("git.com") == "git"
    assert weg.plain_name("/x/run.py") == "run.py"


def test_windows_shells_scripts_are_what_is_checked():
    assert weg.windows_script("cmd", ["cmd.exe", "/d", "/s", "/c", "del /q x & echo y"]) == \
        "del /q x & echo y"
    assert weg.windows_script("cmd", ["cmd.exe", "/K", "dir"]) == "dir"
    assert weg.windows_script("cmd", ["cmd.exe"]) is None
    # Its switches run together, or the command glued to /c, as cmd itself reads them.
    assert weg.windows_script("cmd", ["cmd.exe", "/cdel", "/q", "x"]) == "del /q x"
    assert weg.windows_script("cmd", ["cmd.exe", "/d/s/c", "curl http://x"]) == "curl http://x"
    assert weg.windows_script("cmd", ["cmd.exe", "/Q/Kdir"]) == "dir"
    assert weg.windows_script("cmd", ["cmd.exe", "/d", "/q"]) is None
    assert weg.windows_script("powershell", ["powershell.exe", "-NoProfile", "-Command",
                                             "Remove-Item", "-Recurse", "x"]) == \
        "Remove-Item -Recurse x"
    encoded = base64.b64encode("iwr http://x".encode("utf-16-le")).decode()
    assert weg.windows_script("pwsh", ["pwsh", "-ec", encoded]) == "iwr http://x"
    assert weg.windows_script("pwsh", ["pwsh", "-File", "a.ps1"]) is None
    assert weg.windows_script("python", ["python", "-c", "x"]) is None


def test_the_command_decided_on_is_a_hooks_command():
    g = weg.WindowsExecGuard(enforce=False)
    assert g._command_of("busybox", [r"C:\t\busybox.exe", "sh", "-c", "rm -rf x"]) == "rm -rf x"
    assert g._command_of("busybox", [r"C:\t\busybox.exe", "ls", "-la"]) == "ls -la"
    assert g._command_of("cmd", ["cmd.exe", "/c", "curl http://x"]) == "curl http://x"
    assert g._command_of("python", [r"C:\P\python.exe", "-c", "print(1)"]) == \
        "python -c 'print(1)'"
    prog = weg._Program(r"C:\P\Python.exe")
    prog.real = r"C:\P\python3.12.exe"
    assert g._names(prog, [r"C:\P\Python.exe", "-V"]) == ["python3.12", "python", "python"]


def test_a_decision_is_the_linux_guards_decision():
    asked = []

    def decide(command, cwd):
        asked.append((command, cwd))
        return "FORBIDDEN" not in command, "no" if "FORBIDDEN" in command else "fine"

    g = weg.WindowsExecGuard(decide=decide)
    prog = weg._Program(r"C:\P\python.exe")
    ok = g._decide(prog, [r"C:\P\python.exe", "-c", "1", "http://a"], r"C:\w", 7)
    no = g._decide(prog, [r"C:\P\python.exe", "-c", "1", "http://FORBIDDEN"], r"C:\w", 7)
    plain = g._decide(prog, [r"C:\P\python.exe", "-V"], r"C:\w", 7)
    assert ok[:3] == (True, "fine", "service") and no[:3] == (False, "no", "service")
    assert plain[0] and plain[2] == "classify"
    assert asked == [("python -c 1 http://a", r"C:\w"), ("python -c 1 http://FORBIDDEN", r"C:\w")]
    assert isinstance(g, execve_guard.Decisions)


# ---- In a real AppContainer ----

PARENT = r'''
import subprocess, sys, time
exe = sys.executable
mode = sys.argv[1]
if mode == "both":
    r = subprocess.run([exe, "-c", "print('ALLOWED RAN')", "http://fine"])
    print("allowed exit", r.returncode, flush=True)
    r = subprocess.run([exe, "-c", "print('REFUSED RAN')", "http://FORBIDDEN"])
    print("refused exit", r.returncode, flush=True)
elif mode == "plain":
    r = subprocess.run([exe, "-c", "print('PLAIN RAN')"])
    print("plain exit", r.returncode, flush=True)
    r = subprocess.run([exe, "-c", "print('ASKED RAN')", "http://needs-the-service"])
    print("asked exit", r.returncode, flush=True)
elif mode == "slow":
    t = time.time()
    a = subprocess.Popen([exe, "-c", "print('SLOW RAN')", "http://slow"])
    b = subprocess.Popen([exe, "-c", "print('QUICK RAN')", "http://quick"])
    b.wait()
    print("quick after", round(time.time() - t, 2), flush=True)
    a.wait()
    print("slow after", round(time.time() - t, 2), flush=True)
elif mode == "escape":
    import ctypes
    off = ctypes.c_ulong(0)
    ctypes.windll.ntdll.NtSetInformationProcess(ctypes.c_void_p(-1), 31, ctypes.byref(off), 4)
    r = subprocess.run([exe, "-c", "import time; time.sleep(2); print('ESCAPED RAN')"])
    print("escape exit", r.returncode, flush=True)
'''


def _decide(command, cwd):
    if "http://slow" in command:
        time.sleep(2)
    return "FORBIDDEN" not in command, ("refused for the test" if "FORBIDDEN" in command
                                        else "fine")


# Runs PARENT ``mode`` in a real AppContainer under a guard (enforce, a record).
# Returns: (exit code, its output, the record's rows).
def _jailed(mode: str, *, enforce: bool = True, decide=_decide):
    from harness.runtime import windows_sandbox as ws

    base = tempfile.mkdtemp(prefix="hk-weg-", dir=os.environ.get("LOCALAPPDATA"))
    script = os.path.join(base, "s")
    os.mkdir(script)
    with open(os.path.join(script, "parent.py"), "w", encoding="utf-8") as f:
        f.write(PARENT)
    record = os.path.join(base, "record.jsonl")
    out_path = os.path.join(base, "out.txt")
    container = ws.new_container()
    grants = []
    result = {}
    try:
        exe = getattr(sys, "_base_executable", None) or sys.executable
        for d in dict.fromkeys([os.path.dirname(exe), sys.base_prefix]):
            try:
                ws.share_with_containers(d)
            except ws.WindowsSandboxError:
                pass
            if not ws.readable_by_every_container(d):
                grants.append(ws.grant(d, container.sid, "read"))
        grants.append(ws.grant(script, container.sid, "read"))
        env = {"LOCALAPPDATA": base, "SYSTEMROOT": os.environ["SYSTEMROOT"],
               "PATH": os.path.dirname(exe), "PYTHONIOENCODING": "utf-8",
               weg.NO_DEBUG_HEAP[0]: weg.NO_DEBUG_HEAP[1]}
        argv = [exe, "-I", os.path.join(script, "parent.py"), mode]

        # The debugger is the thread that starts the program, as in the launcher.
        def run() -> None:
            import msvcrt

            guard = weg.WindowsExecGuard(decide=decide, record=record, agent="test",
                                         enforce=enforce, trusted=[argv])
            with open(out_path, "wb") as out:
                h = msvcrt.get_osfhandle(out.fileno())
                started = ws.start(argv, container=container, cwd=script, env=env,
                                   limits=ws.Limits(), job_name=f"Local\\hk-weg-{os.getpid()}-{mode}",
                                   stdout=h, stderr=h, debug=True)
                try:
                    result["code"] = guard.run(started)
                finally:
                    started.close()
                    guard.close()

        t = threading.Thread(target=run)
        t.start()
        t.join(60)
        assert not t.is_alive(), "the guarded jail did not end"
        with open(out_path, encoding="utf-8", errors="replace") as f:
            out = f.read()
        return result.get("code"), out, execve_guard.read_record(record)
    finally:
        for g in grants:
            g.revoke()
        container.delete()
        shutil.rmtree(base, True)


@windows
def test_a_refused_program_never_runs_and_an_allowed_one_does():
    code, out, rows = _jailed("both")
    assert code == 0
    assert "ALLOWED RAN" in out and "allowed exit 0" in out
    assert "REFUSED RAN" not in out
    assert f"refused exit {weg.EXIT_REFUSED}" in out
    assert "was not run (refused by Haskap's exec check): refused for the test" in out
    by = {r["command"]: r for r in rows}
    assert by["python -c 'print('\"'\"'ALLOWED RAN'\"'\"')' http://fine"]["decision"] == "allow"
    refused = [r for r in rows if r["decision"] == "deny"]
    assert len(refused) == 1 and refused[0]["via"] == "service"
    assert refused[0]["program"].lower().endswith("python.exe")
    assert any(r["via"] == "launch" for r in rows)


@windows
def test_a_slow_decision_holds_only_its_own_program():
    code, out, _rows = _jailed("slow")
    assert code == 0 and "SLOW RAN" in out and "QUICK RAN" in out
    quick = float(out.split("quick after")[1].split()[0])
    slow = float(out.split("slow after")[1].split()[0])
    assert quick < 1.5 <= slow, out


@windows
def test_a_program_started_out_of_sight_ends_the_whole_jail():
    code, out, rows = _jailed("escape")
    assert code == weg.EXIT_ESCAPED
    assert "ESCAPED RAN" not in out and "escape exit" not in out
    assert any(r["via"] == "escaped" and r["decision"] == "deny" for r in rows)


@windows
def test_in_audit_mode_nothing_is_refused_and_everything_is_recorded():
    code, out, rows = _jailed("both", enforce=False)
    assert code == 0 and "ALLOWED RAN" in out and "REFUSED RAN" in out
    # As on Linux, audit mode asks no one: what the service would have been asked says so.
    would = {r["command"].split()[-1] for r in rows if r.get("would") == "ask"}
    assert would == {"http://fine", "http://FORBIDDEN"}
    assert all(r["decision"] == "allow" for r in rows)


@windows
def test_this_pc_can_run_it():
    assert weg.problem() == ""


@windows
def test_the_launcher_checks_every_program_when_its_plan_asks(tmp_path):
    import json
    import subprocess
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    work = tmp_path / "work"
    work.mkdir()
    (work / "parent.py").write_text(PARENT, encoding="utf-8")
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(layout, [exe, "-I", str(work / "parent.py"), "plain"], python=exe)
    record = tmp_path / "record.jsonl"
    # No risk service: what the deterministic step passes runs, anything else is refused.
    made.plan["exec_check"] = {"enforce": True, "record": str(record), "risk": "",
                               "agent": "test"}
    r, w = os.pipe()
    try:
        # The jail's own environment (its home, temporary folder, LOCALAPPDATA), as the broker
        # sends it.
        os.write(w, json.dumps(made.rewrite_env({"PYTHONIOENCODING": "utf-8"})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()
    assert proc.returncode == 0, out
    assert "PLAIN RAN" in out and "plain exit 0" in out
    assert "ASKED RAN" not in out and f"asked exit {weg.EXIT_REFUSED}" in out
    assert "Haskap's safety check is not reachable for this entry" in out
    rows = execve_guard.read_record(record)
    assert [r["via"] for r in rows if r["decision"] == "deny"] == ["no-service"]
    assert {"launch", "classify"} <= {r["via"] for r in rows if r["decision"] == "allow"}


# A program that names its pipes as any Windows program does (not under LOCAL, as a program in
# an AppContainer must), and starts another that does the same and opens its parent's.
PIPES = r'''
import ctypes, subprocess, sys
from ctypes import wintypes as w
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateNamedPipeW.restype = k.CreateFileW.restype = w.HANDLE
BAD = w.HANDLE(-1).value

def make(name):
    h = k.CreateNamedPipeW(w.LPCWSTR(name), 3, 0, 4, 4096, 4096, 0, None)
    return "made" if h not in (None, BAD) else f"refused {ctypes.get_last_error()}"

def join(name):
    h = k.CreateFileW(w.LPCWSTR(name), 0xC0000000, 0, None, 3, 0, None)
    return "opened" if h not in (None, BAD) else f"not opened {ctypes.get_last_error()}"

# A pipe with an access list that names only its owner and SYSTEM, as some runtimes make theirs.
def make_private(name):
    sd = ctypes.c_void_p()
    ctypes.WinDLL("advapi32").ConvertStringSecurityDescriptorToSecurityDescriptorW(
        w.LPCWSTR("D:P(A;;FA;;;OW)(A;;FA;;;SY)"), 1, ctypes.byref(sd), None)
    sa = (ctypes.c_void_p * 3)(24, sd.value, 0)
    h = k.CreateNamedPipeW(w.LPCWSTR(name), 3, 0, 4, 4096, 4096, 0, sa)
    return "made" if h not in (None, BAD) else f"refused {ctypes.get_last_error()}"

# Opens the folder of all pipes as Rust's library does, to make nameless pipes in.
def folder(name="\\??\\PIPE\\"):
    text = ctypes.create_unicode_buffer(name)
    n = 2 * len(name)
    string = (ctypes.c_void_p * 2)(n | (n + 2) << 16, ctypes.addressof(text))
    attributes = (ctypes.c_void_p * 6)(48, None, ctypes.addressof(string), 0, None, None)
    h, io = w.HANDLE(), (ctypes.c_void_p * 2)()
    status = ctypes.WinDLL("ntdll").NtOpenFile(
        ctypes.byref(h), w.DWORD(0x80100000), attributes, io, w.DWORD(3), w.DWORD(0x20))
    return "opened" if status == 0 else f"not opened {status & 0xFFFFFFFF:x}"

own, outside = r"\\.\pipe\hx-own-" + sys.argv[2], sys.argv[3]
if sys.argv[1] == "parent":
    print("private", make_private(own + "-p"), join(own + "-p"), flush=True)
    print("folder", folder(), flush=True)
    print("parent", make(own), join(own), flush=True)
    print("long name", make("\\\\?\\pipe\\uv\\" + sys.argv[2]), flush=True)
    print("local", make(r"\\.\pipe\LOCAL\hx-" + sys.argv[2]), flush=True)
    make(own)
    sys.exit(subprocess.run([sys.executable, "-I", __file__, "child", *sys.argv[2:]]).returncode)
print("child", make(own + "-c"), join(own + "-c"), flush=True)
print("child to parent", join(own), flush=True)
print("outside", join(outside), flush=True)
with open("nul", "w") as f:
    print("nul", f.write("x"), flush=True)
'''


# With pipe names of its own (manifest sandbox.windows_pipes, plan "pipe_names") every program of the
#   launch makes and opens pipes by whatever name, with and without the exec check, one with an
#   access list of its own too, and opens the folder nameless ones are made in; none reaches a
#   pipe outside its container. Without, each name outside LOCAL is refused.
@windows
@pytest.mark.parametrize("given, checked", [(True, False), (True, True), (False, False)])
def test_a_launchs_programs_name_their_pipes_as_they_like(tmp_path, given, checked):
    import ctypes
    import json
    import subprocess
    from ctypes import wintypes
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    work = tmp_path / "work"
    work.mkdir()
    (work / "pipes.py").write_text(PIPES, encoding="utf-8")
    tag = f"{os.getpid()}-{tmp_path.name}"
    outside = rf"\\.\pipe\hx-outside-{tag}"
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateNamedPipeW.restype = wintypes.HANDLE
    theirs = k.CreateNamedPipeW(wintypes.LPCWSTR(outside), 3, 0, 4, 4096, 4096, 0, None)
    assert theirs not in (None, wintypes.HANDLE(-1).value)
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(
        layout, [exe, "-I", str(work / "pipes.py"), "parent", tag, outside], python=exe)
    if given:
        made.plan["pipe_names"] = True
    record = tmp_path / "record.jsonl"
    if checked:
        made.plan["exec_check"] = {"enforce": True, "record": str(record), "risk": "",
                                   "agent": "test"}
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env({"PYTHONIOENCODING": "utf-8"})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()
        k.CloseHandle(wintypes.HANDLE(theirs))
    assert proc.returncode == 0, out
    said = [line.strip() for line in out.splitlines()]
    assert "local made" in said and "nul 1" in said, out
    if given:
        assert {"parent made opened", "long name made", "child made opened",
                "child to parent opened", "private made opened", "folder opened"} <= set(said), out
    else:
        assert "parent refused 5 not opened 2" in said and "long name refused 5" in said, out
    assert any(line.startswith("outside not opened") for line in said), out
    if checked:
        rows = execve_guard.read_record(record)
        assert {"launch", "classify"} <= {r["via"] for r in rows if r["decision"] == "allow"}


def test_a_taskkill_command_is_read_as_taskkill_reads_it():
    from harness.runtime import windows_taskkill as tk

    got = tk.asked(["taskkill", "/pid", "12", "/T", "/F"])
    assert (got.pids, got.names, got.tree, got.force) == ([12], [], True, True)
    got = tk.asked(["taskkill.exe", "//F", "-im", "node*", "/fi", "PID ne 7"])
    assert (got.names, got.filters, got.force) == (["node*"], [("PID", "ne", "7")], True)
    assert "Invalid syntax" in tk.asked(["taskkill", "/F"])
    assert "not available" in tk.asked(["taskkill", "/fi", "USERNAME eq me"])
    assert tk._passes(8, "node.exe", [("PID", "ne", "7"), ("IMAGENAME", "eq", "NODE.exe")])
    assert not tk._passes(7, "node.exe", [("PID", "ne", "7")])
    # A process that is not the jail's is not there, whatever runs under that id.
    assert tk.answer(["taskkill", "/pid", str(os.getpid()), "/F"], {}) == \
        (128, "", f'ERROR: The process "{os.getpid()}" not found.\r\n')
    root = os.environ.get("SystemRoot", r"C:\Windows")
    assert tk.is_taskkill(rf"{root}\System32\taskkill.exe")
    assert not tk.is_taskkill(r"C:\work\taskkill.exe")


KILLS = r'''
import ctypes, os, subprocess, sys
full = os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
TREE = ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(120)']); print(p.pid, flush=True); time.sleep(120)")

# Runs a taskkill whose input is a pipe nothing is ever written to, as Node gives one.
def kill(*args):
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    out = p.stdout.read(), p.stderr.read()
    return p.wait(), out

def alive(pid):
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x00100000, False, pid)
    return bool(h) and k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 258

for how in ("taskkill", full):
    p = subprocess.Popen([sys.executable, "-c", TREE], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    assert alive(child)
    code, (out, err) = kill(how, "/pid", str(p.pid), "/T", "/F")
    print("tree", code, out.count("SUCCESS"), err, p.wait(), alive(child), flush=True)
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
code, (out, err) = kill("cmd", "/d", "/s", "/c", f"taskkill /pid {p.pid} /F")
print("one", code, "SUCCESS" in out, p.wait(), flush=True)
code, (out, err) = kill("taskkill", "/pid", sys.argv[1], "/T", "/F")
print("outside", code, "not found" in err, flush=True)
'''


# Windows' taskkill finds nothing in an AppContainer and waits for a password for ever: the
#   launcher does what it asks, by name or by its full path, with and without the exec check,
#   and only to the jail's own processes.
@windows
@pytest.mark.parametrize("checked", [True, False])
def test_a_jails_taskkill_ends_its_own_processes_and_no_other(tmp_path, checked):
    import json
    import subprocess
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    work = tmp_path / "work"
    work.mkdir()
    (work / "kills.py").write_text(KILLS, encoding="utf-8")
    outside = subprocess.Popen([exe, "-c", "import time; time.sleep(120)"])
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(layout, [exe, "-I", str(work / "kills.py"), str(outside.pid)],
                              python=exe)
    if checked:
        made.plan["exec_check"] = {"enforce": True, "record": str(tmp_path / "record.jsonl"),
                                   "risk": "", "agent": "test"}
    else:
        made.plan["pipe_names"] = True
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env({
            "PYTHONIOENCODING": "utf-8",
            "PATH": os.path.join(os.environ["SYSTEMROOT"], "System32")})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
        assert outside.poll() is None, out
    finally:
        os.close(r)
        made.close()
        outside.kill()
    said = [line.strip() for line in out.splitlines()]
    assert proc.returncode == 0, out
    # (A virtual environment's python.exe would add one to each tree; this is the base one.)
    assert said.count("tree 0 2  1 False") == 2, out
    assert "one 0 True 1" in said and "outside 128 True" in said, out
