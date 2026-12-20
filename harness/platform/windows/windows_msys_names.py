# harness/platform/windows/windows_msys_names.py
# Purpose: Lets a program built on MSYS2's runtime (msys-2.0.dll, Cygwin's: MSYS2's bash, which
#   runs a skill pack's hook scripts on Windows) start and run in a Windows jail, for a launch
#   that asks (plan "msys_names"). The runtime makes its own named objects by their NT names, not
#   through Windows' own calls, which give an AppContainer's names its own folder:
#   * the folders of every process of one installation, \BaseNamedObjects\msys-2.0S5-<key> and
#     \Sessions\BNOLINKS\<session>\msys-2.0S5-<key>, which an AppContainer may not make (its
#     first step: "fatal error - NtCreateDirectoryObject(\BaseNamedObjects\msys-2.0S5-...):
#     0xC0000022", and bash ends before it runs a line). Each is made in the container's own
#     folder of named objects instead (\Sessions\<session>\AppContainerNamedObjects\<its SID>\),
#     where Windows puts the named objects of the container's own programs, so every process of
#     the jail finds the same folder and nothing outside the jail sees it;
#   * its pipes: those of its pipe(2) (a command substitution, a pipeline: "<key>-<pid>-pipe-nt-
#     0x<n>", made and opened relative to the folder of all pipes or by its whole name there:
#     "cannot make pipe for command substitution: Permission denied") and those it names
#     \\.\pipe\msys-... (its signal pipe, which every process makes as it starts: "fatal error -
#     couldn't create signal pipe, Win32 error 5"; its ptys' and FIFOs'), which an AppContainer
#     may make only under \Device\NamedPipe\LOCAL\. Each is made and opened there instead, where
#     a program of the container names its own pipes (\\.\pipe\LOCAL\...), with the access
#     list of the launch's pipes (windows_sandbox.new_pipe_names: this user, SYSTEM and the
#     container). The runtime makes them with none of their own, so they would take its token's
#     own, which it sets as it starts to its user, SYSTEM and the administrators alone: the
#     container could make each pipe but not open its other end ("pipe error: Permission
#     denied");
#   * the access list it gives, as it starts, its token for what it makes with none of its own
#     (its default one) and its own process: its user, SYSTEM and the administrators alone, which
#     shuts its own container out of all it makes so, Windows' own nameless pipes among them
#     ("fatal error - prefork: couldn't create pipe process tracker, Win32 error 5", at its
#     first fork). Each is given this user, SYSTEM and the container instead, as a jail's pipes
#     are (own_list): what its programs make stays theirs and the container's alone;
#   * the access lists it gives the named objects it shares between its processes (its shared
#     memory, "shared.5", and each process's, its events, mutexes and semaphores): everyone,
#     its user, the administrators and SYSTEM, but not the container, which may then make each
#     but never open it again ("fatal error in forked process - CreateFileMapping shared.5,
#     Win32 error 5"). Each is made with the container's own list instead (own_list);
#   * the access list of the link each process makes from its Windows process id to its own
#     (\...\winpid.<id>, for everyone to read, which is never an AppContainer): its parent then
#     could not read its child's, and took the child's id for 0 (Cygwin's fork returns
#     cygwin_pid() of the child, 0 when the link cannot be read), so the parent went on as
#     the child too (a subshell's line ran twice, and its parent's own next line never). It is
#     made with the container's own list instead, as the shared objects are.
#   It grants nothing: what the container may make or open is still the kernel's to decide, and
#   both places are the container's own.
# Used by: harness.platform.windows.windows_launch (a plan's "msys_names": WinJail.msys_names, which the
#   broker asks for a pack whose manifest says sandbox.windows_msys, and confine.command msys);
#   tests/platform/windows/test_windows_msys_names.py.
#
# As windows_ntdll_calls does for its calls, each is put right where the runtime asks Windows for
# it, in the started process alone, by the launch's debugger, before it runs its first
# instruction: ntdll's NtCreateDirectoryObject and NtOpenDirectoryObject, NtCreateNamedPipeFile,
# NtOpenFile and NtCreateFile each begin with a jump to a few instructions of Haskap's. They look
# at the name the call's object attributes (its third argument) give; one of these is made again,
# the name changed and its other arguments as they were, and every other call goes on as it was
# made: into the code windows_ntdll_calls put there first, when it did, else into the system call.
# NtSetInformationToken and NtSetSecurityObject begin so too: a token's default access list, and
# the process's own (its pseudo-handle's, the list alone), are set to the container's own list;
# and NtCreateSection, NtCreateEvent, NtCreateMutant, NtCreateSemaphore and
# NtCreateSymbolicLinkObject: an object made with an access list of its own is made with the
# container's own list instead.

