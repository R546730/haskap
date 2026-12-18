# harness/runtime/windows_ntdll_calls.py
# Purpose: Lets a program of a Windows jail do three things Windows refuses an AppContainer, put
#   right in each process as it starts, for a launch that asks:
#   * Make a pipe with an access list of its own ("only its owner and SYSTEM", as GitHub
#     Copilot CLI's runtime makes the pipes of every program it starts), in a launch whose
#     programs name their pipes as they like (windows_sandbox.new_pipe_names). Windows lets an
#     AppContainer open only what names the container, whoever made it, so the program is
#     refused its own pipe. Such a pipe is given Haskap's list instead: this user, SYSTEM and
#     the container. Every name leads to the container's own pipes, so the pipe opens to nobody
#     but the jail's own programs, which are this user's, as the program's own list has it.
#   * Open the folder of all pipes (\??\PIPE\), which Rust's standard library opens to make the
#     pipes of a program it starts with no name at all, in that same launch. Its device map has
#     no such folder, only the names in it, so it is opened by its device, as Windows' own
#     CreatePipe does: an AppContainer may make only nameless pipes there.
#   * List, open and look at a folder above the places it is given (the drive's root,
#     C:\Users, the person's own folder): the jail lets it at most look at those folders (their attributes;
#     not even that at C:\ and C:\Users, whose access lists only an administrator may
#     change), and a program that lists every folder above where it runs (esbuild, looking for
#     node_modules and package.json, as Vite does at every build; LibreOffice, finding each
#     folder's name as it is written by searching the folder above for it), or asks for each
#     one's attributes (git, looking for a repository above where it runs) stops at the first
#     it may not. Such a folder, refused, is opened as the same folder of a tree of the jail's
#     own instead (WinJail.lists_above), which holds the way down to each place it is given and
#     nothing else, as a Linux jail's folders above its mounts do, and which the jail may only
#     read: anything else, and any change, is refused as before.
# Used by: harness.runtime.windows_sandbox (PipeNames.give), harness.runtime.windows_launch;
#   tests/native_runtime/test_windows_exec_guard.py.
#
# Each is put right where every program asks Windows for a file or a pipe: ntdll's
# NtCreateNamedPipeFile, NtOpenFile and NtCreateFile (and, for a folder's attributes,
# NtQueryAttributesFile and NtQueryFullAttributesFile), in the memory of the started process alone,
# by the launch's debugger, before the process runs its first instruction. Each then begins with
# a jump to a few instructions of Haskap's, which change that one argument when it is one of
# these and go on into the system call; no file is changed, and every other call goes through as
# it was made. It grants nothing: what an AppContainer may open is still the kernel's to decide,
# and the tree is one the jail may only read.

from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes

# How ntdll makes a system call on x64: mov r10, rcx; mov eax, <number>; then syscall (or, as
# Windows says in a byte of its own, int 2e) and ret.
_STUB = (b"\x4c\x8b\xd1\xb8", b"\xf6\x04\x25\x08\x03\xfe\x7f\x01\x75\x03\x0f\x05\xc3\xcd\x2e\xc3")
_STUB_LEN, _SYSCALL_AT, _INT_2E_AT = 24, 0x12, 0x15
_FOLDER = "\\Device\\NamedPipe\\"
_MEM_COMMIT_RESERVE, _PAGE_READWRITE, _PAGE_EXECUTE_READ = 0x3000, 0x04, 0x20
_PAGE_EXECUTE_READWRITE = 0x40
# Where each part is in the pages written into a process: the code put in NtCreateNamedPipeFile's,
# NtOpenFile's and NtCreateFile's places, the name of the folder of all pipes, the start of each
# name in the tree of the way down (\\??\\<the tree>\\), the pipes' access list, and the code
# put in NtQueryAttributesFile's and NtQueryFullAttributesFile's places.
_CREATE_AT, _OPEN_AT, _FILE_AT, _NAME_AT, _TREE_AT, _SD_AT, _QUERY_AT, _FULL_AT, _PAGE = (
    0, 0x80, 0x380, 0x620, 0x680, 0x800, 0x1000, 0x1300, 0x2000)
