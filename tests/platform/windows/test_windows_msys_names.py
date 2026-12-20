# tests/platform/windows/test_windows_msys_names.py
# Purpose: Checks harness.platform.windows.windows_msys_names, which lets MSYS2's runtime (the bash a skill
#   pack pins for its hook scripts on Windows) run in a Windows jail:
#   * its rules: the runtime's folders of named objects (\BaseNamedObjects\..., and its session's
#     \Sessions\BNOLINKS\<n>\...) made in the container's own folder, its pipes under
#     \Device\NamedPipe\LOCAL\;
#   * the code put in each call's place, run here in this process with a stand-in for the call:
#     a name a rule matches (in any case) reaches it changed, relative to nothing, with every
#     other argument (the ten on the stack too) as it was made and its status returned, a pipe
#     with the launch's access list in place of the runtime's none or its own; any other
#     name, a name of another session, a pipe relative to nothing and a name too long reach it
#     as they were;
#   * the access lists the runtime gives its token (its default one) and its own process are the
#     container's own (this user, SYSTEM and the container); any other information of a token,
#     or security of another object or of more than its list, reaches the call as it was; an
#     object it makes with an access list of its own (its shared memory, events, mutexes,
#     semaphores, the link from its Windows process id) is made with the container's own, one
#     with none as it was;
#   * the jump windows_ntdll_calls writes at a call's start is followed, so both changes hold;
#   * who asks: Academic Research Skills' manifest (sandbox.windows_msys), its host's jail plan
#     given "msys_names" by the broker, confine.command's msys;
#   * the real jail: the pack's pinned MSYS2 bash, confined with no network, runs a bash-only
#     line with a command substitution and a pipeline (a fork and a pipe each).
# Used by: pytest.

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from harness.platform.windows import windows_msys_names as mn

SID = "S-1-15-2-11-22-33"
OWN = f"\\Sessions\\1\\AppContainerNamedObjects\\{SID}\\"


# The rules for a container in session 1: its folders and its pipes.
def test_its_rules_make_the_runtimes_names_the_containers_own():
    own, folders, pipes = mn.rules_for(SID, 1)
    assert own == OWN
    assert [(r.match, r.to, r.root, r.mark) for r in folders] == [
        ("\\BaseNamedObjects\\", OWN, False, ""),
        ("\\Sessions\\BNOLINKS\\1\\", OWN, False, "")]
    assert [(r.match, r.to, r.root, r.mark) for r in pipes] == [
        ("\\??\\pipe\\msys-", "\\Device\\NamedPipe\\LOCAL\\msys-", False, ""),
        ("", "\\Device\\NamedPipe\\LOCAL\\", True, "-pipe-nt-"),
        ("\\Device\\NamedPipe\\", "\\Device\\NamedPipe\\LOCAL\\", False, "-pipe-nt-")]


# The jump windows_ntdll_calls writes at a call's start is read back as where it goes; a call's
# own start (mov r10, rcx; mov eax, n) is none.
def test_the_code_already_at_a_calls_start_is_gone_on_to():
    assert mn._put_there(b"\x48\xb8" + struct.pack("<Q", 0x7FF612345678) + b"\xff\xe0") \
        == 0x7FF612345678
    assert mn._put_there(b"\x4c\x8b\xd1\xb8\x10\x00\x00\x00\xf6\x04\x25\x08") is None


# Academic Research Skills asks for it, and the broker gives its host's jail the plan's
# msys_names for it.
def test_who_asks_for_it():
    from harness.entries import registry

    assert registry.get("academic-research-skills").manifest.sandbox.windows_msys
    assert not registry.get("claude-code").manifest.sandbox.windows_msys
    src = (Path(__file__).parents[3] / "harness" / "entries" / "broker.py").read_text(
        encoding="utf-8")
    assert 'e.manifest.sandbox.windows_msys for e in asking' in src
    assert 'win.plan["msys_names"] = True' in src


class _US(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                ("Buffer", ctypes.c_void_p)]


class _OA(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ulong), ("RootDirectory", ctypes.c_void_p),
                ("ObjectName", ctypes.c_void_p), ("Attributes", ctypes.c_ulong),
                ("SecurityDescriptor", ctypes.c_void_p),
                ("SecurityQualityOfService", ctypes.c_void_p)]


