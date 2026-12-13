# Throwaway probe (not committed): does Copilot's shell tool start a command in the jail when
# no hook stands in front of it?
import json
from pathlib import Path

from adapters.copilot_cli_adapter import runner
from tests.entries import test_copilot_cli_adapter as t


def test_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SHELL_TOOLS", ("NoSuchToolForProbe",))
    (tmp_path / "ws").mkdir()
    outcome, _seen = t.scenario(tmp_path)
    print("OUTCOME", outcome.status, outcome.detail[:300])
    print("FILES", sorted(p.name for p in (tmp_path / "ws").iterdir()))
    for log in (tmp_path / "scratch").rglob("process-*.log"):
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if "ERROR" in line or "MCP server connection" in line or "spawn" in line:
                print("LOG", line[:300])
    ev = tmp_path / "scratch" / "copilot-events.jsonl"
    for line in ev.read_text(encoding="utf-8").splitlines() if ev.exists() else []:
        d = json.loads(line)
        if d.get("type") == "tool.execution_complete":
            print("TOOL", json.dumps(d.get("data"))[:400])
