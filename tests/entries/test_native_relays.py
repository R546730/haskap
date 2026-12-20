# tests/entries/test_native_relays.py
# Purpose: haskap-helper's native preview bridge and target forwarder
#   (harness/platform/shared/sandbox-helpers/src/preview_bridge.rs, target_forward.rs) against the Python scripts they
#   stand in for (adapters/_shared/injail/preview_bridge.py, target_forward.py: the reference),
#   each run both ways in a network and pid namespace of its own: for the bridge, the ports it
#   lists, and what each connection to bridge.sock and to its socket home (--dial) gets for
#   generated first lines; for the forwarder, what each client of a target gets and what the
#   way out is sent for generated way-out answers; and for both, how the command is found and
#   started (PATH, a missing program, a port it cannot listen on), all of which must be the same.
#   The binary acts only for an unchanged script, and the lookup chooses it on Linux alone.
# Used by: pytest (needs a built haskap-helper: cargo build --release in harness/platform/shared/sandbox-helpers, and a
#   sandbox with ip and nft; skipped without them).

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from adapters._shared.injail import helper_bin
from tests.platform.linux.test_native_netjail_forward import _ready, exceptions, jailed

PYTHON = "/usr/bin/python3"
SHARED = Path(helper_bin.HERE)
BRIDGE, FORWARD = SHARED / "preview_bridge.py", SHARED / "target_forward.py"
BINARY = helper_bin.built() if sys.platform == "linux" else None
SEED = 20261220

pytestmark = [
    pytest.mark.skipif(BINARY is None, reason="no current haskap-helper is built "
                                              "(cargo build --release in harness/platform/shared/sandbox-helpers)"),
    pytest.mark.skipif(not _ready(), reason="no sandbox, or ip, nft or unshare are missing"),
]


# Returns: Each form's start of ``script``: the Python, and the binary.
def forms(script: Path) -> dict:
    return {"python": [PYTHON, "-I", str(script)], "native": [str(BINARY), str(script)]}


# Writes the probe ``text`` in a folder of its own. Returns: its path.
def probe(text: str) -> str:
    p = os.path.join(tempfile.mkdtemp(prefix="nrp"), "probe.py")
    Path(p).write_text(text)
    return p


# ------------------------------------------------------------------------- the preview bridge

# The command behind the bridge: serves loopback ports (each answering "S<port>:" and what it
# was sent, up to END), waits for ports.json, then runs the cases (each a connection to
# bridge.sock, or to one of the bridge's connections home, with its first line and payload),
# writing what each got.
BRIDGE_PROBE = r"""
import concurrent.futures, json, os, socket, sys, threading, time
cases, out, where, dial = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3], sys.argv[4]
def server(family, host, port):
    s = socket.socket(family)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port)); s.listen(64)
    def one(c):
        got = b""
        c.settimeout(10)
        try:
            while not got.endswith(b"END"):
                chunk = c.recv(65536)
                if not chunk:
                    break
                got += chunk
            c.sendall(b"S%d:" % port + got)
        except OSError:
            pass
        c.close()
    def loop():
        while True:
            c, _ = s.accept()
            threading.Thread(target=one, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
for fam, host, port in ((socket.AF_INET, "127.0.0.1", 5173), (socket.AF_INET, "127.0.0.1", 8000),
                        (socket.AF_INET6, "::1", 8100), (socket.AF_INET, "0.0.0.0", 8200),
                        (socket.AF_INET, "127.0.0.1", 900), (socket.AF_INET, "127.0.0.1", 9999),
                        (socket.AF_INET, "127.0.0.2", 8300)):
    server(fam, host, port)
home = socket.socket(socket.AF_UNIX); home.bind(dial); home.listen(64)
for _ in range(100):
    try:
        listed = json.load(open(os.path.join(where, "ports.json")))
        if 5173 in listed["ports"] and 8100 in listed["ports"]:
            break
    except (OSError, ValueError):
        pass
    time.sleep(0.1)
lock = threading.Lock()
def one(c):
    data = bytes.fromhex(c["data"])
    try:
        if c["home"]:
            with lock:
                s, _ = home.accept()
        else:
            s = socket.socket(socket.AF_UNIX); s.connect(os.path.join(where, "bridge.sock"))
        s.settimeout(8)
        s.sendall(data)
        if c.get("shut"):
            s.shutdown(socket.SHUT_WR)
        got = b""
        while True:
            chunk = s.recv(65536)
            if not chunk or (c.get("lines") and got.count(b"\n") >= 2):
                break
            got += chunk
        return [got.hex(), None]
    except OSError as e:
        return [None, type(e).__name__]
with concurrent.futures.ThreadPoolExecutor(16) as pool:
    got = list(pool.map(one, cases))
json.dump({"cases": got, "ports": listed["ports"], "at": repr(type(listed.get("at")).__name__),
           "relay": os.readlink("/proc/2/exe").rsplit("/", 1)[-1]}, open(out, "w"))
"""

