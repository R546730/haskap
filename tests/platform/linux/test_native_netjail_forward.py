# tests/platform/linux/test_native_netjail_forward.py
# Purpose: haskap-helper's native relay (harness/platform/shared/sandbox-helpers/src/netjail_forward.rs) against the
#   Python relay it stands in for (harness/platform/linux/netjail_forward.py: the reference), in the
#   network harness.platform.linux.netjail makes, each form behind the same stand-in gate: thousands
#   of generated DNS queries over UDP and TCP (A, MX and others, broken ones included) against
#   generated gate answers (addresses, mail servers, refusals, odd and broken JSON), TLS
#   ClientHellos and HTTP request heads sent to ports 80 and 443, a server that speaks first
#   (port 25), the plain port, and the gate's answers to each connection; every byte each
#   client received, every request the gate was sent, and each exception a thread of the
#   Python dies of (only its traceback's last line) must be the same. Also the command's whole
#   start (argv, environment, signals, descriptors) with and without --env-fd, a broken
#   environment's errors, a port it cannot listen on; that the binary relays natively only for
#   an unchanged script without --intercept, and that the runners' lookup chooses it for the
#   relay on Linux alone and the jail starts it.
# Used by: pytest (needs a built haskap-helper: cargo build --release in harness/platform/shared/sandbox-helpers, and a
#   sandbox with ip and nft; skipped without them).

from __future__ import annotations

import json
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from adapters._shared.injail import helper_bin
from harness.platform.linux import netjail, netjail_forward
from harness.runtime import jail

PYTHON = "/usr/bin/python3"
SCRIPT = Path(netjail_forward.__file__)
BINARY = helper_bin.built() if sys.platform == "linux" else None
SEED = 20261219
PLAIN, TCP, DNS = 18080, 18443, 18053


def _ready() -> bool:
    try:
        from tests.entries.test_run_entry import _bwrap_works
    except ImportError:
        return False
    return (_bwrap_works() and Path("/usr/sbin/ip").is_file() and Path("/usr/sbin/nft").is_file()
            and Path("/usr/bin/unshare").is_file())


pytestmark = [
    pytest.mark.skipif(BINARY is None, reason="no current haskap-helper is built "
                                              "(cargo build --release in harness/platform/shared/sandbox-helpers)"),
    pytest.mark.skipif(not _ready(), reason="no sandbox, or ip, nft or unshare are missing"),
]

FORMS = {"python": [PYTHON, "-I", str(SCRIPT)], "native": [str(BINARY), str(SCRIPT)]}


# ------------------------------------------------------------------------- the stand-in gate

# The run's gate, standing in: each connection's first request (to its blank line) is
# recorded and answered from the tables by its first line: RESOLVE and MX by name; CONNECT by
# address, and PLAIN by id, with (answer, bytes to read, reply): the answer, then (for an
# answer the relay goes on with) that many bytes of the tunnel read and recorded, then the
# reply, then the connection closed. Anything else is recorded and closed.
class Gate:
    def __init__(self, path: str, resolve=None, mx=None, tunnels=None) -> None:
        self.path, self.got = path, []
        self.resolve, self.mx, self.tunnels = resolve or {}, mx or {}, tunnels or {}
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(512)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn) -> None:
        conn.settimeout(15)
        data, tunnel = b"", b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            words = head.split(b"\r\n", 1)[0].split(b" ")
            verb, what = words[0], (words[1] if len(words) > 1 else b"")
            if verb == b"RESOLVE":
                conn.sendall(self.resolve.get(what, b"HTTP/1.1 403 Forbidden\r\n\r\n"))
            elif verb == b"MX":
                conn.sendall(self.mx.get(what, b"HTTP/1.1 403 Forbidden\r\n\r\n"))
            elif verb in (b"CONNECT", b"PLAIN") and what.rsplit(b":", 1)[0] in self.tunnels:
                answer, want, reply = self.tunnels[what.rsplit(b":", 1)[0]]
                conn.sendall(answer)
                # (An answer without its blank line leaves the relay waiting: closed at once.)
                if answer.startswith(b"HTTP/1.1 200") and b"\r\n\r\n" in answer:
                    tunnel = rest
                    while len(tunnel) < want:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        tunnel += chunk
                    conn.sendall(reply)
        except OSError as e:
            tunnel += f"<{type(e).__name__}>".encode()
        finally:
            conn.close()
            with self.lock:
                self.got.append((data, tunnel))

    def close(self) -> None:
        self.sock.close()


