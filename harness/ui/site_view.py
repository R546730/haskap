# harness/ui/site_view.py
# Purpose: Serves the page a run's step built (harness.host.sites) so the person's own browser shows it, live, in the
#   run's Deliverables or a tab of its own. Each page has an address of its own, http://<token>.localhost:<port>/ (every
#   *.localhost name is this computer), so it works as it will once published: its own root, its own addresses for
#   each view, its own storage. It is another origin than Haskap's, so it can read nothing of Haskap's page, session or
#   storage. The token is random, made for one kept page by a signed-in request, and ends after TTL unused.
# Used by: harness.ui.server (do_GET, before its own routes: token_of, answer), harness.ui.host_runs (POST
#   /api/entry-runs/<id>/site: open_site, seen), page/deliverables_panel.js, desktop/electron/policy.cjs (the same
#   address shape), tests/ui/test_site_view.py.
#
# The page was written by an agent, so it is served sealed: the policy (policy) lets it load and ask for its own files
# alone, never another address, no camera, microphone or place, no pop-ups; only Haskap's own page may embed it. Only the
# kept copy's files are read, by a known type, never through a link. On this computer alone: another device of the
# person's cannot open a .localhost name, so through the remote gateway there is none.

from __future__ import annotations

import re
import secrets
import threading
import time
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from harness.host import sites

# How long an address lasts after it was last used, in seconds, and how many are kept.
TTL, MOST = 12 * 3600, 200
_HOST = re.compile(r"([0-9a-f]{32})\.localhost:([0-9]{1,5})")
_LOOPBACK = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})")
# token -> [its folder, its digest, when it was last used, whether a browser asked for it].
_OPEN: dict[str, list] = {}
_LOCK = threading.Lock()


# Returns: The token a Host header names a page by, or "" for any other host.
def token_of(host: str) -> str:
    m = _HOST.fullmatch((host or "").lower())
    return m.group(1) if m else ""


# Makes the address of the page step ``node`` of the run in ``run_dir`` left, for the browser that asked on ``host``
#   (the request's Host); the one it has while the page is the same.
# Returns: (status, {"url", "token"}) or (404 | 409, {"error"}).
def open_site(run_dir: Path, node: str, host: str) -> tuple[int, dict]:
    from harness.ui.words import tr

    port = _LOOPBACK.fullmatch((host or "").lower())
    if port is None:
        return 409, {"error": tr("It can be shown only on the computer Haskap runs on.")}
    at, doc = sites.folder(run_dir, node), sites.of(run_dir, node)
    if at is None or doc is None:
        return 404, {"error": tr("This step left no page to show.")}
    now = time.time()
    with _LOCK:
        for k in [k for k, v in _OPEN.items() if v[2] < now - TTL]:
            _OPEN.pop(k)
        token = next((k for k, v in _OPEN.items() if v[0] == at and v[1] == doc["digest"]), "")
        if not token:
            for k in sorted(_OPEN, key=lambda k: _OPEN[k][2])[:max(0, len(_OPEN) - MOST + 1)]:
                _OPEN.pop(k)
            token = secrets.token_hex(16)
            _OPEN[token] = [at, doc["digest"], now, False]
        _OPEN[token][2] = now
    return 200, {"url": f"http://{token}.localhost:{port.group(1)}/", "token": token}


# Returns: Whether a browser has asked for the page of ``token`` (one that cannot open a .localhost name has not).
def seen(token: str) -> bool:
    with _LOCK:
        got = _OPEN.get(str(token or ""))
    return bool(got and got[3])


# Returns: The file of the page in folder ``at`` that ``path`` (a request's, its query taken off) asks for, or None: the
#   file itself; an address of one of its views (/story) as its own page (story.html, story/index.html) where it has
#   one, else as its index, which draws it; and one under the folder the site is published in (/shop/app.js for /app.js).
def _file(at: Path, path: str) -> Path | None:
    p = PurePosixPath(unquote(path))
    parts = [x for x in p.parts if x != "/"]
    if ".." in parts or "\0" in path or "\\" in path:
        return None

    def real(*names: str) -> Path | None:
        f = at.joinpath(*names)
        ok = f.suffix.lower() in sites.TYPES and f.is_file() and not f.is_symlink() and at in f.resolve().parents
        return f if ok else None

    for tail in (parts, parts[1:]) if parts else ([],):
        if tail and (f := real(*tail)):
            return f
        if tail and PurePosixPath(tail[-1]).suffix == "" and (f := real(*tail[:-1], tail[-1] + ".html") or real(*tail, "index.html")):
            return f
    return real("index.html") if not parts or PurePosixPath(parts[-1]).suffix == "" else None


# Returns: The policy of a page served on ``port``: its own files alone, whatever its scripts do with them, embedded by
#   Haskap's page only.
def policy(port: str) -> str:
    ours = " ".join(f"http://{h}:{port}" for h in ("127.0.0.1", "localhost", "[::1]"))
    return ("sandbox allow-scripts allow-same-origin allow-forms allow-modals allow-pointer-lock; "
            "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' blob:; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self' data: blob:; worker-src 'self' blob:; "
            "frame-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
            f"frame-ancestors {ours}")


# Answers a GET on a page's own address with ``handler`` (a BaseHTTPRequestHandler): a file of that page and nothing
#   else of this server. Never to a sandboxed process, or through the gateway.
def answer(handler) -> None:
    host = handler.headers.get("Host") or ""
    token, port = token_of(host), host.rsplit(":", 1)[-1]
    with _LOCK:
        got = _OPEN.get(token)
        if got is not None and got[2] < time.time() - TTL:
            _OPEN.pop(token)
            got = None
    body, ctype, status = b"There is no page here.", "text/plain; charset=utf-8", 404
    if got is not None and not handler.headers.get("X-Forwarded-For") and not handler._caller().sandboxed:
        got[2], got[3] = time.time(), True
        f = _file(got[0], handler.path.partition("?")[0].partition("#")[0])
        if f is not None:
            body, ctype, status = f.read_bytes(), sites.TYPES[f.suffix.lower()], 200
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-DNS-Prefetch-Control", "off")
    handler.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), display-capture=(), usb=(), serial=(), bluetooth=(), payment=()")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Security-Policy", policy(port))
    handler.end_headers()
    handler.wfile.write(body)