LINES = [b"5173\n", b" 5173 \n", b"+5173\n", b"5_173\n", b"51__73\n", b"05173\n", b"abc\n",
         b"99999\n", b"80\n", b"900\n", b"9999\n", b"8100\n", b"8200\n", b"8000\r\n", b"5173abcd",
         b"\n", b"-1\n", b"8300\n", b"1023\n", b"\t8000\x0b\n", b"8000 1\n", b"\xff\n", b"ports\n"]


# Returns: ``n`` generated bridge cases: a first line and payload, to bridge.sock or home.
def bridge_cases(r: random.Random, n: int) -> list:
    cases = []
    for _ in range(n):
        line = r.choice(LINES)
        home = r.random() < 0.3
        if line == b"ports\n":
            cases.append({"home": home, "data": line.hex(), "lines": True})
            continue
        payload = r.randbytes(r.randrange(0, 3000)).replace(b"END", b"") + b"END"
        cases.append({"home": home, "data": (line + payload).hex()})
    # A first line that never ends: the connection closed first.
    cases.append({"home": False, "data": b"5173".hex(), "shut": True})
    return cases


def test_the_bridge_is_the_same_on_generated_first_lines():
    r = random.Random(SEED)
    cases = bridge_cases(r, 300)
    # (Each connection home is accepted once: no more of them than the bridge keeps open over
    # the run, which it replaces as they are used.)
    out = {}
    text = probe(BRIDGE_PROBE)
    for name, start in forms(BRIDGE).items():
        folder = tempfile.mkdtemp(prefix="nrb", dir="/tmp")
        try:
            Path(folder, "cases.json").write_text(json.dumps(cases))
            dial = os.path.join(folder, "d.sock")
            code, stdout, stderr = jailed(start, [folder, "--exclude", "9999", "--dial", dial],
                                          [PYTHON, "-I", text, os.path.join(folder, "cases.json"),
                                           os.path.join(folder, "out.json"), folder, dial])
            assert code == 0, (code, stdout, stderr)
            got = json.loads(Path(folder, "out.json").read_text())
            out[name] = got
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    py, native = out["python"], out["native"]
    assert py["ports"] == native["ports"] == [5173, 8000, 8100, 8200]
    assert py["at"] == native["at"] == "'float'"
    for i, (a, b) in enumerate(zip(py["cases"], native["cases"], strict=True)):
        assert a == b, f"case {i} {cases[i]!r}\npython: {a!r}\nnative: {b!r}"
    assert native["relay"] == "haskap-helper" and py["relay"].startswith("python3")


# ------------------------------------------------------------------------- the target forwarder