_STATUS_ACCESS_DENIED = 0xC0000022
_OBJ_CASE_INSENSITIVE = 0x40

_API = None


# Returns: kernel32 with the functions used here declared.
def _api():
    global _API
    if _API is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        for fn, res, args in (
                (k.GetModuleHandleW, ptr, [wintypes.LPCWSTR]),
                (k.GetProcAddress, ptr, [ptr, ctypes.c_char_p]),
                (k.VirtualAllocEx, ptr, [wintypes.HANDLE, ptr, size, wintypes.DWORD,
                                         wintypes.DWORD]),
                (k.VirtualProtectEx, wintypes.BOOL, [wintypes.HANDLE, ptr, size, wintypes.DWORD,
                                                     ptr]),
                (k.ReadProcessMemory, wintypes.BOOL, [wintypes.HANDLE, ptr, ptr, size, ptr]),
                (k.WriteProcessMemory, wintypes.BOOL, [wintypes.HANDLE, ptr, ptr, size, ptr]),
                (k.FlushInstructionCache, wintypes.BOOL, [wintypes.HANDLE, ptr, size])):
            fn.restype, fn.argtypes = res, args
        _API = k
    return _API


# Returns: ``parts`` joined, each ("skip", <two bytes of a short jump's opcode>) made that jump
#   to the end of them all.
def _skipping(*parts) -> bytes:
    sizes = [2 if isinstance(p, tuple) else len(p) for p in parts]
    out = b""
    for i, p in enumerate(parts):
        out += p[1] + bytes([sum(sizes[i + 1:])]) if isinstance(p, tuple) else p
    return out


_IF_ZERO, _IF_NOT = ("skip", b"\x74"), ("skip", b"\x75")


# Returns: ``parts`` joined, where each is bytes, ("at", <label>) (a place, of no size),
#   ("jump", <0x84: if zero, 0x85: if not>, <label>) (a near conditional jump there) or
#   ("lea", <the instruction's first three bytes>, <label>) (its address, rip-relative). A
#   label not among them is one of ``outside``: its place from the start of these.
def _labelled(*parts, outside: dict[str, int] | None = None) -> bytes:
    places, at = dict(outside or {}), 0
    for p in parts:
        if isinstance(p, bytes):
            at += len(p)
        elif p[0] == "at":
            places[p[1]] = at
        else:
            at += 6 if p[0] == "jump" else 7
    out = b""
    for p in parts:
        if isinstance(p, bytes):
            out += p
        elif p[0] == "jump":
            out += bytes([0x0F, p[1]]) + struct.pack("<i", places[p[2]] - len(out) - 6)
        elif p[0] == "lea":
            out += p[1] + struct.pack("<i", places[p[2]] - len(out) - 7)
    return out


# Returns: The instructions that make ntdll's system call ``number`` whose stub is at ``stub``.
def _go_on(number: int, stub: int) -> bytes:
    to = [b"\x49\xbb" + struct.pack("<Q", stub + at) + b"\x41\xff\xe3"     # mov r11, ..; jmp r11
          for at in (_SYSCALL_AT, _INT_2E_AT)]
    return (_STUB[0] + struct.pack("<I", number)                     # mov r10, rcx; mov eax, n
            + _STUB[1][:8] + b"\x75" + bytes([len(to[0])])           # test byte [7ffe0308], 1; jne
            + to[0] + to[1])


# Returns: The instructions that make the system call ``number`` here and come back after it,
#   its status in eax (syscall, or int 2e where Windows says so, as ntdll's own stub does).
def _call(number: int) -> bytes:
    return (_STUB[0] + struct.pack("<I", number)                     # mov r10, rcx; mov eax, n
            + _STUB[1][:8] + b"\x75\x04"                             # test byte [7ffe0308], 1; jne
            + b"\x0f\x05\xeb\x02"                                    # syscall; jmp past int 2e
            + b"\xcd\x2e")                                           # int 2e