# ------------------------------------------------------------------------- running a relay

# The command each relay becomes: runs the cases in argv[1] (JSON) at once, 48 at a time,
# writing each one's outcome to argv[2]; then, for the start tests, what it is told.
PROBE = r"""
import concurrent.futures, json, os, socket, sys
def one(c):
    data = bytes.fromhex(c.get("data", ""))
    try:
        if c["kind"] == "udp":
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(2)
            s.sendto(data, ("192.0.2.53", 53))
            try:
                return s.recv(70000).hex()
            except TimeoutError:
                return None
        s = socket.create_connection((c["host"], c["port"]), timeout=12)
        out = b""
        if c.get("greet"):
            # (A server that speaks first: its greeting, or the end, before anything is sent.)
            out = s.recv(65536)
            if not out:
                return ["", None]
        s.sendall(data)
        if c.get("shut"):
            s.shutdown(socket.SHUT_WR)
        try:
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                out += chunk
            return [out.hex(), None]
        except OSError as e:
            return [out.hex(), type(e).__name__]
    except OSError as e:
        return [None, type(e).__name__]
cases = json.load(open(sys.argv[1]))
with concurrent.futures.ThreadPoolExecutor(48) as pool:
    got = list(pool.map(one, cases))
json.dump(got, open(sys.argv[2], "w"))
"""

_PROBE: list = []


# Returns: The probe's path (one for the session).
def probe() -> str:
    if not _PROBE:
        p = os.path.join(tempfile.mkdtemp(prefix="njp"), "probe.py")
        Path(p).write_text(PROBE)
        _PROBE.append(p)
    return _PROBE[0]


# Returns: (exit status, stdout, stderr) of relay ``start`` with ``relay`` arguments then
#   ``command``, in netjail's network (ports 80, 443 and 25 to the relay) and a pid namespace
#   of its own, so the relay ends with the command.
def jailed(start, relay, command, *, pass_fds=(), env=None, timeout=180):
    argv = [PYTHON, "-I", netjail.__file__, str(TCP), str(DNS), "--ports", "25", "--",
            "/usr/bin/unshare", "--pid", "--fork", "--mount-proc", "--kill-child", "--",
            *start, *relay, "--", *command]
    p = subprocess.run(argv, capture_output=True, timeout=timeout, pass_fds=pass_fds,
                       env=env if env is not None else {"PATH": "/usr/bin:/bin",
                                                        "LANG": "C.UTF-8"}, check=False)
    return p.returncode, p.stdout, p.stderr


# Returns: The last line of each traceback in ``stderr`` (each line, for the binary), sorted.
def exceptions(stderr: bytes) -> list:
    skip = (b"Exception in thread", b"Traceback (most recent call last):", b"During handling",
            b"The above exception")
    return sorted(ln for ln in stderr.splitlines()
                  if ln and not ln[:1].isspace() and not ln.startswith(skip))


# Returns: Each form's outcome of ``cases`` against a gate with ``tables``: what each client
#   got, what the gate was sent (sorted), and the threads' exceptions.
def both(cases, tables, gate=True):
    out = {}
    for name, start in FORMS.items():
        folder = tempfile.mkdtemp(prefix="njf")
        try:
            g = Gate(os.path.join(folder, "gate.sock"), **tables) if gate else None
            path = os.path.join(folder, "gate.sock")
            Path(folder, "cases.json").write_text(json.dumps(cases))
            got = jailed(start, [str(PLAIN), str(TCP), str(DNS), path],
                         [PYTHON, "-I", probe(), os.path.join(folder, "cases.json"),
                          os.path.join(folder, "out.json")])
            assert got[0] == 0, got
            results = json.loads(Path(folder, "out.json").read_text())
            sent = sorted(g.got) if g else []
            if g:
                g.close()
            out[name] = (results, sent, exceptions(got[2]))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    return out["python"], out["native"]


# Asserts both forms' outcomes are the same, naming the first case that differs.
def same(py, native, cases):
    for i, (a, b) in enumerate(zip(py[0], native[0], strict=True)):
        assert a == b, f"case {i} {cases[i]!r}\npython: {a!r}\nnative: {b!r}"
    assert py[1] == native[1], f"the gate was sent\npython: {py[1]!r}\nnative: {native[1]!r}"
    assert py[2] == native[2], f"exceptions\npython: {py[2]!r}\nnative: {native[2]!r}"