# The command behind the forwarder: a stand-in way out on 127.0.0.1:WAY that answers each
# target's CONNECTs from its queue in turn (answer, bytes of the tunnel to read, reply) and
# records each, then the clients, each target's cases one after another.
FORWARD_PROBE = r"""
import collections, concurrent.futures, json, socket, sys, threading
cases, out, way = json.load(open(sys.argv[1])), sys.argv[2], int(sys.argv[3])
answers = {k: collections.deque(v) for k, v in json.load(open(sys.argv[4])).items()}
seen = []
lock = threading.Lock()
w = socket.socket(); w.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
w.bind(("127.0.0.1", way)); w.listen(64)
def one_way(c):
    c.settimeout(10)
    data = b""
    try:
        while b"\r\n\r\n" not in data:
            chunk = c.recv(65536)
            if not chunk:
                break
            data += chunk
        target = data.split(b" ")[1].decode() if data.count(b" ") else ""
        with lock:
            answer, want, reply = answers[target].popleft()
        answer, reply = bytes.fromhex(answer), bytes.fromhex(reply)
        c.sendall(answer)
        tunnel = b""
        if want >= 0:
            while len(tunnel) < want:
                chunk = c.recv(65536)
                if not chunk:
                    break
                tunnel += chunk
            c.sendall(reply)
        with lock:
            seen.append([data.hex(), tunnel.hex()])
    except (OSError, KeyError, IndexError) as e:
        with lock:
            seen.append([data.hex(), type(e).__name__])
    c.close()
def loop():
    while True:
        c, _ = w.accept()
        threading.Thread(target=one_way, args=(c,), daemon=True).start()
threading.Thread(target=loop, daemon=True).start()
def client(c):
    try:
        s = socket.create_connection((c["host"], c["port"]), timeout=10)
        s.sendall(bytes.fromhex(c["data"]))
        got = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
        return [got.hex(), None]
    except OSError as e:
        return [None, type(e).__name__]
by_target = collections.defaultdict(list)
for i, c in enumerate(cases):
    by_target[(c["host"], c["port"])].append(i)
results = [None] * len(cases)
def run(ids):
    for i in ids:
        results[i] = client(cases[i])
with concurrent.futures.ThreadPoolExecutor(32) as pool:
    list(pool.map(run, by_target.values()))
json.dump({"cases": results, "seen": sorted(seen)}, open(out, "w"))
"""

WAY = 18080
# The way out's answers, and whether the forwarder goes on with each (then the tunnel is read).
GO = [b"HTTP/1.1 200 Connection established\r\n\r\n", b"HTTP/1.0 200 OK\r\n\r\n",
      b"HTTP/1.1 200\r\n\r\n", b"HTTP/1.1 200 OK\r\n\r\nearly bytes"]
# (Each refusal with bytes after it, which a forwarder that went on would pass to the client.)
STOP = [b"HTTP/1.1 403 Forbidden\r\n\r\nnot for the client", b"HTTP/1.1 2000 Odd\r\n\r\nnor this",
        b"", b"HTTP/1.1 502 x\r\nX: 200 \r\n\r\nnor this", b"HTTP/1.1 200 OK", b"x" * 70000,
        b"HTTP/1.1 200OK\r\n\r\nnor this", b"HTTP/1.1 200\tOK\r\n\r\nnor this"]


# Returns: (cases, the way out's answers by target, the forwarder's --target options) for
#   ``n`` generated connections over 12 targets on 127.0.0.1 and ::1.
def forward_cases(r: random.Random, n: int):
    targets = [("127.0.0.1" if k % 3 else "::1", 20001 + k) for k in range(12)]
    cases, answers = [], {}
    for _ in range(n):
        host, port = r.choice(targets)
        key = f"{host}:{port}"
        if r.random() < 0.6:
            data = r.randbytes(r.randrange(1, 4000))
            answer, want = r.choice(GO), len(data)
        else:
            # (Sends nothing: what it sent would be left unread, its ending a matter of timing.)
            data, answer, want = b"", r.choice(STOP), -1
        reply = r.choice([b"", b"reply to " + key.encode(), r.randbytes(9000)])
        answers.setdefault(key, []).append([answer.hex(), want, reply.hex()])
        cases.append({"host": host, "port": port, "data": data.hex()})
    opts = [x for h, p in targets for x in ("--target", f"{h}:{p}")]
    return cases, answers, opts


def test_the_forwarder_is_the_same_on_generated_connections_and_answers():
    r = random.Random(SEED + 1)
    cases, answers, opts = forward_cases(r, 400)
    out = {}
    text = probe(FORWARD_PROBE)
    for name, start in forms(FORWARD).items():
        folder = tempfile.mkdtemp(prefix="nrf")
        try:
            Path(folder, "cases.json").write_text(json.dumps(cases))
            Path(folder, "answers.json").write_text(json.dumps(answers))
            code, stdout, stderr = jailed(start, ["--way-out", str(WAY), *opts],
                                          [PYTHON, "-I", text, os.path.join(folder, "cases.json"),
                                           os.path.join(folder, "out.json"), str(WAY),
                                           os.path.join(folder, "answers.json")])
            assert code == 0, (code, stdout, stderr)
            out[name] = (json.loads(Path(folder, "out.json").read_text()), exceptions(stderr))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    (py, py_err), (native, native_err) = out["python"], out["native"]
    for i, (a, b) in enumerate(zip(py["cases"], native["cases"], strict=True)):
        assert a == b, f"case {i} {cases[i]!r}\npython: {a!r}\nnative: {b!r}"
    assert py["seen"] == native["seen"]
    assert py_err == native_err


