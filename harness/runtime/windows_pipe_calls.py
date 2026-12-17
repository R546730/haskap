# harness/runtime/windows_pipe_calls.py
# Purpose: Lets a program of a Windows jail use two ways of making pipes that Windows refuses an
#   AppContainer, in a launch whose programs name their pipes as they like
#   (windows_sandbox.new_pipe_names):
#   * A pipe made with an access list of its own ("only its owner and SYSTEM", as GitHub
#     Copilot CLI's runtime makes the pipes of every program it starts). Windows lets an
#     AppContainer open only what names the container, whoever made it, so the program is
#     refused its own pipe. Such a pipe is given Haskap's list instead: this user, SYSTEM and
#     the container. Every name leads to the container's own pipes, so the pipe opens to nobody
#     but the jail's own programs, which are this user's, as the program's own list has it.
#   * The folder of all pipes (\??\PIPE\), which Rust's standard library opens to make the
#     pipes of a program it starts with no name at all. The launch's device map has no such
#     folder, only the names in it, so it is opened by its device, as Windows' own CreatePipe
#     does: an AppContainer may make only nameless pipes there.
# Used by: harness.runtime.windows_sandbox (PipeNames.give);
#   tests/native_runtime/test_windows_exec_guard.py.
#
# Both are put right where every program asks Windows for a pipe: ntdll's NtCreateNamedPipeFile
# and NtOpenFile, in the memory of the started process alone, by the launch's debugger, before
# the process runs its first instruction. Each then begins with a jump to a few instructions of
# Haskap's, which change that one argument when it is one of these two and go on into ntdll's own
# system call; no file is changed, and every other call goes through as it was made. It grants
# nothing: what an AppContainer may open is still the kernel's to decide.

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
# Where each part is in the page written into a process.
_CREATE_AT, _OPEN_AT, _NAME_AT, _SD_AT, _PAGE = 0, 0x100, 0x200, 0x300, 0x1000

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


# Returns: The instructions that make ntdll's system call ``number`` whose stub is at ``stub``.
def _go_on(number: int, stub: int) -> bytes:
    to = [b"\x49\xbb" + struct.pack("<Q", stub + at) + b"\x41\xff\xe3"     # mov r11, ..; jmp r11
          for at in (_SYSCALL_AT, _INT_2E_AT)]
    return (_STUB[0] + struct.pack("<I", number)                     # mov r10, rcx; mov eax, n
            + _STUB[1][:8] + b"\x75" + bytes([len(to[0])])           # test byte [7ffe0308], 1; jne
            + to[0] + to[1])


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


# Returns: The code in NtOpenFile's place: the name its object attributes (r8) give, when it is
#   \??\PIPE\ (in any case) and relative to nothing, made the UNICODE_STRING ``name`` bytes after
#   this code's start.
def open_code(number: int, stub: int, name: int) -> bytes:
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
    test = _skipping(*before, b"\x48\x8d\x05" + struct.pack("<i", name - at)  # lea rax, [name]
                     + b"\x49\x89\x40\x10")                          # mov [r8+10h], rax
    return test + _go_on(number, stub)


# Puts both right in the process ``handle`` (held before it runs), its pipes' access list the
#   self-relative security descriptor ``sd``.
# Errors: OSError when Windows refuses, or when this Windows makes system calls another way (the
#   process is then left as it was).
def give(handle: int, sd: bytes) -> None:
    k = _api()
    ntdll = k.GetModuleHandleW("ntdll.dll")
    stubs, numbers = [], []
    for fn in (b"NtCreateNamedPipeFile", b"NtOpenFile"):
        # (ntdll is at one address in every process until Windows restarts.)
        at = k.GetProcAddress(ntdll, fn)
        held = ctypes.create_string_buffer(_STUB_LEN)
        if not at or not k.ReadProcessMemory(handle, at, held, _STUB_LEN, None):
            raise ctypes.WinError(ctypes.get_last_error())
        if held.raw[:4] != _STUB[0] or held.raw[8:] != _STUB[1]:
            raise OSError(f"{fn.decode()} is not a system call as Haskap knows it")
        stubs.append(at)
        numbers.append(struct.unpack_from("<I", held.raw, 4)[0])
    if len(sd) > _PAGE - _SD_AT:
        raise OSError("the access list of the jail's pipes is too long")
    page = k.VirtualAllocEx(handle, None, _PAGE, _MEM_COMMIT_RESERVE, _PAGE_READWRITE)
    if not page:
        raise ctypes.WinError(ctypes.get_last_error())
    folder = _FOLDER.encode("utf-16-le")
    body = bytearray(_PAGE)
    for at, part in (
            (_CREATE_AT, create_code(numbers[0], stubs[0], _SD_AT - _CREATE_AT)),
            (_OPEN_AT, open_code(numbers[1], stubs[1], _NAME_AT - _OPEN_AT)),
            (_NAME_AT, struct.pack("<HHIQ", len(folder), len(folder) + 2, 0, page + _NAME_AT + 16)
             + folder), (_SD_AT, sd)):
        body[at:at + len(part)] = part
    _write(handle, page, bytes(body), _PAGE_EXECUTE_READ)
    for stub, at in zip(stubs, (_CREATE_AT, _OPEN_AT)):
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
