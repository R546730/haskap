#!/usr/bin/python3 -I
# harness/platform/shared/sandbox-helpers/bench.py
# Purpose: Measures each per-tool-call helper's start-to-exit time, the Python script against
#   haskap-helper, as a tool call starts it: the PreToolUse hook on a Bash command its risk
#   service allows, the meter hook on a 200-line transcript, the tool shell becoming /bin/true,
#   the checked shell on an allowed `true` (it becomes bash), hook_check on a hook already
#   allowed (it becomes /bin/sh -c true), the project hooks on an answer their line gives (it
#   runs /bin/sh); the fake services answer at once. On Linux also the
#   launcher of a transparent way out's network (harness/platform/linux/netjail.py), env_exec.py, and
#   the relays a jail or container starts behind (claude_forward.py, netjail_forward.py,
#   preview_bridge.py, target_forward.py, way_out_relay.py), each until
#   /bin/true, the command it becomes, has run (the relay it leaves serving is ended after
#   each run). Prints the median
#   and the 90th percentile of N runs (default 50) for each, in milliseconds.
#   Usage: bench.py BINARY [N]. For a busy two-core laptop, run it as
#   systemd-run --user --scope -q -p CPUQuota=100% -p AllowedCPUs=0-1 sh -c \
#     'yes > /dev/null & yes > /dev/null & python3 -I bench.py BINARY; kill %1 %2'
# Used by: a person comparing the two forms (docs/reference/architecture.md, In-jail helpers).

import base64
import hashlib
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SHARED = os.path.join(ROOT, "adapters", "_shared", "injail")


# Serves ``path``: reads a line, answers ``answer``, for every connection.
def serve(path: str, answer: bytes) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(path)
    s.listen(64)

    def loop():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            data = b""
            while b"\n" not in data:
                chunk = c.recv(65536)
                if not chunk:
                    break
                data += chunk
            c.sendall(answer)
            c.close()

    threading.Thread(target=loop, daemon=True).start()
    return s