# ------------------------------------------------------------------------- DNS

# Returns: A DNS query for ``labels`` (bytes each).
def query(qid, labels, qtype=1, qd=1, extra=b""):
    return (struct.pack("!HHHHHH", qid, 0x0100, qd, 0, 0, 0)
            + b"".join(bytes([len(lb)]) + lb for lb in labels) + b"\0"
            + struct.pack("!HH", qtype, 1) + extra)


def http(body: bytes, status=b"200 OK") -> bytes:
    return b"HTTP/1.1 " + status + b"\r\nContent-Length: %d\r\n\r\n" % len(body) + body


RESOLVE_BODIES = [
    b'["203.0.113.10"]', b'["203.0.113.10", "198.51.100.1"]', b"[]", b"", b'["1.2.3"]',
    b'["300.1.1.1"]', b'["1"]', b'["0x7f.1"]', b'["010.0.0.1"]', b'[" 1.2.3.4"]',
    b'["1.2.3.4 junk"]', b'["1.2.3.4\\u0000"]', b'["\\ud800"]', b'["\\ud800\\udc00x", "\\udcff"]',
    b'["\\uff11.2.3.4"]', b'[1, "203.0.113.10", null, 2.5, true, [], {}]',
    b'{"203.0.113.10": 1, "198.51.100.2": 2}', b'"12"', b'"1.2"', b'5', b"null", b"1.5", b"true",
    b"NaN", b"{", b"[1,", b"\xff", b'\xff\xfe[\x00]\x00', b"[" * 30 + b"]" * 30, b' ["8.8.8.8"] ',
    b'\xef\xbb\xbf["203.0.113.11"]', b'\x00\x00\x00[\x00\x00\x00]', b'["203.0.113.10"]x', b'["' + b"9" * 5000 + b'"]', b"[" + b"9" * 5000 + b"]",
    *(json.dumps([a]).encode() for a in (
        "0b1", "0x", "0x.1", "1.", ".1", "4294967295", "4294967296", "0xffffffff", "0x100000000",
        "1.16777215", "1.16777216", "1.2.65535", "1.2.65536", "1.2.3.256", "0" * 30 + "1",
        "1.2.3.4\n", "1.2.3.4\x0b", "1.2.3.4\x0c", "1 2", "+1", "-1", "1.2.3.4.5", "08", "010",
        "0X1A", "1..2", "0x1.0x2.0x3.0x4", "9" * 20, "1.2.3.4\x85", "0xg", "1.2.3.0x", "1.2.3.4\t!",
        "\u0661.2.3.4", "1.2.3.4\u00a0")),
]
RESOLVE_HEADS = [None, None, None, b"HTTP/1.1 403 Forbidden\r\n\r\n", b"HTTP/1.0 200 OK\r\n\r\n",
                 b"HTTP/1.1 200 OK", b"", b"HTTP/1.1 2000 Odd\r\n\r\n"]
MX_BODIES = [
    b'[[10, "mx1.example.com"], [20, "mx2.example.com"]]', b'[[true, "mx.example.com"]]',
    (b'[[false, "a.example"], [-1, "a.example"], [65536, "b.example"], [0, "c.example"], '
     b'[65535, "d.example"], [-0, "e.example"], [100000000000000000000, "f.example"]]'),
    b'[[1.0, "a.example"]]', b'[[10, "a..example"], [10, "a.example."], [10, ""], [10, "'
    + b"x" * 64 + b'.example"], [10, "' + b"y" * 63 + b'.example"]]',
    b'[[10, "\\u00e9.example"], [10, "ok.example"]]', b'["ab"]', b'["abc"]',
    b'[{"a": 1, "b": 2}]', b"[5]", b"[[1, 2, 3]]", b'{"ab": 1}', b'"ab"', b"7", b"", b"{",
    b"[[10, null]]", b'[[10, "a.example"], 5]', b"[]", b"null",
]
MX_HEADS = [None, None, None, b"HTTP/1.1 502 Bad Gateway\r\n\r\n", b"HTTP/1.1 403 Forbidden\r\n\r\n",
            b"HTTP/1.1 200 OK", b""]