from __future__ import annotations

import ctypes
import struct

from harness.platform.windows import windows_ntdll_calls as nt

# The stack of the code below, past the caller's: room for the call's own arguments beyond the
# first four (ten, NtCreateNamedPipeFile's), then a copy of its object attributes, their new
# UNICODE_STRING, its name, and the two registers it keeps.
_FRAME, _ARGS, _OA, _US, _BUF, _KEEP = 0x4C8, 0x20, 0x70, 0xA0, 0xB0, 0x4B0
_BUF_LEN = _KEEP - _BUF
_PAGE = 0x2000
# The system calls carried, each with how many arguments it takes.
_CALLS = ((b"NtCreateDirectoryObject", 3), (b"NtOpenDirectoryObject", 3),
          (b"NtCreateNamedPipeFile", 14), (b"NtOpenFile", 6), (b"NtCreateFile", 11))
# What marks one of the runtime's pipes, and where an AppContainer may make it.
PIPE_MARK, PIPES = "-pipe-nt-", "\\Device\\NamedPipe\\LOCAL\\"
# The runtime's pipes by a name of its own (\\.\pipe\msys-..., as Windows names them for a call).
NAMED = "\\??\\pipe\\msys-"
# The folder of all pipes, by its whole name.
ALL_PIPES = "\\Device\\NamedPipe\\"
# A jump written at a call's start (mov rax, <code>; jmp rax): windows_ntdll_calls' and these.
_JUMP = (b"\x48\xb8", b"\xff\xe0")
# The calls that set an access list: a token's information of a class (TokenDefaultDacl's), an
# object's security (DACL_SECURITY_INFORMATION alone) of a handle (the process's own: -1).
_LISTS = (b"NtSetInformationToken", b"NtSetSecurityObject")
# The calls that make the named objects a program shares between its processes, each with its
# object attributes in r8 (its links among them: winpid.<id>, how one process finds another's id).
_OBJECTS = (b"NtCreateSection", b"NtCreateEvent", b"NtCreateMutant", b"NtCreateSemaphore",
            b"NtCreateSymbolicLinkObject")
_TOKEN_DEFAULT_DACL, _DACL_ONLY = 6, 4


# One change of a name: a name that begins with ``match`` (in any case), and holds ``mark`` after
#   it when one is given, relative to nothing (``root`` False) or to a folder (``root`` True), is
#   ``to`` followed by the rest of it after ``match``, relative to nothing.
class Rule:
    # Keeps the rule's parts.
    def __init__(self, match: str, to: str, root: bool = False, mark: str = "") -> None:
        self.match, self.to, self.root, self.mark = match, to, root, mark


# Returns: (the container's own folder of named objects, the rules for its named-object folders,
#   those for its pipes) for the container ``sid`` in Windows session ``session``. Its pipe(2)'s
#   pipes are made by their name relative to the folder of all pipes, or by their whole name
#   (\Device\NamedPipe\<key>-<pid>-pipe-nt-0x<n>).
def rules_for(sid: str, session: int) -> tuple[str, list[Rule], list[Rule]]:
    own = f"\\Sessions\\{session}\\AppContainerNamedObjects\\{sid}\\"
    folders = [Rule("\\BaseNamedObjects\\", own),
               Rule(f"\\Sessions\\BNOLINKS\\{session}\\", own)]
    return own, folders, [Rule(NAMED, PIPES + "msys-"),
                          Rule("", PIPES, root=True, mark=PIPE_MARK),
                          Rule(ALL_PIPES, PIPES, mark=PIPE_MARK)]