# Returns: The code in NtCreateNamedPipeFile's place: the access list its object attributes (r8)
#   name, if any, made the one ``sd`` bytes after this code's start.
def create_code(number: int, stub: int, sd: int) -> bytes:
    before = (
        b"\x4d\x85\xc0", _IF_ZERO,                                   # test r8, r8
        b"\x49\x83\x78\x20\x00", _IF_ZERO)                           # cmp [r8+20h], 0
    at = len(_skipping(*before)) + 7
    test = _skipping(*before, b"\x48\x8d\x05" + struct.pack("<i", sd - at)    # lea rax, [sd]
                     + b"\x49\x89\x40\x20")                          # mov [r8+20h], rax
    return test + _go_on(number, stub)


# Returns: The instructions, at the start of NtOpenFile's place, that make the name its object
#   attributes (r8) give, when it is \??\PIPE\ (in any case) and relative to nothing, the
#   UNICODE_STRING ``name`` bytes after their start.
def pipe_folder_code(name: int) -> bytes:
    before = (
        b"\x4d\x85\xc0", _IF_ZERO,                                   # test r8, r8
        b"\x49\x83\x78\x08\x00", _IF_NOT,                            # cmp [r8+8], 0
        b"\x49\x8b\x40\x10\x48\x85\xc0", _IF_ZERO,                   # mov rax, [r8+10h]; test
        b"\x66\x83\x38\x12", _IF_NOT,                                # cmp word [rax], 18
        b"\x48\x8b\x40\x08\x48\x85\xc0", _IF_ZERO,                   # mov rax, [rax+8]; test
        b"\x49\xba" + "\\??\\".encode("utf-16-le") + b"\x4c\x39\x10", _IF_NOT,
        b"\x4c\x8b\x58\x08\x49\xba" + b"\x20\x00" * 4 + b"\x4d\x09\xd3"  # r11 = in lower case
        + b"\x49\xba" + "pipe".encode("utf-16-le") + b"\x4d\x39\xd3", _IF_NOT,
        b"\x66\x83\x78\x10\x5c", _IF_NOT)                            # cmp word [rax+10h], '\'
    at = len(_skipping(*before)) + 7
    return _skipping(*before, b"\x48\x8d\x05" + struct.pack("<i", name - at)  # lea rax, [name]
                     + b"\x49\x89\x40\x10")                          # mov [r8+10h], rax


# Returns: ``mov``/``lea`` between the 64-bit register ``reg`` (0 rax .. 15 r15) and
#   [rsp + ``disp``]: ``op`` 0x8B loads it, 0x89 stores it, 0x8D takes the address.
def _rsp(op: int, reg: int, disp: int) -> bytes:
    return bytes([0x48 | (0x04 if reg >= 8 else 0), op, 0x84 | (reg & 7) << 3, 0x24]) \
        + struct.pack("<i", disp)


_RAX, _RCX, _RDX, _RSI, _RDI, _R8, _R9 = 0, 1, 2, 6, 7, 8, 9
# The stack of the code below, past the caller's: room for the system call's own arguments
# beyond the first four (seven, NtCreateFile's), then the object attributes of the way down,
# their UNICODE_STRING, its name, and the two registers it keeps.
_FRAME, _ARGS, _OA, _US, _BUF, _KEEP = 0x3B8, 0x28, 0x60, 0x90, 0xA0, 0x3A0
_BUF_LEN = _KEEP - _BUF


