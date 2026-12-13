# harness/runtime/windows_forward.py
# Purpose: The way out of a catalog entry's jail on Windows: run inside the entry's own
#   AppContainer, it listens on 127.0.0.1:PORT for the container's programs (Windows lets
#   processes of one container reach each other on loopback, and refuses every other program)
#   and relays each connection to the Unix socket the container was granted (the proxy relay's,
#   as Linux's forwarder, harness.subscription.claude_forward, does in a network namespace).
#   It prints "ready" once it listens; the launcher starts the entry's program only then.
#   With ``--intercept DIR`` (manifest ``intercept``: a tool that hard-codes a model provider's
#   address), a CONNECT to port 443 of a host DIR's routes.json names is answered here instead:
#   its TLS is ended with that host's certificate and its request sent to Haskap's proxy on the
#   run's grant, as Linux's in-jail relay does (harness.runtime.netjail_forward, loaded beside
#   this file). The container has no network of its own, so a tool that ignores its proxy
#   variables reaches nothing, and one that honours them reaches only the gate or this.
# Used by: harness.runtime.windows_launch (started inside the container, before the program);
#   harness.runtime.windows_jail grants its folder read to the container.
# Standard library only, plus winsock_unix.py beside it, loaded by path (it is run with -I).
#
#   python -I windows_forward.py PORT SOCKET [--intercept DIR]

import importlib.util
import os
import socket
import sys
import threading


# Returns: The winsock_unix module beside this file (Unix sockets on Windows Python).
def _unix():
    return _beside("winsock_unix.py", "haskap_winsock_unix")


# Returns: The module of the file ``name`` beside this one, loaded by path as ``as_name``.
def _beside(name: str, as_name: str):
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    spec = importlib.util.spec_from_file_location(as_name, here)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: Linux's in-jail relay (netjail_forward.py beside this file), its routes read from
# folder ``where`` and its connections to the gate made to Unix socket paths through ``unix``.
def _relay(where: str, unix):
    mod = _beside("netjail_forward.py", "haskap_netjail_forward")
    mod.load_intercept(where)

    def gate(path):
        up = unix.unix_connect(path, timeout=10)
        up.settimeout(None)
        return up

    mod._gate = gate
    return mod


# Returns: The start of what ``conn`` sends, up to and with its first blank line (a proxy
# request's head), and what came after it in the same reads; None when it closes first or the
# head is longer than relay.MAX_HEAD.
def _head(conn: socket.socket, limit: int):
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > limit:
            return None
        more = conn.recv(65536)
        if not more:
            return None
        data += more
    head, _, rest = data.partition(b"\r\n\r\n")
    return head + b"\r\n\r\n", rest


# Returns: The host a CONNECT head asks for on port 443, lower-case, else "".
def _connect_host(head: bytes) -> str:
    first = head.split(b"\r\n", 1)[0].decode("latin-1", "replace").split()
    if len(first) != 3 or first[0] != "CONNECT":
        return ""
    host, _, port = first[1].rpartition(":")
    return host.lower() if port == "443" else ""


# Stands in for an intercepted host when ``conn``'s CONNECT names one (``relay``'s routes),
# else joins ``conn`` (with what it already sent) to a new connection to the Unix socket
# ``path``.
def _one(conn: socket.socket, path: str, unix, relay) -> None:
    try:
        conn.settimeout(30)
        got = _head(conn, relay.MAX_HEAD)
        conn.settimeout(None)
    except OSError:
        conn.close()
        return
    if got is None:
        conn.close()
        return
    head, rest = got
    host = _connect_host(head)
    if host and host in relay.INTERCEPT["routes"]:
        if rest:
            # (A client sends its TLS hello only once told the tunnel is made.)
            conn.close()
            return
        try:
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        except OSError:
            conn.close()
            return
        relay._intercept(conn, host, path)
        return
    try:
        up = unix.unix_connect(path, timeout=10)
        up.settimeout(None)
        up.sendall(head + rest)
    except OSError:
        conn.close()
        return
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)


# Copies ``a`` to ``b`` until ``a`` closes or errors, then shuts both down.
def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# Listens on 127.0.0.1:``port``, says "ready", then joins each accepted connection to a new
# connection to the Unix socket ``path``, standing in for the hosts the routes in folder
# ``intercept`` name (when given). Never returns; ends with its job.
def serve(port: int, path: str, unix=None, intercept: str | None = None) -> None:
    unix = unix or _unix()
    relay = _relay(intercept, unix) if intercept else None
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Exclusive: no other program of this PC may take the same port over it.
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(64)
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    while True:
        conn, _ = srv.accept()
        if relay is not None:
            threading.Thread(target=_one, args=(conn, path, unix, relay), daemon=True).start()
            continue
        try:
            up = unix.unix_connect(path, timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()


def main(argv: list[str]) -> None:
    intercept = None
    if len(argv) == 4 and argv[2] == "--intercept":
        intercept = argv[3]
        argv = argv[:2]
    if len(argv) != 2:
        raise SystemExit("usage: windows_forward.py PORT SOCKET [--intercept DIR]")
    serve(int(argv[0]), argv[1], intercept=intercept)


if __name__ == "__main__":
    main(sys.argv[1:])