# Returns: (cases, gate tables) of ``n`` generated DNS queries, each its own name.
def dns_cases(r: random.Random, n: int):
    cases, resolve, mx = [], {}, {}
    for i in range(n):
        name = f"n{i}.example"
        labels = [lb.encode() for lb in name.split(".")]
        kind = r.random()
        qtype = 1
        if kind < 0.35:
            head = r.choice(RESOLVE_HEADS)
            body = r.choice(RESOLVE_BODIES)
            resolve[name.encode()] = http(body) if head is None else head + body
        elif kind < 0.6:
            qtype = 15
            head = r.choice(MX_HEADS)
            body = r.choice(MX_BODIES)
            mx[name.encode()] = http(body) if head is None else head + body
        elif kind < 0.68:
            qtype = r.choice([28, 16, 255, 0, 65535])
        if r.random() < 0.15:
            labels = [lb.upper() for lb in labels]
        if r.random() < 0.08:
            labels = [b".".join(labels) + b"."]
        q = query(r.randrange(65536), labels, qtype)
        mangle = r.random()
        if mangle < 0.05:
            q = q[:12] + b"\x03n\xe9x" + q[12:]
        elif mangle < 0.1:
            q = q[:r.randrange(len(q))]
        elif mangle < 0.13:
            q = q[:4] + struct.pack("!H", r.choice([0, 2, 7])) + q[6:]
        elif mangle < 0.16:
            q = r.randbytes(r.randrange(40))
        elif mangle < 0.18:
            q = q[:12] + b"\x3f" + b"ab"
        elif mangle < 0.2:
            q += r.randbytes(5)
        if r.random() < 0.6:
            cases.append({"kind": "udp", "data": q.hex()})
        else:
            frame = struct.pack("!H", len(q)) + q
            odd = r.random()
            if odd < 0.08:
                frame = struct.pack("!H", len(q) + 9) + q
            elif odd < 0.12:
                frame = frame[:1]
            elif odd < 0.15:
                frame = b"\x00\x00"
            cases.append({"kind": "tcp", "host": "192.0.2.53", "port": 53, "data": frame.hex(),
                          "shut": True})
    return cases, {"resolve": resolve, "mx": mx}


def test_dns_answers_are_the_same_on_generated_queries_and_gate_answers():
    r = random.Random(SEED)
    cases, tables = dns_cases(r, 1500)
    py, native = both(cases, tables)
    same(py, native, cases)
    # (The generated set reaches answers, refusals, format errors and exceptions alike.)
    assert any(isinstance(x, str) and len(x) > 60 for x in py[0])
    assert any(x is None for x in py[0]) and py[2]


def test_dns_answers_the_same_at_the_limits_of_a_dns_message():
    many = b"[" + b", ".join(b'[%d, "m%d.example"]' % (i % 65536, i) for i in range(70000)) + b"]"
    fits_tcp = b"[" + b", ".join(b'[1, "mail%05d.example.org"]' % i for i in range(2400)) + b"]"
    long_host = b'[[1, "' + b".".join([b"a" * 63] * 1100) + b'"]]'
    tables = {"mx": {b"many.example": http(many), b"big.example": http(fits_tcp),
                     b"long.example": http(long_host)},
              "resolve": {b"lots.example": http(json.dumps(["203.0.113.9"] * 70000).encode())}}
    cases = []
    for name, qtype in (("many.example", 15), ("big.example", 15), ("long.example", 15),
                        ("lots.example", 1)):
        q = query(7, [lb.encode() for lb in name.split(".")], qtype)
        cases.append({"kind": "udp", "data": q.hex()})
        cases.append({"kind": "tcp", "host": "192.0.2.53", "port": 53,
                      "data": (struct.pack("!H", len(q)) + q).hex(), "shut": True})
    py, native = both(cases, tables)
    same(py, native, cases)


def test_dns_is_refused_the_same_without_a_gate():
    cases = [{"kind": "udp", "data": query(1, [b"a", b"example"], qt).hex()} for qt in (1, 15, 28)]
    py, native = both(cases, {}, gate=False)
    same(py, native, cases)


# ------------------------------------------------------------------------- connections

# Returns: A TLS ClientHello record naming ``sni`` (None: no server name extension).
def hello(r: random.Random, sni, before=b"", session=b""):
    ext = before
    if sni is not None:
        entry = b"\x00" + struct.pack("!H", len(sni)) + sni
        names = struct.pack("!H", len(entry)) + entry
        ext += struct.pack("!HH", 0, len(names)) + names
    body = (b"\x03\x03" + r.randbytes(32) + bytes([len(session)]) + session
            + b"\x00\x02\x13\x01\x01\x00" + struct.pack("!H", len(ext)) + ext)
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + struct.pack("!H", len(hs)) + hs


