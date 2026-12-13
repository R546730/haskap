# tests/entries/test_pack_tools_windows.py
# Purpose: Checks how a skill pack's tools are run by name on Windows (packs.windows_shim): a
#   script tool is started on the pack's own interpreter by a batch file of its own, a program
#   named otherwise than its file is started by its own name, a program Windows starts itself
#   is left as it is; an MCP server's program on a platform where its installation keeps it
#   elsewhere (pack.mcp platform_commands); and the brief's {install_posix}, {outputs_posix}
#   and {exe}.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import manifest, packs


def _pack(python: str = ""):
    return SimpleNamespace(pack=SimpleNamespace(python=python))


def _file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# Returns: The batch file that starts ``program`` with ``args``: by its file name, its folder
#   first on PATH (cmd.exe in Windows' sandbox starts no program named by its full path).
def _shim(program: Path, args: str) -> bytes:
    return (f'@echo off\r\nsetlocal\r\nset "PATH={program.parent};%PATH%"\r\n'
            f'"{program.name}"{args}\r\n').encode()


def test_a_node_script_is_started_on_the_packs_node_by_a_batch_file_of_its_own(tmp_path):
    node = _file(tmp_path / "node" / "node.exe", "MZ")
    for rel, first in (("node_modules/@slidev/cli/bin/slidev.mjs", "// no line\n"),
                       ("node_modules/typescript/bin/tsc", "#!/usr/bin/env node\n")):
        real = _file(tmp_path / rel, first + "run()\n")
        name = Path(rel).name.split(".")[0]
        got = packs.windows_shim(tmp_path, name, real, _pack(), {"node": node})
        assert got == tmp_path / packs.WINDOWS_SHIMS / f"{name}.cmd"
        assert got.read_bytes() == _shim(node, f' "{real}" %*')
    # Written again only when it changed: the same file stays.
    before = got.stat().st_mtime_ns
    assert packs.windows_shim(tmp_path, "tsc", real, _pack(), {"node": node}) == got
    assert got.stat().st_mtime_ns == before


def test_a_program_named_otherwise_is_started_by_its_own_name_and_others_are_left(tmp_path):
    chrome = _file(tmp_path / "browser" / "chrome-headless-shell.exe", "MZ")
    got = packs.windows_shim(tmp_path, "chromium", chrome, _pack(), {})
    assert got.read_bytes() == _shim(chrome, " %*")
    node = _file(tmp_path / "node" / "node.exe", "MZ")
    assert packs.windows_shim(tmp_path, "node", node, _pack(), {"node": node}) == node
    bat = _file(tmp_path / "sdk" / "bin" / "sdkmanager.bat", "@echo off\r\n")
    assert packs.windows_shim(tmp_path, "sdkmanager", bat, _pack(), {}) == bat


# The real jail: cmd.exe in an AppContainer starts a tool by its batch file, which starts its
# program by name (Haskap's own Python, which every AppContainer may read, as `pyalias`).
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own batch files")
def test_a_jailed_command_starts_a_tool_by_its_batch_file(tmp_path):
    from harness.runtime import confine

    real = Path(sys.base_prefix) / "python.exe"
    root = tmp_path / "pack"
    root.mkdir()
    shim = packs.windows_shim(root, "pyalias", real, _pack(), {})
    assert shim.suffix == ".cmd"
    env = {"PATH": str(shim.parent), "SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    cmd = os.path.join(env["SystemRoot"], "System32", "cmd.exe")
    argv = confine.command([cmd, "/d", "/c", "pyalias -I -c print(6*7)"], [tmp_path],
                           readable=[root])
    r = subprocess.run(argv, capture_output=True, text=True, timeout=1800, check=False, env=env,
                       stdin=subprocess.DEVNULL)
    assert (r.returncode, r.stdout.strip()) == (0, "42"), r


def test_a_script_of_no_interpreter_it_has_is_left_as_it_is(tmp_path):
    # A Node script with no node.exe among its tools, and a shell script.
    js = _file(tmp_path / "cli.js", "run()\n")
    assert packs.windows_shim(tmp_path, "cli", js, _pack(), {}) == js
    sh = _file(tmp_path / "bin" / "tool", "#!/bin/sh\necho hi\n")
    node = _file(tmp_path / "node.exe", "MZ")
    assert packs.windows_shim(tmp_path, "tool", sh, _pack(), {"node": node}) == sh
    assert not (tmp_path / packs.WINDOWS_SHIMS).exists()


def test_a_python_script_runs_on_the_packs_own_environment(tmp_path):
    from harness.entries import install

    py = install.venv_python(tmp_path / "venv")
    _file(py, "MZ")
    real = _file(tmp_path / "venv" / "tool.py", "#!/usr/bin/env python3\nprint(1)\n")
    got = packs.windows_shim(tmp_path, "tool", real, _pack("venv"), {})
    assert got.read_bytes() == _shim(py, f' "{real}" %*')


def test_an_mcp_servers_program_may_be_elsewhere_on_one_platform():
    server = manifest.PackMcp(command="node/bin/node", tools=("t",),
                              platform_commands={"windows-x64": "node/node.exe"})
    assert server.platform_commands == {"windows-x64": "node/node.exe"}
    with pytest.raises(ValueError, match="not a platform"):
        manifest.PackMcp(command="node/bin/node", tools=("t",),
                         platform_commands={"windows": "node/node.exe"})
    with pytest.raises(ValueError):
        manifest.PackMcp(command="node/bin/node", tools=("t",),
                         platform_commands={"windows-x64": "../node.exe"})


def test_a_brief_names_the_installation_with_slashes_and_the_programs_suffix(tmp_path,
                                                                            monkeypatch):
    from harness.entries import install

    (tmp_path / "brief.md").write_text(
        "<!-- for maintainers -->\nallow: ['{install_posix}/node_modules']\n"
        "run {install}/browser/chrome{exe} --out '{outputs_posix}' in {outputs}\n",
        encoding="utf-8")
    pack = SimpleNamespace(manifest=SimpleNamespace(pack=SimpleNamespace(brief="brief.md")),
                           adapter_dir=tmp_path, source_dir=tmp_path / "src", id="p")
    root = tmp_path / "install"
    monkeypatch.setattr(packs, "tools", lambda pack: (root, ()))
    monkeypatch.setattr(install, "requirements", lambda pack: [])
    out = tmp_path / "out"
    text = packs.brief(pack, out)
    exe = ".exe" if sys.platform == "win32" else ""
    assert text == (f"allow: ['{root.as_posix()}/node_modules']\n"
                    f"run {root}/browser/chrome{exe} --out '{out.as_posix()}' in {out}\n")
