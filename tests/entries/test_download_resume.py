# tests/entries/test_download_resume.py
# Purpose: A catalog download that stops early is kept and continued, including on a later
#   try whose file is somewhere else, and the finished file is still accepted only when its
#   sha256 matches the pin.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.entries import install

BODY = b"abcdefghij" * 500
SHA = hashlib.sha256(BODY).hexdigest()


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/pkg.tgz"
    return server, thread, url


def _stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_a_stopped_download_continues_from_the_bytes_already_kept(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers.get("Range") == "bytes=4000-"
            rest = BODY[4000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 4000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:4000])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY
    assert not (tmp_path / "pkg.tgz.part").exists()


def test_a_server_that_ignores_range_is_read_from_the_start(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:10])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY


def test_a_file_that_does_not_match_is_not_kept(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"nope")

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        with pytest.raises(install.InstallError, match="sha256"):
            install._fetch_one(url, SHA, dest, 0)
    finally:
        _stop(server, thread)
    assert not dest.exists() and not (tmp_path / "pkg.tgz.part").exists()


def test_a_body_that_closes_early_is_continued_before_it_is_given_up(tmp_path):
    sent = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            sent["n"] += 1
            if sent["n"] == 1:
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                self.wfile.write(BODY[:1000])
                return
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and sent["n"] == 2


def test_a_download_that_keeps_closing_early_is_kept_for_the_next_try(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")

    class Short(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY[:1000])

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Short)
    first = tmp_path / "first.tgz"
    try:
        with pytest.raises(install.InstallError, match="kept"):
            install._fetch(url, SHA, first, "", len(BODY))
    finally:
        _stop(server, thread)
    part = tmp_path / "store" / "incoming" / f"{SHA}.part"
    assert part.read_bytes() == BODY[:1000] and not first.exists()

    class Rest(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Rest)
    second = tmp_path / "second.tgz"
    try:
        # A different path: the kept bytes are found by the pin, which outlives the first file.
        install._fetch(url, SHA, second, "", len(BODY))
    finally:
        _stop(server, thread)
    assert second.read_bytes() == BODY
    assert not (tmp_path / "store" / "incoming" / SHA).exists()
    assert not part.exists()


def test_a_finished_part_the_server_will_not_pass_is_accepted(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(BODY)}")
            self.end_headers()

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY)
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY


def test_a_short_whole_file_answer_after_a_range_does_not_drop_what_was_kept(tmp_path):
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if calls["n"] == 1:
                assert self.headers.get("Range") == "bytes=1000-"
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                self.wfile.write(BODY[:500])
                return
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:1000])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and calls["n"] == 2


def test_a_range_the_server_rejects_is_read_from_the_start(tmp_path):
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if self.headers.get("Range"):
                self.send_response(416)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:10])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and calls["n"] == 2


def test_a_finished_file_of_the_wrong_size_is_not_kept(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"nope")

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        with pytest.raises(install.InstallError, match="not the pinned"):
            install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert not dest.exists() and not (tmp_path / "pkg.tgz.part").exists()


# The waits between a download's retries, recorded instead of taken.
def _waits(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(install, "_wait", waits.append)
    monkeypatch.setattr(install, "_RETRY_BASE_DELAY", 0.0)
    return waits


def test_a_503_is_tried_again_and_the_file_still_checked(tmp_path, monkeypatch):
    waits = _waits(monkeypatch)
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if calls["n"] == 1:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and calls["n"] == 2 and waits == [0.0]


def test_a_429_waits_as_long_as_retry_after_asks(tmp_path, monkeypatch):
    waits = _waits(monkeypatch)
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if calls["n"] == 1:
                self.send_response(429)
                self.send_header("Retry-After", "2")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and calls["n"] == 2 and waits == [2.0]


def test_a_404_is_refused_at_once_without_a_retry(tmp_path, monkeypatch):
    waits = _waits(monkeypatch)
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        with pytest.raises(install.InstallError, match="404"):
            install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert calls["n"] == 1 and waits == [] and not dest.exists()


def test_a_connection_reset_mid_body_resumes_from_what_arrived(tmp_path, monkeypatch):
    import socket
    import struct

    _waits(monkeypatch)
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if calls["n"] == 1:
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                self.wfile.write(BODY[:1000])
                self.wfile.flush()
                # Let the client take those bytes in, then close with a reset, not a
                # clean end: the body stops mid-stream.
                import time

                time.sleep(0.5)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                           struct.pack("ii", 1, 0))
                self.connection.close()
                return
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    server.handle_error = lambda *_a: None
    dest = tmp_path / "pkg.tgz"
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and calls["n"] == 2


def test_a_negative_content_length_promises_nothing(tmp_path):
    # Read to the close, as a missing length does; the pin's hash is still the check.
    import hashlib as _hashlib
    from types import SimpleNamespace

    chunks = iter([BODY[:1000], BODY[1000:], b""])
    resp = SimpleNamespace(headers={"Content-Length": "-1"}, read=lambda _n: next(chunks))
    part = tmp_path / "pkg.tgz.part"
    hasher, size, complete = install._read_body(
        resp, part, _hashlib.sha256(), 0, len(BODY), "https://example/pkg.tgz", 200)
    assert complete and size == len(BODY) and hasher.hexdigest() == SHA
    assert part.read_bytes() == BODY


def test_two_fetches_of_one_pin_at_once_never_interleave(tmp_path, monkeypatch):
    # The Catalog and a terminal install (or two entries pinning the same weights)
    # fetching one pin at once share its incoming/<sha256>.part: one downloads while
    # the other waits, and both are given the pinned file whole.
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    monkeypatch.setattr(install.mirror, "file_url", lambda sha256: "")
    asked = {"n": 0}

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self):
            asked["n"] += 1
            time.sleep(0.3)
            start = 0
            if self.headers.get("Range"):
                start = int(self.headers["Range"].removeprefix("bytes=").rstrip("-"))
                rest = BODY[start:]
                self.send_response(206)
                self.send_header("Content-Range",
                                 f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
            else:
                rest = BODY
                self.send_response(200)
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Slow)
    dests = [tmp_path / "one.tgz", tmp_path / "two.tgz"]
    errors = []

    def fetch(dest):
        try:
            install._fetch(url, SHA, dest, "", len(BODY))
        except BaseException as exc:            # noqa: BLE001 - reported below
            errors.append(exc)

    try:
        workers = [threading.Thread(target=fetch, args=(d,)) for d in dests]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=30)
    finally:
        _stop(server, thread)
    assert not errors and all(not w.is_alive() for w in workers)
    assert [d.read_bytes() for d in dests] == [BODY, BODY]
    assert asked["n"] >= 1
    assert not (tmp_path / "store" / "incoming" / f"{SHA}.part").exists()


def test_a_downloads_lock_is_reentrant_and_waits_other_threads(tmp_path, monkeypatch):
    # _stored holds a file's lock while _fetch takes it again in the same thread;
    # another thread waits for the outermost block.
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    order = []
    with install._sha_lock(SHA):
        with install._sha_lock(SHA):
            order.append("nested")
        def take():
            with install._sha_lock(SHA):
                order.append("other")
        worker = threading.Thread(target=take)
        worker.start()
        worker.join(timeout=0.3)
        assert worker.is_alive() and order == ["nested"]
    worker.join(timeout=5)
    assert order == ["nested", "other"]
