#!/usr/bin/python3 -I
# native/helpers/bench.py
# Purpose: Measures each per-tool-call helper's start-to-exit time, the Python script against
#   haskap-helper, as a tool call starts it: the PreToolUse hook on a Bash command its risk
#   service allows, the meter hook on a 200-line transcript, the tool shell becoming /bin/true,
#   the checked shell on an allowed `true` (it becomes bash), hook_check on a hook already
#   allowed (it becomes /bin/sh -c true); the fake services answer at once. On Linux also the
#   transparent way out's relay (harness/runtime/netjail_forward.py) until /bin/true, the
#   command it becomes, has run (the relay it leaves serving is ended after each run). Prints the median
#   and the 90th percentile of N runs (default 50) for each, in milliseconds.
#   Usage: bench.py BINARY [N]. For a busy two-core laptop, run it as
#   systemd-run --user --scope -q -p CPUQuota=100% -p AllowedCPUs=0-1 sh -c \
#     'yes > /dev/null & yes > /dev/null & python3 -I bench.py BINARY; kill %1 %2'
# Used by: a person comparing the two forms (docs/reference/architecture.md, In-jail helpers).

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


# Returns: (median, 90th percentile) in ms of the relay started by ``start`` until the command
#   it becomes has run, over ``n`` runs, each on loopback ports of its own; the relay each run
#   leaves is ended (found by those ports).
def relay_timed(start, work: str, n: int) -> tuple:
    relay = os.path.join(ROOT, "harness", "runtime", "netjail_forward.py")
    times = []
    for i in range(n):
        ports = [str(40000 + os.getpid() % 1000 * 20 + i % 6 * 3 + k) for k in range(3)]
        t = time.perf_counter()
        subprocess.run([*start, relay, *ports, os.path.join(work, "gate.sock"), "--", "/bin/true"],
                       check=False)
        times.append((time.perf_counter() - t) * 1000)
        time.sleep(0.05)
        for pid in os.listdir("/proc"):
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    words = f.read().split(b"\0")
            except OSError:
                continue
            if [p.encode() for p in ports] == [w for w in words if w in
                                               {p.encode() for p in ports}][:3] \
                    and relay.encode() in words:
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
    cases = [
        ("pretooluse_hook (Bash, allowed)", ["pretooluse_hook.py", SHARED],
         json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls -la"},
                     "cwd": work}).encode()),
        ("meter_hook (200-line transcript)", ["meter_hook.py", os.path.join(work, "m.sock")],
         json.dumps({"session_id": "s1", "transcript_path": transcript}).encode()),
        ("tool_shell (becomes /bin/true)", ["tool_shell.py", "/bin/true"], b""),
        ("checked_shell (-c true, allowed)", ["checked_shell.py", "-c", "true"], b""),
        ("hook_check (allowed before)", ["hook_check.py", SHARED, "--", "true"], b""),
    ]
    print(f"{'helper':36} {'python med/p90':>16} {'native med/p90':>16}  (ms, {n} runs)")
    for label, args, stdin in cases:
        script = [os.path.join(SHARED, args[0]), *args[1:]]
        py = timed(["/usr/bin/python3", "-I", *script], env, stdin, n)
        nat = timed([binary, *script], env, stdin, n)
        print(f"{label:36} {py[0]:7.2f} /{py[1]:7.2f} {nat[0]:7.2f} /{nat[1]:7.2f}")
    if sys.platform == "linux":
        py = relay_timed(["/usr/bin/python3", "-I"], work, n)
        nat = relay_timed([binary], work, n)
        label = "netjail_forward (until /bin/true)"
        print(f"{label:36} {py[0]:7.2f} /{py[1]:7.2f} {nat[0]:7.2f} /{nat[1]:7.2f}")
    risk.close()
    meter.close()
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