# ------------------------------------------------------------------------- the command's start

START = r"""#!/bin/sh
echo "argv:"; /usr/bin/od -An -tx1 -v /proc/$$/cmdline | /usr/bin/tr -d ' \n'; echo
echo "env:"; /usr/bin/od -An -tx1 -v /proc/$$/environ | /usr/bin/tr -d ' \n'; echo
while IFS= read -r line; do case $line in SigIgn:*|SigBlk:*) echo "$line" ;; esac; done < /proc/$$/status
echo "fds: $(/usr/bin/ls /proc/$$/fd | /usr/bin/sort -n | /usr/bin/tr '\n' ' ')"
"""


# Returns: Each form of ``script``'s (exit status, the command's report, stderr as compared),
#   started with ``relay`` arguments before ``command`` with environment ``env`` (each a
#   function of a folder of the run's own, named <F> in what is compared).
def both_started(script, relay, command, env):
    out = {}
    for name, start in forms(script).items():
        folder = tempfile.mkdtemp(prefix="nrs")
        try:
            Path(folder, "start.sh").write_text(START)
            os.chmod(os.path.join(folder, "start.sh"), 0o755)
            Path(folder, "closed").mkdir(mode=0o000)
            got = jailed(start, relay(folder), command(folder), env=env(folder))
            out[name] = (got[0], got[1].replace(folder.encode(), b"<F>")
                         .replace(folder.encode().hex().encode(), b"<FH>"),
                         [ln.replace(folder.encode(), b"<F>") for ln in exceptions(got[2])])
        finally:
            os.chmod(os.path.join(folder, "closed"), 0o700)
            shutil.rmtree(folder, ignore_errors=True)
    return out["python"], out["native"]


COMMANDS = [
    lambda f: [os.path.join(f, "start.sh"), "a b", "\xe9"],
    lambda f: ["start.sh", "x"],
    lambda f: ["nonexistent-program"],
    lambda f: ["/nonexistent/program"],
    lambda f: ["closed-program"],
]
ENVIRONS = [
    lambda f: {"PATH": f"/usr/bin:{f}", "LANG": "C.UTF-8"},
    lambda f: {"PATH": f"{f}/closed:/nonexistent:{f}", "LANG": "C.UTF-8"},
    lambda f: {"LANG": "C.UTF-8"},
    lambda f: {"PATH": "", "LANG": "C.UTF-8"},
    lambda f: {"PATH": f"{f}/:/usr/bin", "LANG": "C.UTF-8"},
]


@pytest.mark.parametrize("script", [BRIDGE, FORWARD], ids=["bridge", "forward"])
@pytest.mark.parametrize("c", range(len(COMMANDS)))
@pytest.mark.parametrize("e", range(len(ENVIRONS)))
def test_the_command_is_found_and_started_the_same(script, c, e):
    def relay(f):
        return ([f, "--exclude", "9999"] if script == BRIDGE
                else ["--way-out", str(WAY), "--target", "127.0.0.1:20001"])
    py, native = both_started(script, relay, COMMANDS[c], ENVIRONS[e])
    assert py == native


def test_a_target_port_it_cannot_listen_on_stops_the_run_the_same():
    py, native = both_started(
        FORWARD, lambda f: ["--way-out", str(WAY), "--target", "127.0.0.1:20001",
                            "--target", "127.0.0.1:20001"],
        lambda f: [os.path.join(f, "start.sh")], ENVIRONS[0])
    assert py == native and py[0] == 70
    assert py[2] == [(b"Haskap could not listen for the target app here: [Errno 98] Address "
                      b"already in use")]


# ------------------------------------------------------------------------- choosing the binary