# Returns: The code in NtOpenFile's or NtCreateFile's place (system call ``number``): the call
#   made as it was; when it is refused (access denied) for a place by a name of its own
#   (\??\<drive>:\...), it is made again for the same place in the jail's tree of the way
#   down, the name ``prefix`` bytes after this code's start (``prefix_len`` bytes: \??\<the
#   tree>\) followed by the drive's letter and the rest of the name, its other arguments as they
#   were, and is refused still if that fails. The tree holds only the way down to the jail's
#   places, each folder empty but for it, and the jail may only read it: a folder above (C:\Users,
#   whose access list only an administrator may change, so no container may even look at it)
#   is listed and looked at as holding the way down alone, and anything else, or any change,
#   is refused as before. The call takes its first four arguments in registers, its object
#   attributes the ``named``th of them (NtOpenFile's and NtCreateFile's third, after the handle
#   and access; NtQueryAttributesFile's and NtQueryFullAttributesFile's first), and its
#   ``stack`` others on the stack: the four are kept in the caller's home space for them, and
#   the rest copied to this code's own stack for the second call.
def listing_code(number: int, prefix: int, prefix_len: int, named: int = 3,
                 stack: int = 7) -> bytes:
    up = _FRAME          # (the caller's stack, from this code's)
    longest = _BUF_LEN - prefix_len + 10
    home = (_RCX, _RDX, _R8, _R9)
    return _labelled(
        b"\x48\x89\x4c\x24\x08\x48\x89\x54\x24\x10"                  # mov [rsp+8], rcx; +10h, rdx
        b"\x4c\x89\x44\x24\x18\x4c\x89\x4c\x24\x20",                 # mov [rsp+18h], r8; +20h, r9
        _call(number),
        b"\x3d" + struct.pack("<I", _STATUS_ACCESS_DENIED), ("jump", 0x85, "done"),  # cmp eax
        _rsp(0x8B, _R8, 8 * named), b"\x4d\x85\xc0", ("jump", 0x84, "done"),  # r8 = its names; test
        b"\x49\x83\x78\x08\x00", ("jump", 0x85, "done"),               # cmp [r8+8], 0 (no root)
        b"\x49\x8b\x40\x10\x48\x85\xc0", ("jump", 0x84, "done"),       # mov rax, [r8+10h]; test
        b"\x0f\xb7\x08\x83\xf9\x0e", ("jump", 0x82, "done"),           # movzx ecx, word [rax]; <14
        b"\x81\xf9" + struct.pack("<I", longest), ("jump", 0x87, "done"),  # cmp ecx, longest; above
        b"\x48\x8b\x50\x08\x48\x85\xd2", ("jump", 0x84, "done"),       # mov rdx, [rax+8]; test
        b"\x49\xba" + "\\??\\".encode("utf-16-le") + b"\x4c\x39\x12",   # cmp [rdx], "\??\"
        ("jump", 0x85, "done"),
        b"\x66\x83\x7a\x0a\x3a", ("jump", 0x85, "done"),               # cmp word [rdx+0Ah], ':'
        b"\x66\x83\x7a\x0c\x5c", ("jump", 0x85, "done"),               # cmp word [rdx+0Ch], '\'
        b"\x48\x81\xec" + struct.pack("<I", _FRAME),                    # sub rsp, FRAME
        # Its name in the tree: the tree's, the drive's letter, the rest after "\??\X:".
        _rsp(0x89, _RSI, _KEEP), _rsp(0x89, _RDI, _KEEP + 8),           # keep rsi, rdi
        _rsp(0x8D, _RDI, _BUF), ("lea", b"\x48\x8d\x35", "prefix"),     # lea rdi, buf; rsi, prefix
        b"\xb9" + struct.pack("<I", prefix_len) + b"\xf3\xa4",           # mov ecx, len; rep movsb
        _rsp(0x8B, _R8, up + 8 * named),                                 # mov r8, the caller's
        b"\x49\x8b\x40\x10\x0f\xb7\x08\x48\x8b\x70\x08"                # rax = name; ecx = len; rsi
        b"\x66\x8b\x56\x08\x66\x89\x17\x48\x83\xc7\x02"                # dx = letter; [rdi] = dx
        b"\x48\x83\xc6\x0c\x83\xe9\x0c\xf3\xa4",                       # rsi += 12; ecx -= 12; copy
        _rsp(0x8D, _RAX, _BUF), b"\x48\x89\xfa\x48\x29\xc2",            # rax = buf; rdx = rdi - rax
        b"\x66\x89\x94\x24" + struct.pack("<i", _US)                   # mov [us], dx (length)
        + b"\x66\x89\x94\x24" + struct.pack("<i", _US + 2),             # mov [us+2], dx (its room)
        _rsp(0x89, _RAX, _US + 8),                                       # mov [us+8], rax (buffer)
        b"\xc7\x84\x24" + struct.pack("<iI", _OA, 0x30),                # length
        b"\x48\xc7\x84\x24" + struct.pack("<iI", _OA + 8, 0),           # relative to nothing
        _rsp(0x8D, _RAX, _US), _rsp(0x89, _RAX, _OA + 0x10),             # its name
        b"\xc7\x84\x24" + struct.pack("<iI", _OA + 0x18, _OBJ_CASE_INSENSITIVE),
        b"\x48\xc7\x84\x24" + struct.pack("<iI", _OA + 0x20, 0),        # no security descriptor
        b"\x48\xc7\x84\x24" + struct.pack("<iI", _OA + 0x28, 0),        # nor its quality of service
        _rsp(0x8B, _RSI, _KEEP), _rsp(0x8B, _RDI, _KEEP + 8),           # rsi, rdi as they were
        # The caller's other arguments, as it made them, where the second call reads them.
        *[_rsp(0x8B, _RAX, up + _ARGS + 8 * i) + _rsp(0x89, _RAX, _ARGS + 8 * i)
          for i in range(stack)],
        *[_rsp(0x8B, reg, up + 8 * (i + 1)) for i, reg in enumerate(home) if i + 1 != named],
        _rsp(0x8D, home[named - 1], _OA),
        _call(number),
        b"\x48\x81\xc4" + struct.pack("<I", _FRAME),                    # add rsp, FRAME
        # (Refused still where the tree has no such folder.)
        b"\x85\xc0", ("jump", 0x85, "refused"), b"\xc3",                 # test eax, eax; ret
        ("at", "refused"), b"\xb8" + struct.pack("<I", _STATUS_ACCESS_DENIED),  # mov eax, denied
        ("at", "done"), b"\xc3",
        outside={"prefix": prefix})


