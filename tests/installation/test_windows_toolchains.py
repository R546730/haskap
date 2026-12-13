# tests/installation/test_windows_toolchains.py
# Purpose: The pinned toolchains on Windows: a zip archive (Node's and uv's) is unpacked only when
#   every member lands inside its folder and none is a link; Node is found where its Windows
#   archive puts it (node.exe at the top of node-v<version>-win-x64); npm runs through node.exe
#   and npm's own entry point, never npm.cmd; every Windows pin in config/toolchains.yaml
#   names its program; and on Windows a toolchain moved into place from its staging folder
#   inherits the toolchains folder's access list (toolchain_install._inherit).
# Used by: pytest (scripts/run_tests.py collects it). Runs on any platform.

from __future__ import annotations

import stat
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

from harness.runtime import toolchain_install, toolchains


def _zip(path: Path, members: dict[str, bytes], link: str = "") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
    return path


def test_a_zip_unpacks_inside_its_folder(tmp_path):
    archive = _zip(tmp_path / "ok.zip", {"node-v1-win-x64/node.exe": b"MZ", "a/b/c.txt": b"x"})
    into = tmp_path / "out"
    into.mkdir()
    toolchain_install._unzip(archive, into)
    assert (into / "node-v1-win-x64" / "node.exe").read_bytes() == b"MZ"
    assert (into / "a" / "b" / "c.txt").is_file()


@pytest.mark.parametrize("name", ["../evil.txt", "a/../../evil.txt", "/abs.txt", "C:/drive.txt",
                                  "..\\evil.txt"])
def test_a_member_that_would_land_outside_is_refused_before_anything_is_written(tmp_path, name):
    archive = _zip(tmp_path / "bad.zip", {"fine.txt": b"x", name: b"y"})
    into = tmp_path / "out"
    into.mkdir()
    with pytest.raises(toolchain_install.InstallError, match="outside its folder"):
        toolchain_install._unzip(archive, into)
    assert list(into.iterdir()) == []
    assert not (tmp_path / "evil.txt").exists()


def test_a_link_in_a_zip_is_refused(tmp_path):
    archive = _zip(tmp_path / "link.zip", {"fine.txt": b"x"}, link="passwd")
    into = tmp_path / "out"
    into.mkdir()
    with pytest.raises(toolchain_install.InstallError, match="is a link"):
        toolchain_install._unzip(archive, into)


def test_npm_never_runs_through_a_batch_file(monkeypatch, tmp_path):
    monkeypatch.setattr(toolchains.sys, "platform", "win32")
    argv = toolchains.npm_argv(tmp_path)
    assert argv == [str(tmp_path / "node.exe"),
                    str(tmp_path / "node_modules" / "npm" / "bin" / "npm-cli.js")]
    assert not any(a.lower().endswith((".cmd", ".bat")) for a in argv)
    monkeypatch.setattr(toolchains.sys, "platform", "linux")
    assert toolchains.npm_argv(tmp_path) == [str(tmp_path / "npm")]


def test_node_is_named_as_its_windows_archive_names_it(monkeypatch):
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "win32-x64")
    assert toolchains._node_name({"version": "26.13.1"}) == "node-v26.13.1-win-x64"
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "linux-x64")
    assert toolchains._node_name({"version": "26.13.1"}) == "node-v26.13.1-linux-x64"


@pytest.mark.parametrize("tag", ["win32-x64", "win32-arm64"])
def test_every_windows_pin_names_its_program_or_says_why_not(tag):
    import yaml

    doc = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "toolchains.yaml")
                         .read_text(encoding="utf-8"))
    for key in ("node", "uv", "codex", "claude_code", "copilot"):
        got = toolchains.resolve(doc[key], tag)
        if got.get("unavailable"):
            continue
        assert got["url"].endswith((".zip", ".tgz")), key
        assert len(got["sha256"]) == 64, key
        if key != "node":
            assert str(got["binary"]).endswith(".exe"), key


# On Windows: a toolchain unpacked in a staging folder that Python's TemporaryDirectory keeps to
# this user alone (its access list inheriting nothing) and renamed into place inherits the
# toolchains folder's list, with everything in it, so a jail's grant there reaches its program.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_on_windows_a_toolchain_moved_into_place_inherits_its_folders_access(tmp_path):
    from harness.runtime import windows_sandbox

    tools = tmp_path / "toolchains"
    tools.mkdir()
    windows_sandbox.grant(str(tools), windows_sandbox.ALL_APP_PACKAGES, "read")
    with tempfile.TemporaryDirectory(dir=tools) as tmp:
        home = Path(tmp) / "home"
        (home / "bin").mkdir(parents=True)
        (home / "bin" / "pwsh.exe").write_bytes(b"p")
        assert windows_sandbox.dacl_sddl(tmp).startswith("D:P")
        dest = tools / "pwsh-x"
        home.rename(dest)
        toolchain_install._inherit(dest)
    for f in (dest, dest / "bin", dest / "bin" / "pwsh.exe"):
        assert not windows_sandbox.dacl_sddl(str(f)).startswith("D:P")
        assert windows_sandbox.readable_by_every_container(str(f)), \
            windows_sandbox.dacl_sddl(str(f))
