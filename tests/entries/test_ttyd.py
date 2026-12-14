# tests/entries/test_ttyd.py
# Purpose: The pinned ttyd made ready for a jail (adapters/_shared/ttyd.py): a copy, executable;
#   on Windows one whose ConPTY pipes are named under \\.\pipe\LOCAL\, where an AppContainer may
#   make them, of the same length and nothing else changed, and a ttyd that names them
#   otherwise refused. Where mini-swe-agent is installed on Windows, its pinned ttyd.exe is
#   such a build. (A session served in the jail: tests/entries/test_mini_swe_agent_adapter.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys

import pytest

from adapters._shared import ttyd


def test_its_pipes_are_named_where_a_jail_may_make_them():
    data = (b"MZ..\\\\.\\pipe\\ttyd-term-in-%d-%d\0.." b"\\\\.\\pipe\\ttyd-term-out-%d-%d\0..")
    got = ttyd.local_pipes(data)
    assert len(got) == len(data)
    assert b"\\\\.\\pipe\\LOCAL\\ttyd-i-%d-%d\0" in got
    assert b"\\\\.\\pipe\\LOCAL\\ttyd-o-%d-%d\0" in got and b"ttyd-term" not in got
    assert got.replace(b"LOCAL\\ttyd-i", b"").startswith(b"MZ..")
    # Another build's names (or a second copy of one) are refused, never half-changed.
    for other in (b"MZ", data + data, data.replace(b"term-out", b"term-0ut")):
        with pytest.raises(ValueError, match="cannot run in a Windows jail"):
            ttyd.local_pipes(other)


def test_a_runnable_copy_is_made_and_the_pinned_file_kept(tmp_path):
    pinned = tmp_path / "inst" / ttyd.name()
    pinned.parent.mkdir()
    data = b"\\\\.\\pipe\\ttyd-term-in-%d-%d\0\\\\.\\pipe\\ttyd-term-out-%d-%d\0"
    pinned.write_bytes(data)
    got = ttyd.runnable(pinned, tmp_path / "scratch" / "bin" / ttyd.name())
    assert got == tmp_path / "scratch" / "bin" / ttyd.name() and pinned.read_bytes() == data
    assert got.read_bytes() == (ttyd.local_pipes(data) if sys.platform == "win32" else data)


def test_the_pinned_windows_build_names_its_pipes_as_expected():
    from harness.entries import install, registry

    if sys.platform != "win32":
        pytest.skip("ttyd's Windows build is pinned for Windows")
    e = registry.get("mini-swe-agent")
    inst = install.installed(e) if e is not None else None
    if inst is None:
        pytest.skip("mini-swe-agent is not installed here")
    data = (inst / "bin" / "ttyd.exe").read_bytes()
    assert len(ttyd.local_pipes(data)) == len(data)