# Returns: (where, number) of each of ntdll's system calls ``names`` in the process ``handle``
#   (ntdll is at one address in every process until Windows restarts).
# Errors: OSError when Windows refuses, or when one is not a system call as Haskap knows it.
def _system_calls(handle: int, *names: bytes) -> list[tuple[int, int]]:
    k = _api()
    ntdll = k.GetModuleHandleW("ntdll.dll")
    out = []
    for fn in names:
        at = k.GetProcAddress(ntdll, fn)
        held = ctypes.create_string_buffer(_STUB_LEN)
        if not at or not k.ReadProcessMemory(handle, at, held, _STUB_LEN, None):
            raise ctypes.WinError(ctypes.get_last_error())
        if held.raw[:4] != _STUB[0] or held.raw[8:] != _STUB[1]:
            raise OSError(f"{fn.decode()} is not a system call as Haskap knows it")
        out.append((at, struct.unpack_from("<I", held.raw, 4)[0]))
    return out


# Puts right in the process ``handle`` (held before it runs): with ``sd`` its pipes (their
#   access list the self-relative security descriptor ``sd``, and the folder of all pipes); with
#   ``tree`` (a folder the jail may read, holding the way down to each place it is given, each
#   under its drive's letter: WinJail.lists_above) its listing of the folders above them.
# Errors: OSError when Windows refuses, or when this Windows makes system calls another way (the
#   process is then left as it was).
def give(handle: int, sd: bytes | None = None, tree: str | None = None) -> None:
    k = _api()
    (create, create_n), (opened, open_n), (made, made_n), (query, query_n), (full, full_n) = \
        _system_calls(handle, b"NtCreateNamedPipeFile", b"NtOpenFile", b"NtCreateFile",
                      b"NtQueryAttributesFile", b"NtQueryFullAttributesFile")
    if sd is not None and len(sd) > _QUERY_AT - _SD_AT:
        raise OSError("the access list of the jail's pipes is too long")
    prefix = ("\\??\\" + tree.rstrip("\\") + "\\").encode("utf-16-le") if tree else b""
    if len(prefix) > min(_SD_AT - _TREE_AT, _BUF_LEN // 2):
        raise OSError(f"the name of the jail's tree of the way down is too long: {tree}")
    page = k.VirtualAllocEx(handle, None, _PAGE, _MEM_COMMIT_RESERVE, _PAGE_READWRITE)
    if not page:
        raise ctypes.WinError(ctypes.get_last_error())
    body = bytearray(_PAGE)
    patched: list[tuple[int, int]] = []
    if sd is not None:
        folder = _FOLDER.encode("utf-16-le")
        body[_NAME_AT:_NAME_AT + 16 + len(folder)] = struct.pack(
            "<HHIQ", len(folder), len(folder) + 2, 0, page + _NAME_AT + 16) + folder
        body[_SD_AT:_SD_AT + len(sd)] = sd
        part = create_code(create_n, create, _SD_AT - _CREATE_AT)
        body[_CREATE_AT:_CREATE_AT + len(part)] = part
        patched.append((create, _CREATE_AT))
    first = pipe_folder_code(_NAME_AT - _OPEN_AT) if sd is not None else b""
    if tree:
        body[_TREE_AT:_TREE_AT + len(prefix)] = prefix
        rest = listing_code(open_n, _TREE_AT - _OPEN_AT - len(first), len(prefix))
        part = listing_code(made_n, _TREE_AT - _FILE_AT, len(prefix))
        if len(part) > _NAME_AT - _FILE_AT:
            raise OSError("the code put in NtCreateFile's place is too long")
        body[_FILE_AT:_FILE_AT + len(part)] = part
        patched.append((made, _FILE_AT))
        # A folder's attributes, asked for by its name (GetFileAttributes, git's lstat).
        for number, stub, at, end in ((query_n, query, _QUERY_AT, _FULL_AT),
                                      (full_n, full, _FULL_AT, _PAGE)):
            part = listing_code(number, _TREE_AT - at, len(prefix), named=1, stack=0)
            if len(part) > end - at:
                raise OSError("the code put in an attribute query's place is too long")
            body[at:at + len(part)] = part
            patched.append((stub, at))
    else:
        rest = _go_on(open_n, opened)
    if first or tree:
        part = first + rest
        if len(part) > _FILE_AT - _OPEN_AT:
            raise OSError("the code put in NtOpenFile's place is too long")
        body[_OPEN_AT:_OPEN_AT + len(part)] = part
        patched.append((opened, _OPEN_AT))
    _write(handle, page, bytes(body), _PAGE_EXECUTE_READ)
    for stub, at in patched:
        # mov rax, <code>; jmp rax
        _write(handle, stub, b"\x48\xb8" + struct.pack("<Q", page + at) + b"\xff\xe0")


# Writes ``data`` at ``at`` in the process ``handle``, its memory then protected as ``protect``
#   says (None: as it was).
# Errors: OSError when Windows refuses.
def _write(handle: int, at: int, data: bytes, protect: int | None = None) -> None:
    k = _api()
    old, n = wintypes.DWORD(), len(data)
    if not (k.VirtualProtectEx(handle, at, n, _PAGE_READWRITE if protect
                               else _PAGE_EXECUTE_READWRITE, ctypes.byref(old))
            and k.WriteProcessMemory(handle, at, data, n, None)
            and k.VirtualProtectEx(handle, at, n, protect or old.value, ctypes.byref(old))
            and k.FlushInstructionCache(handle, at, n)):
        raise ctypes.WinError(ctypes.get_last_error())
