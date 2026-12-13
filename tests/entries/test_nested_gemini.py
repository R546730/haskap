# tests/entries/test_nested_gemini.py
# Purpose: Checks the `gemini` a skill pack's scripts start (pack.clients gemini-cli:
#   adapters/_shared/injail/nested_gemini.py, given by the broker): only a headless prompt's
#   arguments are taken; it starts the pinned Gemini CLI with a user folder of its own holding
#   Haskap's settings alone (telemetry and its own web tools off, every shell command checked by
#   Haskap's hook), on the pack's gemini tool route, never nested twice; and the broker gives it
#   only where the gemini-cli entry is installed, and a pack names it only with a gemini route.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared.injail import nested_gemini
from harness.entries import broker, install, manifest, registry

WRAPPER = Path(nested_gemini.__file__)


def test_only_a_headless_prompts_arguments_are_taken():
    assert nested_gemini.args_of(["-p", "hi", "--output-format", "stream-json", "--yolo",
                                  "--model=gemini-x"]) == (
        ["-p", "hi", "--output-format", "stream-json", "--yolo", "--model", "gemini-x"], "")
    for bad in (["--sandbox"], ["--approval-mode", "plan"], ["-p"], ["--extensions", "x"]):
        assert nested_gemini.args_of(bad)[1], bad


def _run(tmp_path, env_extra, *argv):
    node = tmp_path / "node"
    node.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$TMPDIR/argv\"; env > \"$TMPDIR/env\"\n")
    node.chmod(0o755)
    cli = tmp_path / "gemini.js"
    cli.write_text("")
    env = {"PATH": os.environ["PATH"], "TMPDIR": str(tmp_path),
           "HASKAP_NESTED_GEMINI_NODE": str(node), "HASKAP_NESTED_GEMINI_CLI": str(cli),
           "HASKAP_NESTED_GEMINI_ROUTE": json.dumps(["G_BASE", "G_KEY"]),
           "G_BASE": "http://127.0.0.1:9/gemini", "G_KEY": "grant", **env_extra}
    return subprocess.run([sys.executable, str(WRAPPER), *argv], env=env, capture_output=True,
                          text=True, check=False)


def test_it_starts_the_pinned_cli_under_haskaps_settings_on_the_route(tmp_path):
    got = _run(tmp_path, {}, "-p", "review this", "--yolo")
    assert got.returncode == 0, got.stderr
    assert (tmp_path / "argv").read_text().split("\n")[:4] == [
        str(tmp_path / "gemini.js"), "-p", "review this", "--yolo"]
    env = dict(line.split("=", 1) for line in (tmp_path / "env").read_text().splitlines()
               if "=" in line)
    assert env["GOOGLE_GEMINI_BASE_URL"] == "http://127.0.0.1:9/gemini"
    assert env["GEMINI_API_KEY"] == "grant" and env["HASKAP_NESTED_DEPTH"] == "1"
    assert env["GEMINI_TELEMETRY_ENABLED"] == "false" and "G_KEY" not in env
    settings = json.loads((Path(env["GEMINI_CLI_HOME"]) / ".gemini" / "settings.json")
                          .read_text())
    assert settings["telemetry"]["enabled"] is False
    assert settings["tools"]["exclude"] == ["google_web_search", "web_fetch"]
    (hook,) = settings["hooks"]["BeforeTool"][0]["hooks"]
    assert "pretooluse_hook" in hook["command"]
    nested = _run(tmp_path, {"HASKAP_NESTED_DEPTH": "1"}, "-p", "x")
    assert nested.returncode == 2 and "may not start another" in nested.stderr
    no_grant = _run(tmp_path, {"G_KEY": ""}, "-p", "x")
    assert no_grant.returncode == 2 and "no grant" in no_grant.stderr


def test_a_pack_names_it_with_a_gemini_route_and_the_broker_gives_it_where_installed(
        tmp_path, monkeypatch):
    base = {"hosts": ["claude-code"], "skills": [{"name": "a", "path": "a"}],
            "clients": ["gemini-cli"]}
    with pytest.raises(ValueError, match="gemini tool route"):
        manifest.Pack(**base)
    route = {"provider": "gemini", "base_url_env": "GOOGLE_GEMINI_BASE_URL",
             "key_env": "GEMINI_API_KEY"}
    p = manifest.Pack(**base, tool_routes=[route])
    pack = SimpleNamespace(manifest=SimpleNamespace(name="Pack", pack=p))
    monkeypatch.setattr(install, "installed", lambda e: None)
    assert broker._gemini_client_mounts(pack) == ([], {})
    from adapters.gemini_cli_adapter.runner import CLI, NODE

    root = tmp_path / "gemini"
    for f in (NODE, CLI):
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("")
    monkeypatch.setattr(install, "installed", lambda e: root)
    monkeypatch.setattr(registry, "get", lambda i, base=None: SimpleNamespace(id=i))
    mounts, env = broker._gemini_client_mounts(pack)
    assert ("--ro-bind", str(root.resolve()), str(root.resolve())) in mounts
    assert mounts[-1][0] == "--symlink" and mounts[-1][2].endswith("/gemini")
    assert mounts[-1][1].endswith("nested_gemini.py")
    assert json.loads(env["HASKAP_NESTED_GEMINI_ROUTE"]) == ["GOOGLE_GEMINI_BASE_URL",
                                                              "GEMINI_API_KEY"]
