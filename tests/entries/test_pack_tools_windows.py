# tests/entries/test_pack_tools_windows.py
# Purpose: Checks an MCP server's program on a platform where its installation keeps it
#   elsewhere (pack.mcp platform_commands), and the brief's {install_posix}, {outputs_posix}
#   and {exe}.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from harness.entries import manifest, packs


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
