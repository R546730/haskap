# tests/subscriptions/test_codex_hosted_search.py
# Purpose: Checks that a ChatGPT plan search uses OpenAI's hosted web_search tool, the one OpenAI
#   documents for an app's Sign in with ChatGPT, on the pinned Codex: the tool is in the model's own
#   request, nothing is sent to the standalone endpoint OpenAI refuses that sign-in, and the results
#   are the links OpenAI cited, never ones only the answer's text names; that a session with an
#   allowance keeps the standalone tool its hook is asked before; and that a refusal of the way
#   Codex searched before, or of hosted search, is kept for that way alone.
# Used by: pytest (scripts/run_tests.py collects it). Nothing leaves 127.0.0.1: Codex talks to the
#   Responses stand-in.

from __future__ import annotations

import json
import urllib.request

import pytest

from harness.providers.search import helper_search, native, refusals, routes
from harness.subscription import codex_runtime
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import text

URL = "https://example.org/haskap"
pytestmark = [pytest.mark.toolchain]


# A response in which OpenAI's hosted search ran (``status``) and the answer cites ``cited``; its
# text names a link of the model's own too.
def _answer(*cited, status="completed"):
    note = [{"type": "url_citation", "start_index": 0, "end_index": 6, "title": t, "url": u}
            for t, u in cited]
    return {"items": [
        {"type": "web_search_call", "id": "ws_1", "status": status,
         "action": {"type": "search", "query": "haskap berry"}},
        {"type": "message", "role": "assistant", "id": "msg_1", "status": "completed",
         "content": [{"type": "output_text", "annotations": note,
                      "text": f"Haskap {URL} and https://made-up.example/page"}]}]}


# Runs one turn of a session granted search, its model answering ``reply``.
# Returns: The turn's result, the items reported, the requests' bodies and the AppServer.
def _turn(codex, reply, model="gpt-6-luna", **kw):  # noqa: F811
    codex["script"] = lambda body, n: reply
    a = codex_runtime.AppServer(token="standin-token", base_url=codex["api"].base_url,
                                home=codex["tmp"] / "home", workdir=codex["tmp"] / "work",
                                search=True, **kw)
    items: list = []
    a.on_item = items.append
    a.start()
    try:
        tid = a.start_thread(model=model, instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None, timeout=60)
    finally:
        a.close()
    bodies = [r["body"] for r in codex["api"].requests if r["path"].endswith("/responses")]
    return out, [i for i in items if i.get("type") == "webSearch"], bodies, a


# The tools a request offers, by type.
def _types(body) -> list[str]:
    return [t.get("type") for t in body.get("tools") or []]


@needs_codex()
@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6.2-sol", "gpt-5.5"])
def test_a_plan_search_is_openais_hosted_tool_and_its_results_are_what_it_cited(codex, model):  # noqa: F811
    out, [item], bodies, a = _turn(codex, _answer(
        ("Haskap", URL + "?utm_source=openai"), ("Haskap again", URL),
        ("Lonicera", "https://example.org/l?a=1&utm_source=openai")), model=model)
    assert out.status == "completed", out.error
    [tool] = [t for t in bodies[0]["tools"] if t.get("type") == "web_search"]
    assert tool["external_web_access"] is False and codex["search"] == []
    assert a.hosted and not a.gate
    assert item["status"] == "completed" and native.query_of(item) == "haskap berry"
    assert [(h.title, h.url) for h in native.hits_of(item)] == [
        ("Haskap", URL), ("Lonicera", "https://example.org/l?a=1")]


@needs_codex()
def test_links_only_the_answer_names_are_no_results(codex):  # noqa: F811
    _out, [item], _bodies, _a = _turn(codex, _answer())
    assert item["status"] == "completed" and native.hits_of(item) == []


@needs_codex()
def test_a_hosted_search_that_failed_is_a_failed_one(codex):  # noqa: F811
    _out, [item], _bodies, _a = _turn(codex, _answer(("Haskap", URL), status="failed"))
    assert item["status"] == "failed" and not item.get("results")


@needs_codex()
def test_a_session_with_an_allowance_keeps_the_tool_its_hook_is_asked_before(codex):  # noqa: F811
    _out, _items, bodies, a = _turn(codex, text("done"), search_cap=1)
    assert not a.hosted and a.gate and "web_search" not in _types(bodies[0])


# Settings' Check again, whole: a plan refused search the old way can be used again as it is; a
# search that goes through confirms it, with the cited links; one OpenAI denies is refused again.
@needs_codex()
def test_check_again_searches_the_documented_way_and_says_a_denial(codex):  # noqa: F811
    from harness.subscription import openai_signin
    from tests.support import team_world as tw

    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    rts = {"chatgpt": tw.route("chatgpt")}
    codex["script"] = lambda body, n: _answer(("Haskap", URL))
    got = refusals.check_again("chatgpt", rts=rts)
    assert got["ok"] and got["results"] == 1 and codex["search"] == [], got
    assert refusals.confirmed("chatgpt") and routes.route_for("chatgpt", rts).available
    codex["script"] = lambda body, n: {"status": 401, "error": {
        "message": "This ChatPass credential is not authorized for the requested operation.",
        "type": "rejected_by_hardened_oauth_boundary", "code": "hardened_oauth_rule_missing"}}
    got = refusals.check_again("chatgpt", rts=rts)
    assert not got["ok"] and got["outcome"] == "refused", got
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED


def test_a_refusal_is_kept_for_the_way_it_was_given_to(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    refusals.record("chatgpt", "http 401 Unauthorized: not authorized")
    assert refusals.current("chatgpt")["way"] == "hosted"
    # One given to Codex's standalone endpoint, which is not used now.
    path = refusals._path()
    doc = json.loads(path.read_text())
    del doc["refusals"]["chatgpt"]["way"]
    path.write_text(json.dumps(doc))
    assert refusals.current("chatgpt") is None
    refusals.record("claude-code", "http 403 Forbidden")
    assert refusals.current("claude-code")


@pytest.mark.parametrize("why, denied", [
    ("401: (type rejected_by_hardened_oauth_boundary)", True),
    ("Tool 'web_search' is not supported with this model", True),
    ("401 Unauthorized: your sign-in has expired", False),
    ("the usage limit has been reached", False), ("web_search timed out", False)])
def test_only_words_that_deny_search_itself_are_a_refusal_of_it(why, denied):
    assert helper_search._search_denied(why) is denied


def test_the_route_names_the_host_the_request_goes_to():
    hosts, why = routes.EGRESS[routes.CHATGPT]
    assert hosts == ("api.openai.com",) and "web_search" in why
