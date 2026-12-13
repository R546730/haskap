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
