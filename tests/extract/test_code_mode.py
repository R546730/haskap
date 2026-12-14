# tests/extract/test_code_mode.py
# Purpose: The code-mode host's framed protocol is read defensively: a frame past the
#   size cap, a truncated frame, a body that is not JSON and a JSON body that is not an
#   object are each refused as a CodeModeError with the host killed, and a well-formed
#   frame arriving in small chunks is still read whole.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json
import struct
from types import SimpleNamespace

import pytest

from harness.extract import code_mode


def _session(data: bytes, chunk: int | None = None):
    killed = {"n": 0}
    stream = io.BytesIO(data)
    if chunk is not None:
        whole = stream.read
        stream.read = lambda n=-1: whole(min(n, chunk) if n >= 0 else chunk)
    proc = SimpleNamespace(
        stdout=stream, kill=lambda: killed.__setitem__("n", killed["n"] + 1))
    session = code_mode.Session.__new__(code_mode.Session)
    session.proc = proc
    return session, killed


def _frame(body: bytes) -> bytes:
    return struct.pack("<I", len(body)) + body


def test_a_frame_arriving_in_small_chunks_is_read_whole():
    message = {"type": "connection/ready", "version": 1}
    session, killed = _session(_frame(json.dumps(message).encode()), chunk=1)
    assert session._read() == message and killed["n"] == 0


@pytest.mark.parametrize("data,match", [
    (struct.pack("<I", code_mode.MAX_FRAME + 1), "past the"),
    (_frame(b"0123456789")[:9], "closed its output"),
    (b"\x05\x00", "closed its output"),
    (_frame(b"not json"), "not JSON"),
    (_frame(b"[]"), "not an object"),
    (_frame(b'"text"'), "not an object"),
])
def test_a_broken_frame_is_refused_and_the_host_killed(data, match):
    session, killed = _session(data)
    with pytest.raises(code_mode.CodeModeError, match=match):
        session._read()
    assert killed["n"] == 1
