# tests/entries/test_pe_base.py
# Purpose: Checks harness.entries.pe_base, the marking of a download's Windows programs and DLLs
#   that ask for a fixed address (a release download's shared_base): only such a file that can
#   move is changed, by its DYNAMIC_BASE bit and its checksum alone, the checksum as Windows
#   computes it; and that harness.entries.install places a download so, its ``only`` members
#   alone.

import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

from harness.entries import install, pe_base
from harness.entries.manifest import Download

_PE, _OPT = 0x80, 0x98


# Returns: A small PE image: its DllCharacteristics ``flags``, its base relocation table
#   ``relocs`` (RVA, size), relocations stripped when ``stripped``, PE32+ (or PE32 with
#   ``magic`` 0x10B), and its checksum set when ``summed``.
def _image(flags=0x8000, relocs=(0x3000, 0x10), stripped=False, magic=0x20B, summed=True):
    d = bytearray(0x400)
    d[0:2] = b"MZ"
    struct.pack_into("<I", d, 0x3C, _PE)
    d[_PE:_PE + 4] = b"PE\0\0"
    struct.pack_into("<H", d, _PE + 4, 0x8664)
    struct.pack_into("<H", d, _PE + 22, 0x22 | (pe_base.RELOCS_STRIPPED if stripped else 0))
    struct.pack_into("<H", d, _OPT, magic)
    struct.pack_into("<H", d, _OPT + 70, flags)
    dirs = _OPT + (112 if magic == 0x20B else 96)
    struct.pack_into("<I", d, dirs - 4, 16)
    struct.pack_into("<II", d, dirs + 8 * 5, *relocs)
    if summed:
        struct.pack_into("<I", d, _OPT + 64, pe_base.checksum(bytes(d), _OPT + 64))
    return bytes(d)


def _flags(data):
    return struct.unpack_from("<H", data, _OPT + 70)[0]


def test_a_program_that_asks_for_a_fixed_address_is_marked_by_that_bit_and_its_checksum():
    old = _image()
    new = pe_base.marked(old)
    assert new is not None and _flags(new) == 0x8040
    assert [i for i in range(len(old)) if old[i] != new[i]] and all(
        i in (_OPT + 70, _OPT + 71, *range(_OPT + 64, _OPT + 68))
        for i in range(len(old)) if old[i] != new[i])
    assert struct.unpack_from("<I", new, _OPT + 64)[0] == pe_base.checksum(new, _OPT + 64)


def test_a_32_bit_image_is_marked_too_and_one_without_a_checksum_keeps_none():
    new = pe_base.marked(_image(flags=0, magic=0x10B, summed=False))
    assert new is not None and _flags(new) == 0x40
    assert struct.unpack_from("<I", new, _OPT + 64)[0] == 0


@pytest.mark.parametrize("data", [
    _image(flags=0x8040),                        # already takes the address Windows chooses
    _image(relocs=(0, 0)),                       # nothing to move it by
    _image(stripped=True),                       # its relocations stripped
    b"MZ" + bytes(0x80),                         # no PE header
    b"#!/bin/sh\necho hi\n",                     # not a program at all
])
def test_every_other_file_is_left_as_it_is(data):
    assert pe_base.marked(data) is None


def test_mark_changes_the_programs_and_dlls_named_or_under_a_folder_alone(tmp_path):
    (tmp_path / "bin").mkdir()
    for name in ("a.exe", "b.DLL", "c.txt", "d.exe"):
        (tmp_path / "bin" / name).write_bytes(_image())
    (tmp_path / "e.exe").write_bytes(_image())
    changed = pe_base.mark([tmp_path / "bin"])
    assert sorted(p.name for p in changed) == ["a.exe", "b.DLL", "d.exe"]
    assert pe_base.marked((tmp_path / "bin" / "c.txt").read_bytes()) is not None  # not a program
    assert pe_base.marked((tmp_path / "e.exe").read_bytes()) is not None          # not named
    assert pe_base.mark([tmp_path / "bin"]) == []                                  # done once


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own programs carry its checksum")
def test_the_checksum_is_the_one_windows_gives_its_own_programs():
    for name in ("notepad.exe", "kernel32.dll"):
        data = (Path(os.environ["SystemRoot"]) / "System32" / name).read_bytes()
        at = struct.unpack_from("<I", data, 0x3C)[0] + 24 + 64
        assert pe_base.checksum(data, at) == struct.unpack_from("<I", data, at)[0]


def _zip(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def test_a_download_with_shared_base_has_the_members_it_names_marked_alone(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    plain = Download(url="https://example.invalid/one.zip", sha256="0" * 64, unpack="zip",
                     to="tools")
    marked = Download(url="https://example.invalid/two.zip", sha256="1" * 64, unpack="zip",
                      to="tools", only=("bin/a.exe",), shared_base=True)
    install._place(plain, _zip(tmp_path / "one.zip", {"bin/c.exe": _image()}), work)
    install._place(marked, _zip(tmp_path / "two.zip", {"bin/a.exe": _image(),
                                                        "bin/z.exe": _image()}), work)
    assert _flags((work / "tools" / "bin" / "a.exe").read_bytes()) == 0x8040
    assert _flags((work / "tools" / "bin" / "c.exe").read_bytes()) == 0x8000
    assert not (work / "tools" / "bin" / "z.exe").exists()


def test_shared_base_is_part_of_a_downloads_pin_only_when_set():
    plain = Download(url="https://example.invalid/x.zip", sha256="0" * 64, unpack="zip")
    assert "shared_base" not in plain.model_dump(exclude_defaults=True)
    assert Download(url="https://example.invalid/x.zip", sha256="0" * 64, unpack="zip",
                    shared_base=True).model_dump(exclude_defaults=True)["shared_base"] is True