SNIS = [b"a.example.com", b"UPPER.Example", b"x_y.example", b"caf\xc3\xa9.example", b"",
        b"a" * 300, b"a b", b"-.-", b"1.2.3.4", b"\x00null.example", b"\xff"]
HOSTS = [b"Host: h.example", b" host :  h.example:8080 ", b"Host: [::1]:80", b"Host: caf\xe9.example",
         b"Host: \xe9\xe8x.example", b"Host: \xa0h.example\x85", b"X: y\r\nHOST: h.example\r\nHost: o",
         b"Host:", b"Host: \xb2\xb3.example", b"Host: a\xaab.example", b"Host: \xd7.example",
         b"Host: h.example:", b"Host: a:b:c", b"Host: \x1ch.example\x1f", b"Host: ab\xbdc"]
# The gate's answers to a connection. Each leaves the same ending whatever the timing: one the
# relay goes on with is read to the end of what the client sent before the reply; one it
# does not leaves what was sent unread, so the client's connection is reset.
GREETING = b"HTTP/1.1 200 OK\r\n\r\n220 early greeting\r\n"
ANSWERS = [b"HTTP/1.1 200 Connection established\r\n\r\n"] * 4 + [
    b"HTTP/1.1 403 Forbidden\r\n\r\n", b"HTTP/1.1 2000 Odd\r\n\r\n", b"HTTP/1.0 200 OK\r\n\r\n",
    b"", GREETING]
# To a server that speaks first (the client waits for its greeting), and on the plain port
# (where the relay reads what the client sends at once): the answers whose ending is the same
# there too.
SPEAKS_FIRST = [GREETING, GREETING, b"HTTP/1.1 403 Forbidden\r\n\r\n", b"", b"HTTP/1.1 200 OK",
                b"HTTP/1.0 200 OK\r\n\r\n"]
ON_PLAIN = [b"HTTP/1.1 200 Connection established\r\n\r\n", GREETING, b"HTTP/1.1 2000 Odd\r\n\r\n"]


# Returns: (cases, gate tables) of ``n`` generated connections to ports 80, 443 and 25 and the
#   plain port, each to an address of its own.
def connection_cases(r: random.Random, n: int):
    cases, tunnels = [], {}
    for i in range(n):
        ip = f"203.0.{113 + i // 250}.{1 + i % 250}"
        kind = r.random()
        if kind < 0.4:
            port = r.choice([443, 443, 80])
            first = hello(r, r.choice([*SNIS, None]),
                          before=r.choice([b"", b"\x00\x0a\x00\x02\x00\x17"]),
                          session=r.choice([b"", r.randbytes(32)]))
            if r.random() < 0.25:
                first = first[:r.randrange(len(first))]
        elif kind < 0.75:
            port = r.choice([80, 80, 443])
            first = b"GET / HTTP/1.1\r\n" + r.choice(HOSTS) + b"\r\n" + r.choice(
                [b"\r\n", b"Accept: */*\r\n\r\n", b"", b"\r\nHost: after.example\r\n"])
        elif kind < 0.85:
            port, first = 25, b"EHLO probe.example\r\n"
        elif kind < 0.93:
            port = None
            first = b"PLAIN " + ip.encode() + b" HTTP/1.1\r\n\r\n" + r.randbytes(r.randrange(2000))
        else:
            port, first = r.choice([80, 443]), r.randbytes(r.randrange(1, 300))
        answer = r.choice(SPEAKS_FIRST if port == 25 else ON_PLAIN if port is None else ANSWERS)
        reply = r.choice([b"reply " + ip.encode(), b"", r.randbytes(5000)])
        want = len(first) - (len(first.partition(b"\r\n\r\n")[0]) + 4 if port is None else 0)
        tunnels[ip.encode()] = (answer, want, reply)
        if port is None:
            cases.append({"kind": "tcp", "host": "127.0.0.1", "port": PLAIN, "data": first.hex()})
        else:
            cases.append({"kind": "tcp", "host": ip, "port": port, "data": first.hex(),
                          "greet": port == 25})
    return cases, {"tunnels": tunnels}