# Returns: (object attributes naming ``name`` relative to ``root``, what they hold, kept alive).
def _named(name: str, root: int = 0):
    buf = ctypes.create_unicode_buffer(name)
    us = _US(len(name) * 2, len(name) * 2 + 2, ctypes.addressof(buf))
    oa = _OA(ctypes.sizeof(_OA), root or None, ctypes.addressof(us), 0x40, 0x5D5D, None)
    return oa, (buf, us)


# Returns: (the name and folder the object attributes at ``at`` give, their attributes).
def _read(at: int) -> tuple[str, int, int]:
    oa = _OA.from_address(at)
    us = _US.from_address(oa.ObjectName)
    return (ctypes.wstring_at(us.Buffer, us.Length // 2), oa.RootDirectory or 0,
            oa.SecurityDescriptor or 0)


# Returns: A function running ``code`` here (executable memory of its own, kept in ``keep``).
def _runnable(code: bytes, kind, keep: list):
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.VirtualAlloc.restype = ctypes.c_void_p
    k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong, ctypes.c_ulong]
    at = k.VirtualAlloc(None, 0x4000, 0x3000, 0x40)
    assert at
    ctypes.memmove(at, code, len(code))
    keep.append(at)
    return kind(at)


_THREE = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)
_FOURTEEN = ctypes.CFUNCTYPE(ctypes.c_long, *([ctypes.c_uint64] * 14))


# A folder's name: the runtime's, in any case, and its session's, reach the call in the
# container's own folder, relative to nothing, its other arguments as they were and its status
# returned; any other name, another session's, one relative to a folder and one too long reach
# it as they were.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows x64 code")
def test_a_folders_name_reaches_the_call_made_the_containers_own():
    seen: list = []

    @_THREE
    def call(handle, access, oa):
        seen.append((handle, access, oa, *_read(oa)))
        return -0x3FFFFFDE  # (0xC0000022: its status, whatever it is, is returned)

    _own, folders, _pipes = mn.rules_for(SID, 1)
    keep: list = []
    run = _runnable(mn.redirect_code(folders, 3, ctypes.cast(call, ctypes.c_void_p).value),
                    _THREE, keep)
    for name, root, want in [
            ("\\BaseNamedObjects\\msys-2.0S5-45d3", 0, OWN + "msys-2.0S5-45d3"),
            ("\\basenamedobjects\\Cyg", 0, OWN + "Cyg"),
            ("\\Sessions\\BNOLINKS\\1\\msys-2.0S5-45d3", 0, OWN + "msys-2.0S5-45d3"),
            ("\\Sessions\\BNOLINKS\\2\\msys", 0, None),
            ("\\BaseNamedObjects\\x", 0x44, None),
            ("\\BaseNamedObject", 0, None),
            ("\\KnownDlls", 0, None),
            ("\\BaseNamedObjects\\" + "x" * 600, 0, None)]:
        oa, _kept = _named(name, root)
        seen.clear()
        assert run(0x1234, 0xF000F, ctypes.addressof(oa)) == -0x3FFFFFDE
        handle, access, at, got, folder, sd = seen[0]
        assert (handle, access, sd) == (0x1234, 0xF000F, 0x5D5D)
        if want is None:
            assert (at, got, folder) == (ctypes.addressof(oa), name, root), name
        else:
            assert at != ctypes.addressof(oa) and (got, folder) == (want, 0), name
        assert _read(ctypes.addressof(oa))[:2] == (name, root)  # (the caller's own unchanged)