def test_the_lookup_chooses_the_binary_for_these_relays_on_linux_alone(tmp_path, monkeypatch):
    monkeypatch.delenv(helper_bin.ENV, raising=False)
    for script in (BRIDGE, FORWARD):
        assert helper_bin.argv(script, "x")[:2] == [BINARY, str(script)]
        copy = tmp_path / script.name
        shutil.copy(script, copy)
        assert helper_bin.binary(copy) is None
    monkeypatch.setattr(sys, "platform", "darwin")
    assert helper_bin.binary(BRIDGE) is None and helper_bin.binary(FORWARD) is None


# ------------------------------------------------------------------------- the container relay

RELAY = SHARED / "way_out_relay.py"
# The command behind the container relay: a stand-in way out on 127.0.0.2:3128 (answering
# "W:" and what it was sent, up to END), then the cases, each a connection to the relay's port.
CONTAINER_PROBE = r"""
import concurrent.futures, json, socket, sys, threading
cases, out = json.load(open(sys.argv[1])), sys.argv[2]
w = socket.socket(); w.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
w.bind(("127.0.0.2", 3128)); w.listen(64)
def one(c):
    got = b""
    c.settimeout(10)
    try:
        while not got.endswith(b"END"):
            chunk = c.recv(65536)
            if not chunk:
                break
            got += chunk
        c.sendall(b"W:" + got)
    except OSError:
        pass
    c.close()
threading.Thread(target=lambda: [threading.Thread(target=one, args=(w.accept()[0],),
                 daemon=True).start() for _ in iter(int, 1)], daemon=True).start()
def client(c):
    try:
        s = socket.create_connection(("127.0.0.1", 18080), timeout=10)
        s.sendall(bytes.fromhex(c))
        got = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
        return [got.hex(), None]
    except OSError as e:
        return [None, type(e).__name__]
with concurrent.futures.ThreadPoolExecutor(16) as pool:
    json.dump(list(pool.map(client, cases)), open(out, "w"))
"""


def test_the_container_relay_carries_the_same_on_generated_connections():
    r = random.Random(SEED + 2)
    cases = [(r.randbytes(r.randrange(0, 5000)).replace(b"END", b"") + b"END").hex()
             for _ in range(200)]
    text = probe(CONTAINER_PROBE)
    out = {}
    for name, start in forms(RELAY).items():
        folder = tempfile.mkdtemp(prefix="nrc")
        try:
            Path(folder, "cases.json").write_text(json.dumps(cases))
            code, _stdout, stderr = jailed(start, ["18080", "127.0.0.2", "3128"],
                                           [PYTHON, "-I", text, os.path.join(folder, "cases.json"),
                                            os.path.join(folder, "out.json")])
            assert code == 0, (code, stderr)
            out[name] = json.loads(Path(folder, "out.json").read_text())
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    assert out["python"] == out["native"]
    assert all(got and bytes.fromhex(got[0]).startswith(b"W:") for got in out["native"])


@pytest.mark.parametrize("c", range(len(COMMANDS)))
@pytest.mark.parametrize("e", range(len(ENVIRONS)))
def test_the_container_relay_starts_its_command_the_same(c, e):
    py, native = both_started(RELAY, lambda f: ["18080", "127.0.0.2", "3128"], COMMANDS[c],
                              ENVIRONS[e])
    assert py == native


# Takes 127.0.0.1:18080 (kept across exec), then becomes the relay given after it: its port is
# then served already, as on the daemon's own network.
HOLD = r"""
import os, socket, sys
s = socket.socket(); s.bind(("127.0.0.1", 18080)); s.listen(1); os.set_inheritable(s.fileno(), True)
os.execv(sys.argv[1], sys.argv[1:])
"""


def test_a_container_relay_whose_port_is_served_only_starts_the_command():
    out = {}
    folder = tempfile.mkdtemp(prefix="nrh")
    try:
        Path(folder, "start.sh").write_text(START)
        os.chmod(os.path.join(folder, "start.sh"), 0o755)
        for name, start in forms(RELAY).items():
            got = jailed([PYTHON, "-I", "-c", HOLD, *start], ["18080", "127.0.0.2", "3128"],
                         [os.path.join(folder, "start.sh")], env=ENVIRONS[0](folder))
            out[name] = (got[0], got[1].replace(folder.encode(), b"<F>"), exceptions(got[2]))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert out["python"] == out["native"] and out["native"][0] == 0