def test_connections_are_carried_the_same_on_generated_first_bytes_and_gate_answers():
    r = random.Random(SEED + 1)
    cases, tables = connection_cases(r, 800)
    # One that sends nothing first: its first bytes are waited for, 5 seconds.
    tables["tunnels"][b"198.51.100.200"] = (ANSWERS[0], 0, b"after the wait")
    cases.append({"kind": "tcp", "host": "198.51.100.200", "port": 443, "data": ""})
    py, native = both(cases, tables)
    same(py, native, cases)
    names = [d for d, _t in py[1] if b"X-Haskap-Name" in d]
    assert names and any(b"UnicodeEncodeError" in e for e in py[2])


# ------------------------------------------------------------------------- the command's start

START = r"""#!/bin/sh
echo "argv:"; /usr/bin/od -An -tx1 -v /proc/$$/cmdline | /usr/bin/tr -d ' \n'; echo
echo "env:"; /usr/bin/od -An -tx1 -v /proc/$$/environ | /usr/bin/tr -d ' \n'; echo
echo "cwd: $(pwd -P)"
while IFS= read -r line; do case $line in SigIgn:*|SigBlk:*|NoNewPrivs:*) echo "$line" ;; esac; done < /proc/$$/status
echo "fds: $(/usr/bin/ls /proc/$$/fd | /usr/bin/sort -n | /usr/bin/tr '\n' ' ')"
echo "core: $(ulimit -c) $(ulimit -H -c)"
echo "relay: $(/usr/bin/readlink /proc/2/exe | /usr/bin/sed 's,.*/,,')"
"""


# Returns: Each form's (exit status, the command's report, stderr as compared) for ``relay``
#   arguments around the gate (``env_bytes``: given through --env-fd, from a file), started
#   with environment ``env``; the relay's own program name left out of the report.
def started(relay_args, env_bytes=None, env=None, command=None, forms=FORMS, low=False):
    out = {}
    folder = tempfile.mkdtemp(prefix="njs")
    try:
        start = os.path.join(folder, "start.sh")
        Path(start).write_text(START)
        os.chmod(start, 0o755)
        for name, form in forms.items():
            fds, extra = (), []
            if env_bytes is not None and low:
                # (At descriptor 3, opened just before: the lowest the relay can free.)
                Path(folder, "env.json").write_bytes(env_bytes)
                form = ["/bin/sh", "-c", 'exec 3<"$0" && exec "$@"',
                        os.path.join(folder, "env.json"), *form]
                extra = ["--env-fd", "3"]
            elif env_bytes is not None:
                Path(folder, "env.json").write_bytes(env_bytes)
                fd = os.open(os.path.join(folder, "env.json"), os.O_RDONLY)
                fds, extra = (fd,), ["--env-fd", str(fd)]
            try:
                code, stdout, stderr = jailed(form, [*extra, *relay_args(folder)],
                                              command or [start], pass_fds=fds, env=env)
            finally:
                for fd in fds:
                    os.close(fd)
            lines = [ln for ln in stdout.splitlines() if not ln.startswith(b"relay:")]
            relay = [ln for ln in stdout.splitlines() if ln.startswith(b"relay:")]
            out[name] = ((code, lines, comparable(stderr)), relay)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out


# Returns: ``stderr`` as compared: each Python traceback reduced to its last line (a
#   RecursionError to its name: Python's names the stack it used).
def comparable(stderr: bytes) -> list:
    return [b"RecursionError" if ln.startswith(b"RecursionError") else ln
            for ln in exceptions(stderr)]


def _gate_args(folder):
    return [str(PLAIN), str(TCP), str(DNS), os.path.join(folder, "gate.sock")]


ENVS = [
    None, b'{"PATH": "/usr/bin:/bin", "A": "1", "B": "\\u00e9", "C": ""}', b"[]", b"{",
    b"\xff", b'{"A": 1}', b'{"A=B": "x"}', b'{"A": "\\ud800"}', b'{"A": "1", "A": "2", "Z": "z"}',
    b"", b'{"A": "a\\u0000b"}', b'{"": "x"}', b'{"A": ' + b"[" * 1600 + b"]" * 1600 + b"}",
    b'{"A": ' + b"[" * 100000 + b"]" * 100000 + b"}", b'{"A": "\\udcff"}', b"  {}  ", b"{} x",
]


# An environment the binary hands to the Python to read (one its parser refuses, or nests too
# deep for it), given at descriptor 3, which the relay's own closed descriptors leave free.
@pytest.mark.parametrize("env_bytes", [b"{", b"\xff", ENVS[12], ENVS[1]], ids=range(4))
def test_an_environment_at_a_low_descriptor_is_read_the_same(env_bytes):
    got = started(_gate_args, env_bytes, low=True)
    assert got["python"][0] == got["native"][0]