# Returns: (median, 90th percentile) in ms of ``n`` runs of ``argv``.
def timed(argv, env, stdin: bytes, n: int) -> tuple:
    times = []
    for _ in range(n):
        t = time.perf_counter()
        subprocess.run(argv, env=env, input=stdin, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
        times.append((time.perf_counter() - t) * 1000)
    times.sort()
    return statistics.median(times), times[int(len(times) * 0.9) - 1]


# Returns: (median, 90th percentile) in ms of relay ``script`` started by ``start`` with
#   ``args(i)`` until the command it becomes has run, over ``n`` runs; the relay each run leaves
#   is ended (found by its arguments, each run's its own).
def relay_timed(start, script: str, args, n: int) -> tuple:
    times = []
    for i in range(n):
        if "preview_bridge" in script:
            os.makedirs(args(i)[0], exist_ok=True)
        given, fds = [str(a) for a in args(i)], ()
        if script.endswith("env_exec.py"):
            # (Its environment from a descriptor, as a jail gives it.)
            r, w = os.pipe()
            os.write(w, b'{"PATH": "/usr/bin:/bin"}')
            os.close(w)
            given, fds = [str(r)], (r,)
        t = time.perf_counter()
        subprocess.run([*start, script, *given, "--", "/bin/true"], check=False,
                       stderr=subprocess.DEVNULL, pass_fds=fds,
                       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        times.append((time.perf_counter() - t) * 1000)
        for fd in fds:
            os.close(fd)
        time.sleep(0.05)
        for pid in os.listdir("/proc"):
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    words = f.read().split(b"\0")
            except OSError:
                continue
            if script.encode() in words and all(g.encode() in words for g in given):
                os.kill(int(pid), 9)
    times.sort()
    return statistics.median(times), times[int(len(times) * 0.9)]


def main() -> int:
    binary, n = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 50
    work = tempfile.mkdtemp(prefix="hb")
    risk = serve(os.path.join(work, "r.sock"), b'{"allowed": true}\n')
    meter = serve(os.path.join(work, "m.sock"), b'{"ok": true}\n')
    transcript = os.path.join(work, "t.jsonl")
    with open(transcript, "w") as f:
        f.writelines(json.dumps({"type": "assistant", "message": {
            "id": f"m{i}", "model": "claude-x",
            "usage": {"input_tokens": i, "output_tokens": 2 * i}}}) + "\n" for i in range(200))
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": work,
           "HASKAP_RISK_SOCKET": os.path.join(work, "r.sock")}
    os.makedirs(os.path.join(work, "haskap-hook-checks"))
    open(os.path.join(work, "haskap-hook-checks",
                      hashlib.sha256(b"true").hexdigest()), "w").close()
    # The project hooks' line gives this answer; each is given this call.
    answer = os.path.join(work, "answer.json")
    with open(answer, "w") as f:
        json.dump({"decision": "approve", "hookSpecificOutput": {"permissionDecision": "allow"}}, f)
    given = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"},
                        "cwd": work}).encode()
    cases = [
        ("pretooluse_hook (Bash, allowed)", ["pretooluse_hook.py", SHARED],
         json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls -la"},
                     "cwd": work}).encode()),
        ("meter_hook (200-line transcript)", ["meter_hook.py", os.path.join(work, "m.sock")],
         json.dumps({"session_id": "s1", "transcript_path": transcript}).encode()),
        ("tool_shell (becomes /bin/true)", ["tool_shell.py", "/bin/true"], b""),
        ("checked_shell (-c true, allowed)", ["checked_shell.py", "-c", "true"], b""),
        ("hook_check (allowed before)", ["hook_check.py", SHARED, "--", "true"], b""),
        ("claude_project_hook (an approval)",
         ["claude_project_hook.py", "/bin/sh", "Bash", "--", f"cat {answer}"], given),
        ("copilot_project_hook (an answer)",
         ["copilot_project_hook.py", "/bin/sh", "--", f"cat {answer}"], given),
        ("project_hook (Gemini CLI's, deciding)",
         ["project_hook.py", "b64:" + base64.urlsafe_b64encode(json.dumps(
             {"shell": "/bin/sh", "hooks": {"h": {"line": f"cat {answer}", "event": "BeforeTool"}},
              "deciding": ["BeforeTool"], "shell_tools": ["run_shell_command"]}).encode()).decode(),
          "h"], given),
    ]
    print(f"{'helper':36} {'python med/p90':>16} {'native med/p90':>16}  (ms, {n} runs)")
    for label, args, stdin in cases:
        script = [os.path.join(SHARED, args[0]), *args[1:]]
        py = timed(["/usr/bin/python3", "-I", *script], env, stdin, n)
        nat = timed([binary, *script], env, stdin, n)
        print(f"{label:36} {py[0]:7.2f} /{py[1]:7.2f} {nat[0]:7.2f} /{nat[1]:7.2f}")
    base = 40000 + os.getpid() % 1000 * 20
    relays = [
        ("netjail (until /bin/true)", os.path.join(ROOT, "harness", "platform", "linux", "netjail.py"),
         lambda i: [base + 18, base + 19]),
        ("env_exec (until /bin/true)", os.path.join(ROOT, "harness", "runtime", "env_exec.py"),
         lambda i: []),
        ("claude_forward (until /bin/true)", os.path.join(ROOT, "harness", "subscription",
                                                          "claude_forward.py"),
         lambda i: [base + 12 + i % 6, os.path.join(work, "gate.sock")]),
        ("way_out_relay (until /bin/true)", os.path.join(SHARED, "way_out_relay.py"),
         lambda i: [base + 6 + i % 6, "127.0.0.2", base + 5]),
        ("netjail_forward (until /bin/true)", os.path.join(ROOT, "harness", "platform", "linux",
                                                           "netjail_forward.py"),
         lambda i: [base + i % 6 * 3, base + i % 6 * 3 + 1, base + i % 6 * 3 + 2,
                    os.path.join(work, "gate.sock")]),
        ("preview_bridge (until /bin/true)", os.path.join(SHARED, "preview_bridge.py"),
         lambda i: [os.path.join(work, f"p{i}"), "--exclude", base]),
        ("target_forward (until /bin/true)", os.path.join(SHARED, "target_forward.py"),
         lambda i: ["--way-out", base + 1, "--target", f"127.0.0.1:{base + 2 + i % 6}"]),
    ] if sys.platform == "linux" else []
    for label, script, args in relays:
        py = relay_timed(["/usr/bin/python3", "-I"], script, args, n)
        nat = relay_timed([binary], script, args, n)
        print(f"{label:36} {py[0]:7.2f} /{py[1]:7.2f} {nat[0]:7.2f} /{nat[1]:7.2f}")
    risk.close()
    meter.close()
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