# A pipe of the runtime's (made relative to the folder of all pipes, or by its whole name there,
# "<key>-<pid>-pipe-nt-0x<n>", or named \\.\pipe\msys-...) reaches the call under
# \Device\NamedPipe\LOCAL\, relative to nothing, with the launch's access list (the runtime
# gives none, so its token's own, which shuts the container out of the pipe's other end), its ten
# arguments on the stack as they were; another name, or one relative to nothing, reaches it as it
# was; without an access list to give, a pipe keeps its own.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows x64 code")
def test_a_runtime_pipe_reaches_the_call_under_local():
    seen: list = []

    @_FOURTEEN
    def call(*args):
        seen.append((args, *_read(args[2])))
        return 0

    _own, _folders, pipes = mn.rules_for(SID, 1)
    keep: list = []
    to = ctypes.cast(call, ctypes.c_void_p).value
    run = _runnable(mn.redirect_code(pipes, 14, to, sd=0x5D5D5D5D5D), _FOURTEEN, keep)
    kept = _runnable(mn.redirect_code(pipes, 14, to), _FOURTEEN, keep)
    rest = [0x1000 + i for i in range(10)]
    for name, root, want in [
            ("45d3aae4d63fcd3a-812-pipe-nt-0x2a", 0x88, ("\\Device\\NamedPipe\\LOCAL\\"
             "45d3aae4d63fcd3a-812-pipe-nt-0x2a")),
            ("x-PIPE-NT-y", 0x88, "\\Device\\NamedPipe\\LOCAL\\x-PIPE-NT-y"),
            ("45d3-812-pipe-nt-0x2a", 0, None),
            ("\\Device\\NamedPipe\\45d3-812-pipe-nt-0x2a", 0,
             "\\Device\\NamedPipe\\LOCAL\\45d3-812-pipe-nt-0x2a"),
            ("\\Device\\NamedPipe\\", 0, None),
            ("\\Device\\NamedPipe\\chrome.812", 0, None),
            ("\\??\\PIPE\\msys-45d3-812-sigwait", 0,
             "\\Device\\NamedPipe\\LOCAL\\msys-45d3-812-sigwait"),
            ("\\??\\pipe\\msys-45d3", 0x88, None),
            ("\\??\\pipe\\chrome.812", 0, None),
            ("chrome.812.pipe", 0x88, None),
            ("-pipe-n", 0x88, None)]:
        oa, _kept = _named(name, root)
        seen.clear()
        assert run(0x10, 0x20, ctypes.addressof(oa), 0x40, *rest) == 0
        args, got, folder, sd = seen[0]
        assert (args[0], args[1], args[3], list(args[4:])) == (0x10, 0x20, 0x40, rest)
        assert (got, folder) == ((name, root) if want is None else (want, 0)), name
        assert sd == (0x5D5D if want is None else 0x5D5D5D5D5D), name
        seen.clear()
        assert kept(0x10, 0x20, ctypes.addressof(oa), 0x40, *rest) == 0
        assert seen[0][1:] == ((name, root, 0x5D5D) if want is None else (want, 0, 0x5D5D)), name


_FOUR = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64,
                         ctypes.c_uint64)


# A token's default access list (TokenDefaultDacl, 6) reaches the call as the TOKEN_DEFAULT_DACL
# given, its length 8; any other class reaches it as it was.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows x64 code")
def test_a_tokens_default_list_reaches_the_call_as_the_containers_own():
    seen: list = []

    @_FOUR
    def call(*args):
        seen.append(args)
        return 0

    keep: list = []
    run = _runnable(mn.token_list_code(0x7E7E7E7E, ctypes.cast(call, ctypes.c_void_p).value),
                    _FOUR, keep)
    for klass, want in ((6, (0x44, 6, 0x7E7E7E7E, 8)), (5, (0x44, 5, 0x1234, 0x10)),
                        (0x10006, (0x44, 0x10006, 0x1234, 0x10))):
        seen.clear()
        assert run(0x44, klass, 0x1234, 0x10) == 0
        assert seen == [want], klass


# The process's own access list (its pseudo-handle, the list alone) reaches the call as the
# security descriptor given; another handle's, or more than its list, reaches it as it was.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows x64 code")
def test_the_processs_own_list_reaches_the_call_as_the_containers_own():
    seen: list = []

    @_THREE
    def call(*args):
        seen.append(args)
        return 0

    keep: list = []
    run = _runnable(mn.process_list_code(0x5E5E5E5E, ctypes.cast(call, ctypes.c_void_p).value),
                    _THREE, keep)
    me = 0xFFFFFFFFFFFFFFFF
    for handle, info, want in ((me, 4, 0x5E5E5E5E), (0x88, 4, 0x1234), (me, 5, 0x1234),
                               (me, 0x80000004, 0x1234)):
        seen.clear()
        assert run(handle, info, 0x1234) == 0
        assert seen == [(handle, info, want)], (handle, info)