@pytest.mark.parametrize("env_bytes", ENVS, ids=range(len(ENVS)))
def test_the_command_starts_the_same_with_each_environment(env_bytes):
    got = started(_gate_args, env_bytes)
    assert got["python"][0] == got["native"][0]
    if env_bytes is None or env_bytes.startswith(b'{"PATH"'):
        # It relays natively: the relay that stays is the binary.
        assert got["native"][1] == [b"relay: haskap-helper"], got["native"]


# (Started through netjail, a Python itself, as a jail's relay always is.)
@pytest.mark.parametrize("env", [{"PATH": "/usr/bin:/bin"}, {"PATH": "/usr/bin:/bin", "LANG": "C"},
                                 {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "X": "\udcff"}],
                         ids=["no-locale", "c-locale", "all"])
def test_the_command_is_given_the_environment_python_leaves(env):
    got = started(_gate_args, env={k: v for k, v in env.items()})
    assert got["python"][0] == got["native"][0]


def test_a_command_that_cannot_start_fails_the_same():
    for env_bytes in (None, b"{}"):
        got = started(_gate_args, env_bytes, command=["/nonexistent/program", "x"])
        assert got["python"][0] == got["native"][0]
        assert got["python"][0][0] != 0


def test_a_port_it_cannot_listen_on_ends_the_relay_and_the_command_still_runs():
    got = started(lambda f: [str(PLAIN), str(PLAIN), str(DNS), os.path.join(f, "gate.sock")])
    assert got["python"][0] == got["native"][0]
    assert b"OSError: [Errno 98] Address already in use" in got["native"][0][2]


# ------------------------------------------------------------------------- choosing the binary

def test_the_binary_relays_natively_only_for_an_unchanged_script_without_intercept(tmp_path):
    edited = tmp_path / "netjail_forward.py"
    edited.write_bytes(SCRIPT.read_bytes() + b"\n# edited\n")
    (tmp_path / "intercept").mkdir()
    (tmp_path / "intercept" / "routes.json").write_text("{}")
    native = {"native": FORMS["native"]}
    got = started(_gate_args, forms=native)
    assert got["native"][1] == [b"relay: haskap-helper"]
    got = started(_gate_args, forms={"native": [str(BINARY), str(edited)]})
    assert got["native"][1][0].startswith(b"relay: python3"), got
    got = started(lambda f: [*_gate_args(f), "--intercept", str(tmp_path / "intercept")],
                  forms=native)
    assert got["native"][1][0].startswith(b"relay: python3"), got
    # A port not written in plain digits: the Python takes it, as it takes it.
    got = started(lambda f: ["+18080", str(TCP), str(DNS), os.path.join(f, "gate.sock")],
                  forms=native)
    assert got["native"][1][0].startswith(b"relay: python3"), got


def test_the_lookup_chooses_the_binary_for_the_relay_on_linux_alone(tmp_path, monkeypatch):
    assert helper_bin.binary(SCRIPT) == BINARY
    copy = tmp_path / "netjail_forward.py"
    shutil.copy(SCRIPT, copy)
    assert helper_bin.binary(copy) is None
    monkeypatch.setenv(helper_bin.ENV, "python")
    assert helper_bin.binary(SCRIPT) is None
    monkeypatch.delenv(helper_bin.ENV)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert helper_bin.binary(SCRIPT) is None


def test_the_jail_starts_and_binds_the_native_relay():
    fwd = jail.Forward(socket=Path("/tmp/x.sock"), forwarder=SCRIPT, port=PLAIN, python=PYTHON,
                       transparent=True, helper=str(BINARY))
    assert fwd.wrap(["prog"]) == [str(BINARY), f"{jail.RELAY_DIR}/netjail_forward.py", str(PLAIN), str(jail.WEB_TCP_PORT),
                                  str(jail.WEB_DNS_PORT), fwd.inside, "--", "prog"]
    mounts = fwd.mounts()
    assert ("--ro-bind", str(SCRIPT), f"{jail.RELAY_DIR}/netjail_forward.py") in zip(mounts, mounts[1:], mounts[2:])
    assert ("--ro-bind", str(BINARY), str(BINARY)) in zip(mounts, mounts[1:], mounts[2:])
    python = jail.Forward(socket=Path("/tmp/x.sock"), forwarder=SCRIPT, port=PLAIN, python=PYTHON,
                          transparent=True)
    assert python.wrap(["prog"])[:3] == [PYTHON, "-I", python.script_inside]