# Returns: ``text`` as the code compares it: UTF-16 with each unit's 20h bit set (its case).
def _folded(text: str) -> bytes:
    return b"".join(struct.pack("<H", ord(c) | 0x20) for c in text)


# Returns: The code put in the place of a system call of ``args`` arguments: each of ``rules``
#   tried in turn on the name its object attributes (r8) give; the first that matches makes the
#   call through ``cont`` (an address: the code that was there, or the system call) with the
#   changed name, relative to nothing, and the access list at ``sd`` (an address) when one is
#   given, and returns its status; with none, the call goes on to ``cont`` as it was made. A
#   name longer than this code's room is left as it was.
def redirect_code(rules: list[Rule], args: int, cont: int, sd: int | None = None) -> bytes:
    parts: list = [
        nt._HOME,
        b"\x4d\x85\xc0", ("jump", 0x84, "go"),                        # test r8, r8
        b"\x49\x8b\x40\x10\x48\x85\xc0", ("jump", 0x84, "go"),        # rax = its name; test
        b"\x0f\xb7\x08\x81\xf9" + struct.pack("<I", _BUF_LEN),       # ecx = its length; cmp
        ("jump", 0x87, "go"),
        b"\x4c\x8b\x50\x08\x4d\x85\xd2", ("jump", 0x84, "go")]        # r10 = its text; test
    for i, r in enumerate(rules):
        pat, n, m = f"pat{i}", len(r.match) * 2, len(r.mark) * 2
        parts += [b"\x4d\x8b\x58\x08\x4d\x85\xdb",                     # r11 = its folder; test
                  ("jump", 0x84 if r.root else 0x85, f"next{i}"),
                  b"\x81\xf9" + struct.pack("<I", n + m), ("jump", 0x82, f"next{i}")]  # cmp ecx
        if n:
            parts += [("lea", b"\x48\x8d\x15", pat), b"\x45\x31\xc9",   # rdx = match; r9d = 0
                      ("at", f"cmp{i}"),
                      b"\x41\x81\xf9" + struct.pack("<I", n), ("jump", 0x83, f"begun{i}"),
                      (b"\x43\x0f\xb7\x04\x0a\x83\xc8\x20"              # eax = [r10+r9] | 20h
                       b"\x66\x42\x3b\x04\x0a"), ("jump", 0x85, f"next{i}"),  # cmp ax, [rdx+r9]
                      b"\x41\x83\xc1\x02", ("go", f"cmp{i}"),           # r9d += 2
                      ("at", f"begun{i}")]
        if m:
            parts += [b"\x41\xbb" + struct.pack("<I", n),                 # r11d = n (where)
                      ("at", f"outer{i}"),
                      b"\x89\xc8\x44\x29\xd8\x3d" + struct.pack("<I", m),  # eax = ecx - r11d; cmp
                      ("jump", 0x82, f"next{i}"),
                      ("lea", b"\x48\x8d\x15", f"mark{i}"), b"\x45\x31\xc9",  # rdx = mark; r9d = 0
                      ("at", f"inner{i}"),
                      b"\x41\x81\xf9" + struct.pack("<I", m), ("jump", 0x83, f"hit{i}"),
                      (b"\x4b\x8d\x04\x1a"                               # rax = r10 + r11
                       b"\x42\x0f\xb7\x04\x08\x83\xc8\x20"               # eax = [rax+r9] | 20h
                       b"\x66\x42\x3b\x04\x0a"), ("jump", 0x85, f"adv{i}"),
                      b"\x41\x83\xc1\x02", ("go", f"inner{i}"),
                      ("at", f"adv{i}"), b"\x41\x83\xc3\x02", ("go", f"outer{i}")]
        parts += [("at", f"hit{i}"), b"\x41\xb9" + struct.pack("<I", n)]  # r9d = n (skipped)
        parts += [("lea", b"\x48\x8d\x15", f"to{i}"),                  # rdx = its new start
                  b"\xb8" + struct.pack("<I", len(r.to) * 2), ("go", "make"),
                  ("at", f"next{i}")]
    parts += [
        # As it was made: on to what was there.
        ("at", "go"),
        b"\x48\x8b\x4c\x24\x08\x48\x8b\x54\x24\x10\x4c\x8b\x4c\x24\x20"  # rcx, rdx, r9 back
        b"\x49\xbb" + struct.pack("<Q", cont) + b"\x41\xff\xe3",          # mov r11, cont; jmp
        # The new name: rdx its start (eax bytes), then the name's own from r9d on.
        ("at", "make"),
        b"\x41\x89\xcb\x45\x29\xcb\x41\x01\xc3"                        # r11d = ecx - r9d + eax
        b"\x41\x81\xfb" + struct.pack("<I", _BUF_LEN), ("jump", 0x87, "go"),
        b"\x48\x81\xec" + struct.pack("<I", _FRAME),                    # sub rsp, FRAME
        nt._rsp(0x89, nt._RSI, _KEEP), nt._rsp(0x89, nt._RDI, _KEEP + 8),
        b"\x66\x44\x89\x9c\x24" + struct.pack("<i", _US)                # its length
        + b"\x66\x44\x89\x9c\x24" + struct.pack("<i", _US + 2),         # and room
        nt._rsp(0x8D, nt._RDI, _BUF), nt._rsp(0x89, nt._RDI, _US + 8),  # where it is
        (b"\x44\x29\xc9\x41\x89\xcb"                                     # ecx -= r9d; r11d = ecx
        b"\x48\x89\xd6\x89\xc1\xf3\xa4"                                 # rsi = rdx; copy eax
        b"\x4b\x8d\x34\x0a\x44\x89\xd9\xf3\xa4"),                        # rsi = r10 + r9; the rest
        # Its object attributes as they were, but relative to nothing and named so.
        *[b"\x49\x8b\x40" + bytes([8 * j]) + nt._rsp(0x89, nt._RAX, _OA + 8 * j)
          for j in range(6)],
        b"\x48\xc7\x84\x24" + struct.pack("<iI", _OA + 8, 0),
        nt._rsp(0x8D, nt._RAX, _US), nt._rsp(0x89, nt._RAX, _OA + 0x10),
        # (and given the access list ``sd``, when there is one)
        (b"\x48\xb8" + struct.pack("<Q", sd) + nt._rsp(0x89, nt._RAX, _OA + 0x20)
         if sd is not None else b""),
        # The caller's other arguments, where the call reads them.
        *[nt._rsp(0x8B, nt._RAX, _FRAME + 0x28 + 8 * i) + nt._rsp(0x89, nt._RAX, _ARGS + 8 * i)
          for i in range(max(0, args - 4))],
        nt._rsp(0x8B, nt._RSI, _KEEP), nt._rsp(0x8B, nt._RDI, _KEEP + 8),
        nt._rsp(0x8B, nt._RCX, _FRAME + 8), nt._rsp(0x8B, nt._RDX, _FRAME + 0x10),
        nt._rsp(0x8B, nt._R9, _FRAME + 0x20), nt._rsp(0x8D, nt._R8, _OA),
        b"\x48\xb8" + struct.pack("<Q", cont) + b"\xff\xd0",            # mov rax, cont; call
        b"\x48\x81\xc4" + struct.pack("<I", _FRAME) + b"\xc3"]          # add rsp, FRAME; ret
    for i, r in enumerate(rules):
        parts += [("at", f"pat{i}"), _folded(r.match), ("at", f"mark{i}"), _folded(r.mark),
                  ("at", f"to{i}"), r.to.encode("utf-16-le")]
    return nt._labelled(*parts)


