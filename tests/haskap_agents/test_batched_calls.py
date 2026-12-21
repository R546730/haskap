# tests/haskap_agents/test_batched_calls.py
# Purpose: Tools the model calls together (harness.haskap_agents.tools.Server): those that only read run
#   at the same time and are listed as read-only, by which its client may send them so; those that
#   change something run one at a time, in order, whatever the client does; a guide due with two calls
#   comes with one; Codex is told so for Haskap's own tools alone; and at most SEARCHES web searches run
#   at once.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from harness.haskap_agents import conversation, guides, planner, research, tools
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener


# Calls ``names`` on ``server`` together, over one connection as a client does. Returns: {id: result}.
def _together(server, names):
    with unix_client.connect(str(server.path)) as c:
        f = c.makefile("rwb")
        for k, name in enumerate(names):
            f.write(json.dumps({"jsonrpc": "2.0", "id": k, "method": "tools/call",
                                "params": {"name": name, "arguments": {}}}).encode() + b"\n")
        f.flush()
        got = [json.loads(f.readline()) for _ in names]
    return {m["id"]: m["result"] for m in got}


def _spec(name, handler):
    return tools.Spec(name, "", {"type": "object"}, handler)


def test_tools_that_read_run_at_the_same_time():
    met = threading.Barrier(3, timeout=10)
    server = tools.Server([_spec(n, lambda a: (str(met.wait() is not None), False))
                           for n in ("read_entry", "web_search", "read_page")])
    try:
        got = _together(server, ["read_entry", "web_search", "read_page"])
    finally:
        server.close()
    assert not any(r["isError"] for r in got.values()), "each waited for the other two"


def test_tools_that_change_something_run_one_at_a_time_in_order():
    now, most, order = [0], [0], []

    def act(name):
        def run(_a):
            now[0] += 1
            most[0] = max(most[0], now[0])
            time.sleep(0.01)
            order.append(name)
            now[0] -= 1
            return "ok", False
        return run

    names = [f"propose_{k}" for k in range(12)]
    server = tools.Server([_spec(n, act(n)) for n in names])
    try:
        _together(server, names)
    finally:
        server.close()
    assert most == [1] and order == names


# Every tool of Haskap's that reads is named once, exists, and is listed as read-only; no other is.
def test_only_the_tools_that_read_are_listed_so(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    op, _made = opener([[("text", "Hi.")]])
    cid = planner.start("Fix my login bug", CLAUDE, opener=op)["id"]
    specs = conversation.load(planner.Planner, cid).specs()
    assert {s.name for s in specs} >= tools.READS
    server = tools.Server(specs)
    try:
        said = {t["name"]: t.get("annotations") for t in server.listing()}
    finally:
        server.close()
    assert {n for n, a in said.items() if a == {"readOnlyHint": True}} == set(tools.READS)
    acts = ("propose", "ask_", "remember", "forget", "save", "invite", "tell_", "show_", "find_library",
            "workspace_write", "workspace_edit", "workspace_run", "workspace_delete", "workspace_give",
            "workspace_copy", "workspace_extract", "research_report")
    assert not [n for n in tools.READS if n.startswith(acts)]


def test_a_guide_due_with_two_calls_comes_with_one():
    conv = planner.Planner({"id": "x", "messages": []})
    met = threading.Barrier(2, timeout=10)
    specs = guides.attach(conv, [_spec(n, lambda a: (str(bool(met.wait() + 1)), False))
                                 for n in ("list_machines", "check_fit")])
    server = tools.Server(specs)
    try:
        got = _together(server, ["list_machines", "check_fit"])
    finally:
        server.close()
    assert sum("[Guide: machines." in r["content"][0]["text"] for r in got.values()) == 1


# (An entry's own tools, re-hosted on a plan, stay as the entry's own client calls them.)
@pytest.mark.parametrize("parallel", [True, False])
def test_codex_may_run_haskaps_own_tools_together(parallel):
    from harness.subscription import codex_runtime

    said = codex_runtime.config_args(base_url="http://x", catalog=Path("/c.json"), parallel=parallel,
                                     mcp={"command": "python3", "args": []})
    assert any(a.endswith(".supports_parallel_tool_calls=true") for a in said) is parallel


def test_only_so_many_searches_run_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "record", lambda conv, row, by="haskap": None)
    now, most, mu = [0], [0], threading.Lock()

    class Backend:
        def search(self, query, limit):
            with mu:
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(0.05)
            with mu:
                now[0] -= 1
            return type("R", (), {"hits": []})()

    threads = [threading.Thread(target=research.web_search, args=(None, f"haskap berry {k}", CLAUDE),
                                kwargs={"backend": Backend()}) for k in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert 1 < most[0] <= research.SEARCHES
