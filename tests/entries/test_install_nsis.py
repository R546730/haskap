# tests/entries/test_install_nsis.py
# Purpose: Checks a release download that is a Windows installer ("unpack: nsis": Tesseract's and
#   Ghostscript's Windows builds): it is pinned for a windows-* platform only; it is unpacked on
#   Windows alone, never run, by the pinned 7-Zip (config/toolchains.yaml seven_zip, taken out
#   of 7-Zip's own installer by its 7zr.exe) in Windows' sandbox; and its files are placed as
#   an archive's members are, its "only", "skip" and "strip" naming the paths it gives them.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

import pytest

from harness.entries import install, manifest
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError

URL = "https://github.com/example/tool/releases/download/1.0/tool-setup.exe"


def _release(plat: str, **d) -> dict:
    return {"method": "release", "program": "tool/tool.exe",
            "release": {plat: {"url": URL, "sha256": "a" * 64, "unpack": "nsis", "to": "tool",
                               **d}}}


def test_a_windows_installer_is_pinned_for_windows_alone():
    manifest.Install(**_release("windows-x64"))
    with pytest.raises(ValueError, match="windows-\\* platform only"):
        manifest.Install(**_release("linux-x64"))
    with pytest.raises(ValueError, match="no 'member'"):
        manifest.Download(url=URL, sha256="a" * 64, unpack="nsis", member="x.tar.gz")


def test_off_windows_an_installer_is_never_unpacked(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    d = manifest.Download(url=URL, sha256="a" * 64, unpack="nsis", to="tool")
    got = tmp_path / "got"
    got.write_bytes(b"MZ")
    with pytest.raises(InstallError, match="Windows only"):
        install._place(d, got, tmp_path / "work")


# Returns: The pinned 7-Zip's 7z.exe in the isolated toolchains (HASKAP_TEST_ISOLATED_TOOLCHAINS),
#   or None where it is not installed.
def _seven_zip(monkeypatch) -> Path | None:
    root = os.environ.get("HASKAP_TEST_ISOLATED_TOOLCHAINS") or ""
    if sys.platform != "win32" or not root:
        return None
    monkeypatch.setattr(toolchains, "install_root", lambda: Path(root))
    return toolchains.pinned_tool("seven_zip")


# Its files (an archive 7-Zip reads, as it reads an NSIS installer: here a zip, for 7-Zip finds
# an archive's kind by what it holds, not by its name) are unpacked in Windows' sandbox and placed by the paths they have: "skip" leaves out the installer's own plug-ins,
# "only" picks folders, and nothing is placed outside the installation.
def test_an_installer_is_unpacked_by_the_pinned_7zip_in_windows_sandbox(tmp_path, monkeypatch):
    seven = _seven_zip(monkeypatch)
    if seven is None:
        pytest.skip("needs Windows and the pinned 7-Zip (HASKAP_TEST_ISOLATED_TOOLCHAINS)")
    got = tmp_path / "setup.exe"
    with zipfile.ZipFile(got, "w") as z:
        for rel, text in {"tool.exe": "program", "lib/a.dll": "library",
                          "doc/readme.html": "doc", "$PLUGINSDIR/System.dll": "plug-in"}.items():
            z.writestr(rel, text)
    work = tmp_path / "work"
    d = manifest.Download(url=URL, sha256="a" * 64, unpack="nsis", to="tool",
                          skip=("$PLUGINSDIR", "$PLUGINSDIR/*", "doc/*"))
    install._place(d, got, work)
    placed = sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file())
    assert placed == ["tool/lib/a.dll", "tool/tool.exe"]
    assert (work / "tool" / "tool.exe").read_text(encoding="utf-8") == "program"
    # A copy, not the sandbox's own file: a program the sandbox wrote carries the low
    # integrity label, and would run at low integrity.
    import subprocess

    acl = subprocess.run(["icacls", str(work / "tool" / "tool.exe")], capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, check=True).stdout
    assert "Low Mandatory Level" not in acl
    only = manifest.Download(url=URL, sha256="a" * 64, unpack="nsis", to="libs",
                             only=("lib",), strip=1)
    install._place(only, got, work)
    assert (work / "libs" / "a.dll").read_text(encoding="utf-8") == "library"
    with pytest.raises(InstallError, match="holds none of"):
        install._place(manifest.Download(url=URL, sha256="a" * 64, unpack="nsis",
                                         only=("nothing",)), got, work)