# Returns: The code put in NtSetInformationToken's place: a token's default access list, when
#   that is what is set (its class, edx, TokenDefaultDacl), set to the TOKEN_DEFAULT_DACL at
#   ``held`` (an address) instead; every call then goes on to ``cont``.
def token_list_code(held: int, cont: int) -> bytes:
    return nt._labelled(
        b"\x83\xfa" + bytes([_TOKEN_DEFAULT_DACL]), ("jump", 0x85, "go"),  # cmp edx, 6
        b"\x49\xb8" + struct.pack("<Q", held),                               # mov r8, held
        b"\x41\xb9" + struct.pack("<I", 8),                                  # mov r9d, 8
        ("at", "go"), b"\x49\xbb" + struct.pack("<Q", cont) + b"\x41\xff\xe3")  # r11; jmp


# Returns: The code put in NtSetSecurityObject's place: the access list of the process itself
#   (its handle, rcx, the pseudo-handle -1; edx DACL_SECURITY_INFORMATION alone) set from the
#   security descriptor at ``sd`` (an address) instead; every call then goes on to ``cont``.
def process_list_code(sd: int, cont: int) -> bytes:
    return nt._labelled(
        b"\x48\x83\xf9\xff", ("jump", 0x85, "go"),                          # cmp rcx, -1
        b"\x83\xfa" + bytes([_DACL_ONLY]), ("jump", 0x85, "go"),             # cmp edx, 4
        b"\x49\xb8" + struct.pack("<Q", sd),                                 # mov r8, sd
        ("at", "go"), b"\x49\xbb" + struct.pack("<Q", cont) + b"\x41\xff\xe3")  # r11; jmp


