# tests/ui/test_frame_assets_compressed.py
# Purpose: Checks that the frames' fixed files (the PDF viewer's pdf.js, the 3D viewer's
#   three.js, the background's and the stage's files, served by Handler._send_frame) are
#   gzip-compressed for a browser that accepts it and revalidated by ETag, so reopening a
#   viewer over a slow or remote link is a bodyless 304 or a compressed download, not
#   another raw one (pdf.js alone is about 1.7 MB raw, 0.5 MB compressed); and that the
#   compression changes nothing else: the same bytes once decompressed, the same policy,
#   framing and cross-origin headers each frame had, and a name not served still 404.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.ui import background_frame, model_frame, pdf_view, server, stage_view

ROOT = Path(__file__).resolve().parents[2]
PDF_WORKER = "/pdf-frame/pdfjs-6.4.299/pdf.worker.min.mjs"
THREE = "/model3d-frame/three-0.184.0/three.module.min.js"


# A UI server on a free port over a scratch runs folder.
# Returns: yields its base URL; shuts it down afterwards.
@pytest.fixture
def live(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


# GETs path with the given headers (a 304 or 404 is an answer here, not an error).
# Returns: (the status, the response headers, the body as sent).
def _get(live, path, headers=None):
    req = urllib.request.Request(live + path, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers, err.read()


# A frame file asked for plainly is the file itself, with an ETag and no-cache (its URL
# names no version, so it is asked again every open); asked for with gzip it is the same
# file compressed, smaller, with its own ETag; and either ETag revalidates to a 304.
def test_a_frame_file_is_compressed_and_revalidated_by_etag(live):
    status, plain_headers, plain = _get(live, PDF_WORKER)
    assert status == 200
    assert plain_headers.get("Content-Encoding") is None
    assert plain_headers["Content-Type"] == "text/javascript"
    assert plain_headers["Cache-Control"] == "no-cache"
    assert plain_headers["Vary"] == "Accept-Encoding"
    assert plain_headers["ETag"].startswith('"') and plain_headers["ETag"].endswith('"')

    for _ in range(2):                       # the second answer comes from the cache
        status, headers, body = _get(live, PDF_WORKER,
                                     {"Accept-Encoding": "gzip, deflate, br"})
        assert status == 200
        assert headers["Content-Encoding"] == "gzip"
        assert headers["Vary"] == "Accept-Encoding"
        assert int(headers["Content-Length"]) == len(body)
        assert gzip.decompress(body) == plain
        assert len(body) < len(plain) // 2
        # The compressed bytes are another representation, with another ETag; the
        # frame's own headers are the ones it always had.
        assert headers["ETag"] != plain_headers["ETag"]
        assert headers["Content-Security-Policy"] == pdf_view.POLICY
        assert headers["Access-Control-Allow-Origin"] == "*"
        assert headers["X-Frame-Options"] == "SAMEORIGIN"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Cache-Control"] == "no-cache"

    # Revalidating the representation the browser holds: a bodyless 304 that still
    # names the ETag, the cache policy and the policy, for either representation.
    for asked, etag in (({"Accept-Encoding": "gzip"}, headers["ETag"]),
                        ({}, plain_headers["ETag"])):
        status, h, body = _get(live, PDF_WORKER, {**asked, "If-None-Match": etag})
        assert status == 304 and body == b""
        assert h["ETag"] == etag and h["Cache-Control"] == "no-cache"
        assert h["Vary"] == "Accept-Encoding"
        assert h["Content-Security-Policy"] == pdf_view.POLICY
        assert h["Access-Control-Allow-Origin"] == "*"

    # A stale ETag, and the other representation's ETag, are not a match: the file
    # (compressed, as asked) is sent again.
    for etag in ('"00000000000000000000000000000000"', plain_headers["ETag"]):
        status, h, body = _get(live, PDF_WORKER,
                               {"Accept-Encoding": "gzip", "If-None-Match": etag})
        assert status == 200 and h["Content-Encoding"] == "gzip"
        assert gzip.decompress(body) == plain


# The other frames go through the same answer: three.js compresses, and the background
# frame keeps having no cross-origin header (its page is not loaded as a module) while
# the stage frame keeps its own, each under its own policy.
def test_every_frame_keeps_its_own_headers(live):
    status, plain_headers, plain = _get(live, THREE)
    assert status == 200 and plain_headers.get("Content-Encoding") is None
    status, headers, body = _get(live, THREE, {"Accept-Encoding": "gzip"})
    assert status == 200 and headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(body) == plain and len(body) < len(plain) // 2
    assert headers["Content-Security-Policy"] == model_frame.policy()
    assert headers["Access-Control-Allow-Origin"] == "*"

    status, headers, body = _get(live, "/background-frame/index.html",
                                 {"Accept-Encoding": "gzip"})
    assert status == 200 and headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(body) == background_frame.frame_file("index.html")[0]
    assert headers["Content-Security-Policy"] == background_frame.POLICY
    assert headers.get("Access-Control-Allow-Origin") is None
    assert headers["X-Frame-Options"] == "SAMEORIGIN"

    status, headers, body = _get(live, "/stage-frame/ink.js",
                                 {"Accept-Encoding": "gzip"})
    assert status == 200 and headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(body) == stage_view.frame_file("ink.js")[0]
    assert headers["Content-Security-Policy"] == stage_view.POLICY
    assert headers["Access-Control-Allow-Origin"] == "*"

    # A name a frame does not serve is still a plain 404, compressed or not.
    status, headers, _body = _get(live, "/pdf-frame/nope.js",
                                  {"Accept-Encoding": "gzip"})
    assert status == 404 and headers.get("Content-Encoding") is None


# Only text-like files are compressed, and only for a browser that really accepts gzip:
# a font or picture is already compressed, and "gzip;q=0" is a refusal.
def test_only_text_is_compressed_and_only_when_accepted():
    for ctype in ("text/html; charset=utf-8", "text/javascript", "text/css",
                  "text/plain; charset=utf-8", "application/json", "image/svg+xml"):
        assert server._compressible(ctype), ctype
    for ctype in ("font/woff2", "font/ttf", "image/png", "audio/mpeg",
                  "application/octet-stream"):
        assert not server._compressible(ctype), ctype
    assert server._accepts_gzip("gzip, deflate, br")
    assert server._accepts_gzip("br, *;q=0.5")
    assert not server._accepts_gzip("")
    assert not server._accepts_gzip("deflate, br")
    assert not server._accepts_gzip("gzip;q=0")
    assert not server._accepts_gzip("gzip;q=0, *;q=1")