# ------------------------------------------------------------------------- the network launcher

# What the launcher made, as the command it becomes sees it: its addresses, routes and
# redirections, its user's maps, and its own start.
NETWORK = r"""#!/bin/sh
echo "addr: $(/usr/sbin/ip -o addr | /usr/bin/sed 's/  */ /g')"
echo "route: $(/usr/sbin/ip route)"
echo "rules:"; /usr/sbin/nft list ruleset
echo "maps: $(cat /proc/self/uid_map /proc/self/gid_map /proc/self/setgroups | /usr/bin/tr -s ' ')"
echo "argv:"; /usr/bin/od -An -tx1 -v /proc/$$/cmdline | /usr/bin/tr -d ' \n'; echo
echo "env:"; /usr/bin/od -An -tx1 -v /proc/$$/environ | /usr/bin/tr -d ' \n'; echo
while IFS= read -r line; do case $line in SigIgn:*|SigBlk:*) echo "$line" ;; esac; done < /proc/$$/status
echo "fds: $(/usr/bin/ls /proc/$$/fd | /usr/bin/sort -n | /usr/bin/tr '\n' ' ')"
"""


# Returns: Each form of the launcher's (exit status, the command's report, stderr) for
#   ``args`` (its own: the ports and options) before ``command`` (a function of a folder).
def launched(args, command, env=None):
    out = {}
    folder = tempfile.mkdtemp(prefix="njl")
    try:
        probe_path = os.path.join(folder, "network.sh")
        Path(probe_path).write_text(NETWORK)
        os.chmod(probe_path, 0o755)
        for name, start in (("python", [PYTHON, "-I", netjail.__file__]),
                            ("native", [str(BINARY), netjail.__file__])):
            p = subprocess.run([*start, *args, "--", *command(probe_path)], capture_output=True,
                               timeout=60, check=False, env=env or {"PATH": "/usr/bin:/bin",
                                                                     "LANG": "C.UTF-8"})
            out[name] = (p.returncode, p.stdout, comparable(p.stderr))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out["python"], out["native"]


@pytest.mark.parametrize("args", [["18443", "18053"], ["18443", "18053", "--whois"],
                                  ["18443", "18053", "--ports", "25,587,25"],
                                  ["18443", "18053", "--whois", "--ports", "6667", "--ports", "25"],
                                  ["018443", "18053", "--ports", ",25,"],
                                  ["99999", "18053"], ["18443", "18053", "--ports", "53"],
                                  ["+18443", "18053"]],
                         ids=lambda a: " ".join(a))
def test_the_network_launcher_makes_the_same_network(args):
    py, native = launched(args, lambda probe: [probe, "x"])
    assert py == native
    assert py[0] == 0 or b"haskap netjail" in b"".join(py[2])


@pytest.mark.parametrize("env", [None, {"PATH": "/usr/bin:/bin"}, {"LANG": "C"}],
                         ids=["plain", "no-locale", "c-locale"])
def test_the_network_launcher_starts_the_command_the_same(env):
    py, native = launched(["18443", "18053"], lambda probe: [probe], env)
    assert py == native
    for command in (["/nonexistent/program"], ["relative-program"]):
        py, native = launched(["18443", "18053"], lambda probe, c=command: c, env)
        assert py == native and py[0] == 1


def test_the_jail_starts_the_native_launcher_and_the_checker_takes_it():
    from harness.runtime import confine_check

    fwd = jail.Forward(socket=Path("/tmp/x.sock"), forwarder=SCRIPT, port=PLAIN, python=PYTHON,
                       transparent=True, helper=str(BINARY), whois=True, extra_ports=(25,))
    bwrap = ["bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--tmpfs",
             str(Path(os.path.expanduser("~"))), "--", "prog"]
    argv = fwd.launcher(bwrap)
    assert argv[:2] == [str(BINARY), netjail.__file__]
    assert argv[2:7] == [str(jail.WEB_TCP_PORT), str(jail.WEB_DNS_PORT), "--whois", "--ports", "25"]
    assert confine_check.jailed(argv) == argv
    # (Anything else in its place is not taken for the launcher.)
    with pytest.raises(confine_check.ConfinementRefused):
        confine_check.jailed(["/usr/bin/env", netjail.__file__, "1", "2", "--", "sh"])