# Returns: The code put in the place of a call that makes an object (_OBJECTS): the access list
#   its object attributes (r8) give, when they give one, made the security descriptor at ``sd``
#   (an address) instead; every call then goes on to ``cont``.
def object_list_code(sd: int, cont: int) -> bytes:
    return nt._labelled(
        b"\x4d\x85\xc0", ("jump", 0x84, "go"),                              # test r8, r8
        b"\x49\x83\x78\x20\x00", ("jump", 0x84, "go"),                      # cmp [r8+20h], 0
        b"\x48\xb8" + struct.pack("<Q", sd) + b"\x49\x89\x40\x20",          # [r8+20h] = sd
        ("at", "go"), b"\x49\xbb" + struct.pack("<Q", cont) + b"\x41\xff\xe3")  # r11; jmp


_OWN: dict[str, bytes] = {}


# Returns: The container ``sid``'s own access list, as a self-relative security descriptor with
#   it alone: all access for this user, SYSTEM and the container (found once for each).
# Errors: OSError when Windows refuses.
def own_list(sid: str) -> bytes:
    if sid not in _OWN:
        from harness.platform.windows import windows_sandbox

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.LocalFree.argtypes = [ctypes.c_void_p]
        held, size = ctypes.c_void_p(), ctypes.c_ulong()
        sddl = f"D:P(A;;GA;;;{windows_sandbox.user_sid()})(A;;GA;;;SY)(A;;GA;;;{sid})"
        if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                ctypes.c_wchar_p(sddl), 1, ctypes.byref(held), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            _OWN[sid] = ctypes.string_at(held, size.value)
        finally:
            k.LocalFree(held)
    return _OWN[sid]


# Returns: Where the code now at a system call's start ``head`` (its first 12 bytes) goes on
#   to: the code windows_ntdll_calls put there (its jump's address), or None for the call as
#   Windows made it.
def _put_there(head: bytes) -> int | None:
    if head[:2] == _JUMP[0] and head[10:12] == _JUMP[1]:
        return struct.unpack_from("<Q", head, 2)[0]
    return None


