# harness/entries/pe_base.py
# Purpose: Marks the Windows programs and DLLs of a pinned download that ask for a fixed address
#   (a PE file whose header lacks DYNAMIC_BASE, its relocations kept) to take the address
#   Windows chooses for them instead (a release download's ``shared_base``: harness.entries.
#   manifest.Download). In an AppContainer, Haskap's jail, Windows loads such a file at a new
#   address in every process, even where the one it asks for is free; one it chooses is the same
#   in every process until Windows restarts. A program built on MSYS2's runtime (Cygwin's)
#   copies a forked child's memory from its parent by address, so it finds its program and DLLs
#   where they were only so: MSYS2's bash otherwise cannot fork there ("fork: Resource
#   temporarily unavailable", each child ending with an access violation as its runtime starts).
#   The one bit is the only change, and the header's checksum is made right for it; a file that
#   cannot move (no relocations), one already so, and every file that is not a PE image are
#   left as they are.
# Used by: harness.entries.install._place; tests/entries/test_pe_base.py.

from __future__ import annotations

import struct
from pathlib import Path

# IMAGE_DLLCHARACTERISTICS_DYNAMIC_BASE, IMAGE_FILE_RELOCS_STRIPPED and the base relocation
# table's place among the optional header's data directories.
DYNAMIC_BASE, RELOCS_STRIPPED, _RELOC_DIR = 0x0040, 0x0001, 5


# Returns: The PE checksum of the image ``data`` (as Windows' CheckSumMappedFile computes it),
#   its own checksum field at offset ``at`` counted as zero.
def checksum(data: bytes, at: int) -> int:
    body = bytearray(data)
    body[at:at + 4] = bytes(4)
    if len(body) % 2:
        body.append(0)
    total = sum(struct.unpack(f"<{len(body) // 2}H", body))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (total + len(data)) & 0xFFFFFFFF


# Returns: ``data`` with DYNAMIC_BASE set and its checksum made right when it is a PE image that
#   asks for a fixed address and can be moved; None when it is left as it is (not a PE image,
#   already so, or without relocations).
def marked(data: bytes) -> bytes | None:
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if pe + 24 + 72 > len(data) or data[pe:pe + 4] != b"PE\0\0":
        return None
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dirs = {0x10B: opt + 96, 0x20B: opt + 112}.get(magic)
    if dirs is None or dirs + 8 * (_RELOC_DIR + 1) > len(data):
        return None
    count = struct.unpack_from("<I", data, dirs - 4)[0]
    flags = struct.unpack_from("<H", data, opt + 70)[0]
    relocs = (struct.unpack_from("<II", data, dirs + 8 * _RELOC_DIR)
              if count > _RELOC_DIR else (0, 0))
    if flags & DYNAMIC_BASE or struct.unpack_from("<H", data, pe + 22)[0] & RELOCS_STRIPPED \
            or not relocs[0] or not relocs[1]:
        return None
    out = bytearray(data)
    struct.pack_into("<H", out, opt + 70, flags | DYNAMIC_BASE)
    if struct.unpack_from("<I", data, opt + 64)[0]:
        struct.pack_into("<I", out, opt + 64, checksum(bytes(out), opt + 64))
    return bytes(out)


# Marks each PE program and DLL (.exe, .dll) among ``paths`` (files, and folders walked) that
#   asks for a fixed address as marked() says.
# Returns: The files it changed.
def mark(paths) -> list[Path]:
    changed = []
    for p in paths:
        p = Path(p)
        files = sorted(p.rglob("*")) if p.is_dir() else [p]
        for f in files:
            if f.suffix.lower() not in (".exe", ".dll") or not f.is_file() or f.is_symlink():
                continue
            new = marked(f.read_bytes())
            if new is not None:
                f.write_bytes(new)
                changed.append(f)
    return changed