# Every call that makes an object with a list of its own is one given the container's: the link
# from a process's Windows id (winpid.<id>) too, which a parent reads to learn its forked child's.
def test_the_calls_that_make_objects_include_the_process_id_link():
    assert set(mn._OBJECTS) == {b"NtCreateSection", b"NtCreateEvent", b"NtCreateMutant",
                                b"NtCreateSemaphore", b"NtCreateSymbolicLinkObject"}


# An object made with an access list of its own (shared memory, an event, a mutex, a semaphore)
# reaches the call with the one given in its object attributes, its other arguments as they were;
# one with none, or no object attributes, reaches it as it was.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows x64 code")
def test_an_object_made_with_a_list_of_its_own_is_made_with_the_containers():
    seen: list = []

    @_FOUR
    def call(*args):
        seen.append((args, _read(args[2]) if args[2] else None))
        return 0

    keep: list = []
    run = _runnable(mn.object_list_code(0x4E4E4E4E, ctypes.cast(call, ctypes.c_void_p).value),
                    _FOUR, keep)
    oa, _kept = _named("shared.5", 0x30)
    assert run(0x10, 0xF001F, ctypes.addressof(oa), 0x77) == 0
    assert seen == [((0x10, 0xF001F, ctypes.addressof(oa), 0x77), ("shared.5", 0x30, 0x4E4E4E4E))]
    oa, _kept = _named("cygpid.12", 0x30)
    oa.SecurityDescriptor = None
    seen.clear()
    assert run(0x10, 0xF001F, ctypes.addressof(oa), 0x77) == 0
    assert seen[0][1] == ("cygpid.12", 0x30, 0)
    seen.clear()
    assert run(0x10, 0xF001F, 0, 0x77) == 0
    assert seen == [((0x10, 0xF001F, 0, 0x77), None)]


# The container's own list: all access for this user, SYSTEM and the container, nothing else.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows security descriptors")
def test_the_containers_own_list_lets_in_the_user_system_and_it():
    from harness.platform.windows import windows_sandbox

    sd = mn.own_list(SID)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    out = ctypes.c_wchar_p()
    assert adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        ctypes.c_char_p(sd), 1, 4, ctypes.byref(out), None)
    assert out.value == (f"D:P(A;;GA;;;{windows_sandbox.user_sid()})(A;;GA;;;SY)"
                         f"(A;;GA;;;{SID})")
    dacl = struct.unpack_from("<I", sd, 16)[0]
    assert sd[dacl] == 2 and dacl + struct.unpack_from("<H", sd, dacl + 2)[0] <= len(sd)


# The jail, offline: the pack's pinned MSYS2 bash (installed with Academic Research Skills) runs
# a bash-only line with a command substitution and a pipeline, once its runtime's names are the
# container's own; it is never run outside a jail.
def _bash() -> Path | None:
    if sys.platform != "win32":
        return None
    from adapters._shared import skills
    from harness.entries import registry

    return skills.windows_bash(registry.get("academic-research-skills"))


@pytest.mark.skipif(_bash() is None, reason="Academic Research Skills' MSYS2 bash is not installed")
def test_the_packs_msys2_bash_runs_in_the_jail(tmp_path):
    from harness.runtime import confine

    bash = _bash()
    line = ('x=abc; [[ "$x" =~ a(b)c ]] && echo "match ${BASH_REMATCH[1]}"; '
            'y=$(echo forked); echo "sub $y"; echo piped | cat; echo end')
    argv = confine.command([str(bash), "--noprofile", "--norc", "-c", line], [tmp_path],
                           readable=[bash.parents[2]], msys=True)
    # Its own folder first on PATH, as a hook's shell has it: another MSYS2 (Git's) has its
    # own runtime, which a program of the pack's cannot fork into.
    env = {**os.environ, "PATH": os.pathsep.join([str(bash.parent), os.environ.get("PATH", "")])}
    r = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False,
                       stdin=subprocess.DEVNULL, cwd=tmp_path, env=env)
    assert r.returncode == 0, (r.stdout, r.stderr[-2000:])
    assert r.stdout.split() == ["match", "b", "sub", "forked", "piped", "end"], r.stdout