# Returns: (where, number) of each of ``names`` (system calls of ntdll, at one address in every
#   process until Windows restarts), read from this process's own ntdll, which no launch changes:
#   in a started process windows_ntdll_calls may have put its jump at the start of some already.
# Errors: OSError when one is not a system call as Haskap knows it.
def _system_calls(names) -> list[tuple[int, int]]:
    k = nt._api()
    ntdll = k.GetModuleHandleW("ntdll.dll")
    out = []
    for fn in names:
        at = k.GetProcAddress(ntdll, fn)
        held = ctypes.string_at(at, nt._STUB_LEN) if at else b""
        if held[:4] != nt._STUB[0] or held[8:] != nt._STUB[1]:
            raise OSError(f"{fn.decode()} is not a system call as Haskap knows it")
        out.append((at, struct.unpack_from("<I", held, 4)[0]))
    return out


# Returns: The Windows session this process runs in (a jail's processes run in the same).
def _session() -> int:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    out = ctypes.c_ulong()
    if not k.ProcessIdToSessionId(k.GetCurrentProcessId(), ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    return out.value


# Puts right, in the process ``handle`` (held before it runs) of the container ``sid``, the
#   names of its MSYS2 runtime's folders of named objects and pipes (rules_for), its pipes
#   made with the access list ``sd`` (a self-relative security descriptor: the launch's
#   PipeNames.sd) when one is given, after windows_ntdll_calls.give when that was given it too.
# Errors: OSError when Windows refuses, or when this Windows makes system calls another way.
def give(handle: int, sid: str, sd: bytes | None = None) -> None:
    k = nt._api()
    _own, folders, pipes = rules_for(sid, _session())
    found = []
    for (name, args), (stub, number) in zip(_CALLS, _system_calls(n for n, _a in _CALLS)):
        head = ctypes.create_string_buffer(12)
        if not k.ReadProcessMemory(handle, stub, head, 12, None):
            raise ctypes.WinError(ctypes.get_last_error())
        found.append((name, args, stub, number, _put_there(head.raw)))
    for name, (stub, number) in zip(_LISTS + _OBJECTS, _system_calls(_LISTS + _OBJECTS)):
        head = ctypes.create_string_buffer(12)
        if not k.ReadProcessMemory(handle, stub, head, 12, None):
            raise ctypes.WinError(ctypes.get_last_error())
        found.append((name, 0, stub, number, _put_there(head.raw)))
    page = k.VirtualAllocEx(handle, None, _PAGE, nt._MEM_COMMIT_RESERVE, nt._PAGE_READWRITE)
    if not page:
        raise ctypes.WinError(ctypes.get_last_error())
    body, patched = bytearray(), []
    # The access lists first, where the code finds them: the pipes' (when given), the
    # container's own, and a TOKEN_DEFAULT_DACL naming its list (at its offset in it).
    held = None
    if sd is not None:
        held = page
        body += sd + bytes(-len(sd) % 16)
    own = own_list(sid)
    own_at = page + len(body)
    body += own + bytes(-len(own) % 16)
    token_at = page + len(body)
    body += struct.pack("<QQ", own_at + struct.unpack_from("<I", own, 16)[0], 0)
    for name, args, stub, number, there in found:
        if there is None:
            # The system call as Windows made it, past the jump written at its start.
            there = page + len(body)
            body += nt._go_on(number, stub)
        folder = b"Directory" in name
        code = (token_list_code(token_at, there) if name == _LISTS[0] else
                process_list_code(own_at, there) if name == _LISTS[1] else
                object_list_code(own_at, there) if name in _OBJECTS else
                redirect_code(folders if folder else pipes, args, there,
                              None if folder else held))
        at = len(body)
        body += code
        patched.append((stub, page + at))
    if len(body) > _PAGE:
        raise OSError("the code put in the MSYS2 runtime's calls is too long")
    nt._write(handle, page, bytes(body).ljust(_PAGE, b"\0"), nt._PAGE_EXECUTE_READ)
    for stub, to in patched:
        nt._write(handle, stub, _JUMP[0] + struct.pack("<Q", to) + _JUMP[1])
