# tests/subscriptions/test_copilot_search.py
# Purpose: Checks web search on a GitHub Copilot plan: a session granted it is given GitHub's own
#   web_search and nothing else of GitHub's server, one not granted it nothing; its results are the
#   pages the CLI reports it found, never a link only the answer beside them names; a search past an
#   allowance ends the turn; a failed one, and an account whose policy keeps GitHub's server off, are
#   refusals; the helper searches on the model that uses the least of the plan; and Settings' Check
#   again, whole, confirms the plan's search.
# Used by: pytest (scripts/run_tests.py collects it). The Copilot CLI is the stand-in, which answers
#   as the pinned 1.0.119 did against a local GitHub (2026-12-15); nothing leaves this computer.

from __future__ import annotations

import pytest

from harness.entries import search_service
from harness.providers.search import native, refusals, routes
from harness.subscription import copilot_runtime, copilot_signin, search_cap
from tests.support import team_world as tw
from tests.support.copilot_fixture import copilot  # noqa: F401

URL = "https://en.wikipedia.org/wiki/Haskap"


# Runs one turn of ``text`` in a Copilot session.
# Returns: The turn's result, the items reported and the arguments and agent the CLI was given.
def _turn(copilot, text: str, **kw):  # noqa: F811
    rt = copilot_runtime.CopilotRuntime(instructions="R", **kw)
    items: list = []
    rt.on_item = items.append
    rt.start()
    try:
        sid = rt.start_thread(model="gpt-5.1", instructions="R")["id"]
        out = rt.run_turn(sid, [{"type": "text", "text": text}], output_schema=None, timeout=60)
        [given] = copilot.turns(sid)
    finally:
        rt.close()
    return out, [i for i in items if i.get("type") == "webSearch"], given


def test_a_granted_search_reports_the_pages_github_found(copilot):  # noqa: F811
    copilot.sign_in()
    out, [item], given = _turn(copilot, "WEB haskap berry", search=True)
    assert out.status == "completed", out.error
    assert item["status"] == "completed" and native.query_of(item) == "haskap berry"
    assert [(h.title, h.url, h.snippet) for h in native.hits_of(item)] == [
        ("Haskap - Wikipedia", URL, "Haskap is a berry")]
    args = given["args"]
    assert args[args.index("--add-github-mcp-tool") + 1] == "web_search"
    assert args[args.index("--disable-mcp-server") + 1] == "githubiq"
    assert "github-mcp-server(web_search)" in args and "--disable-builtin-mcps" not in args
    assert 'tools: ["github-mcp-server/web_search"]' in given["agent"]


def test_a_session_not_granted_search_has_none_of_github_s_server(copilot):  # noqa: F811
    copilot.sign_in()
    out, items, given = _turn(copilot, "WEB haskap berry")
    assert out.status == "completed" and items == []
    assert "--disable-builtin-mcps" in given["args"] and "web_search" not in str(given)[:2000].replace(
        "WEB haskap berry", "")


def test_a_search_past_the_allowance_ends_the_turn_with_no_results(copilot):  # noqa: F811
    copilot.sign_in()
    out, items, _given = _turn(copilot, "WEB one\nWEB two", search=True, search_cap=1)
    assert [i["status"] for i in items] == ["completed", "failed"] and search_cap.is_limit(items[1])
    assert out.status == "failed" and out.error["code"] == search_cap.CODE


@pytest.mark.parametrize("switch, says", [("search-fails", "403 Forbidden"),
                                          ("no-github-mcp", "disabled by your organization")])
def test_a_search_github_refuses_is_kept_as_a_refusal(copilot, switch, says):  # noqa: F811
    copilot.sign_in()
    copilot.switch(switch)
    _out, [item], _given = _turn(copilot, "WEB haskap berry", search=True)
    assert item["status"] == "failed" and says in item["error"]["message"]
    assert refusals.kind_of(item["error"]["message"]) == "refused"


def test_check_again_confirms_the_plan_s_search_on_its_cheapest_model(copilot):  # noqa: F811
    tools = {"capabilities": {"supports": {"toolCalls": True}}}
    copilot.world(models=[
        {"id": "big", "name": "Big", "billing": {"multiplier": 3}, **tools},
        {"id": "no-tools", "name": "No tools", "billing": {"multiplier": 0},
         "capabilities": {"supports": {"toolCalls": False}}},
        {"id": "small", "name": "Small", "billing": {"multiplier": 0.33}, **tools}])
    assert routes.helper_model("copilot") == ""          # before it is signed in
    copilot.sign_in()
    assert copilot_signin.account() and routes.helper_model("copilot") == "copilot/small"
    rts = {"copilot": tw.route("copilot")}
    got = refusals.check_again("copilot", rts=rts)
    assert got["ok"] and got["results"] == 1, got
    assert refusals.confirmed("copilot")
    copilot.switch("no-github-mcp")
    got = refusals.check_again("copilot", rts=rts)
    assert not got["ok"] and got["outcome"] == "refused", got
    assert routes.route_for("copilot", rts).status == routes.REFUSED
    assert refusals.who("copilot") == "GitHub"


def test_a_run_on_copilot_searches_on_its_own_plan_and_another_plan_before_it(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch, connected=("copilot", "claude-code"))
    assert search_service.route_for("copilot", rts)[0].connection == "copilot"
    assert search_service.route_for("local", rts)[0].connection == "claude-code"
    only = tw.routes(monkeypatch, connected=("copilot",))
    assert search_service.route_for("local", only)[0].connection == "copilot"
