# tests/haskap_agents/test_batched_clients.py
# Purpose: What the pinned clients themselves do with tools their model calls together (harness.
#   haskap_agents.tools.READS): the real Codex, Claude Code and Kimi Code, each against a local stand-in
#   model that asks for three of Haskap's tools that read and three that change something in one reply.
#   Those that change something run one at a time, in order, on each; those that read run at the same
#   time on Codex and Claude Code (Kimi Code 2.1.1 runs every MCP tool by itself, whatever it is marked:
#   its createMcpTool gives no accesses, which counts as all of them).
# Used by: pytest (scripts/run_tests.py collects it), where the pinned clients are installed. Nothing
#   reaches a provider. (GitHub Copilot's CLI needs GitHub itself; it is not run here.)

from __future__ import annotations

import threading
import time

import pytest

from harness.haskap_agents import gateway, tools
from harness.runtime import proxy as proxy_mod
from tests.haskap_agents.test_gateway import ClaudeWorld, _Handler, needs_claude_code
from tests.support import stream_standin
from tests.support.kimi_fixture import kimi, needs_real_cli  # noqa: F401 - the fixture
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import Responses, call, text

pytestmark = [pytest.mark.toolchain]

READS = ["read_entry", "search_memory", "read_page"]
ACTS = ["propose_task", "propose_workflow", "invite_guest"]
# (Claude Code runs together the calls that read and stand next to each other, so they come first.)
TOGETHER = [*READS, *ACTS]


# Haskap's tool server with those six tools, each taking a moment, and what ran when.
class Watched:
    def __init__(self):
        self.mu, self.now, self.most, self.order = threading.Lock(), {}, {}, []
        self.server = tools.Server([tools.Spec(n, f"{n}.", {"type": "object", "properties": {
            "about": {"type": "string"}}}, self._handler(n)) for n in TOGETHER])

    def _handler(self, name: str):
        kind = "reads" if name in tools.READS else "acts"

        def run(_a) -> tuple[str, bool]:
            with self.mu:
                self.now[kind] = self.now.get(kind, 0) + 1
                self.most[kind] = max(self.most.get(kind, 0), self.now[kind])
            time.sleep(0.7 if kind == "reads" else 0.05)
            with self.mu:
                self.now[kind] -= 1
                self.order.append(name)
            return f"{name} done.", False
        return run

    # Each tool ran once; ``reads`` of the reading ones at the same time, the others one at a time in the
    #   order asked.
    def check(self, reads: int = 3) -> None:
        assert sorted(self.order) == sorted(TOGETHER), self.order
        assert self.most == {"reads": reads, "acts": 1}, (self.most, self.order)
        assert [n for n in self.order if n in ACTS] == ACTS


# Runs one turn of the client of ``route`` through Haskap's proxy, given ``upstream`` for its provider.
def _through_the_proxy(tmp_path, monkeypatch, route: str, model: str, upstream: str, key: str) -> dict:
    monkeypatch.setitem(proxy_mod.UPSTREAM, route, upstream)
    p = proxy_mod.Proxy({key: "sk-standin"}, log_path=tmp_path / "proxy" / "proxy.jsonl", run_id="batched").start()
    w = Watched()
    s = gateway.open_session(route=route, model=model, instructions="You plan.", tools_socket=w.server.path,
                             place=tmp_path / "planner-0123456789abcdef.gateway", limit=2.0, proxy=p,
                             agent="planner")
    try:
        r = s.turn(text="Plan it.", images=[], output_schema=None, timeout=120, max_requests=6)
    finally:
        s.close()
        w.server.close()
        p.stop()
    assert r["status"] == "completed", r
    w.check()
    return r


@needs_codex()
def test_codex_runs_them_so(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    ns = "mcp__haskap"
    model = Responses(lambda body, n: {"calls": [call(t, {"about": t}, namespace=ns) for t in TOGETHER]}
                      if n == 0 else text("Planned."))
    try:
        r = _through_the_proxy(tmp_path, monkeypatch, "openai", "gpt-5.6-luna", model.base_url, "OPENAI_API_KEY")
    finally:
        model.close()
    assert r["text"] == "Planned."
    # Its model is told it may ask so: in its slimmer request Codex forbids it, and GPT-6.1 Sol then
    # took 15 requests for what took 3 (seen live).
    sent = [x["body"] for x in model.requests if x["method"] == "POST"]
    assert sent and all(b["parallel_tool_calls"] is True for b in sent)


# The Anthropic stand-in, asking for the tools together and then answering.
class _Anthropic(stream_standin.StreamStandin):
    def __init__(self):
        super().__init__()
        self.RequestHandlerClass = _Handler

    def anthropic(self, body):
        whole = super().anthropic(body)[1]
        asked = any(isinstance(b, dict) and b.get("type") == "tool_result" for m in body.get("messages") or []
                    if isinstance(m.get("content"), list) for b in m["content"])
        whole.update(content=[{"type": "text", "text": "Planned."}], stop_reason="end_turn")
        if not asked and body.get("tools"):
            whole.update(stop_reason="tool_use", content=[
                {"type": "tool_use", "id": f"toolu_{t}", "name": f"mcp__haskap__{t}", "input": {"about": t}}
                for t in TOGETHER])
        return stream_standin.anthropic_events(whole, fragment=self.fragment), whole


@needs_claude_code()
def test_claude_code_runs_them_so(tmp_path, monkeypatch):
    world = ClaudeWorld(tmp_path / "claude-world")
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    srv = _Anthropic()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _through_the_proxy(tmp_path, monkeypatch, "anthropic", "claude-haiku-5-5", srv.base, "ANTHROPIC_API_KEY")
    finally:
        srv.shutdown()
        srv.server_close()
        world.close()


@needs_real_cli()
def test_kimi_code_runs_them_so(kimi):  # noqa: F811 - the fixture
    from harness.subscription import broker

    kimi.real()
    kimi.sign_in()
    kimi.world.script = lambda body, n: {"tools": [
        {"tool": f"mcp__haskap__{t}", "args": {"about": t}} for t in TOGETHER]} if n == 1 else {"text": "Planned."}
    w = Watched()
    s, _opened = broker.session(provider="kimi-code-signin", model="kimi-code/kimi-for-coding",
                                instructions="You plan.", tools_socket=w.server.path)
    try:
        r = s.turn(text="Plan it.", images=[], output_schema=None, timeout=120)
    finally:
        s.close()
        w.server.close()
    assert r["status"] == "completed", r
    w.check(reads=1)
