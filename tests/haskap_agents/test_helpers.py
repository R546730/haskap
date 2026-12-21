# tests/haskap_agents/test_helpers.py
# Purpose: Checks the helpers an agent of a conversation asks, and its own web search (harness.
#   haskap_agents.helpers), offline: several perspectives at once, each a session of its own that
#   sees the task and its question and reports to the agent that asked; what each did kept on the
#   agent's step, live while it runs; one level, few at a time and few times a turn; a source no
#   search returned never kept; one that fails said and the others used; Stop ending them; a saved
#   agent without Web access searching nowhere, nor its helpers; Haskap's own; and nothing of it
#   while the Experiments are off.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: the sessions are
#   tests.haskap_agents' fake host sessions, their tools called over the real MCP socket.

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from harness import experiments
from harness.haskap_agents import activity, groupchat, helpers, planner, researcher
from tests.haskap_agents.test_haskap_agents import (
    CHATGPT,
    CLAUDE,
    TASK,
    FakeSession,
    opener,
)

VERDICT = ("call", "give_verdict", {"verdict": "concerns", "summary": "Contrast is too low."})
ASK = {"helpers": [
    {"perspective": "accessibility specialist", "question": "Is the contrast enough?",
     "decides": "whether to object"},
    {"perspective": "first-time user", "question": "Is the login button easy to find?"}]}


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(groupchat, "reply_to_guests", lambda cid, names, **kw: None)

    def search(conv, query, connection, *, backend=None, limit=6, by=researcher.ID):
        hits = [{"title": "WCAG", "url": "https://w3.org/wcag", "snippet": "4.5:1", "date": "",
                 "site": "w3.org"}]
        researcher.record(conv, {"kind": "search", "query": query, "agent": by,
                                 "status": "searched", "results": hits})
        return hits

    monkeypatch.setattr(researcher, "web_search", search)


# Returns: (conversation id, opener, the sessions made by who they are: "haskap", "critic", or a
#   helper's perspective): a conversation with a plan and the Critic in it, whose turn is
#   ``critic`` and whose helpers' turns are ``by`` ({perspective: turn}).
def _world(tmp_path, critic, by, *, haskap=None):
    made: dict[str, FakeSession] = {}
    mu = threading.Lock()

    def open_(**kw):
        told = kw["instructions"]
        who = next((p for p in by if f"from one perspective: {p}." in told), None) or (
            "haskap" if told.startswith("# Haskap") or "# Haskap\n" in told else "critic")
        turns = {"haskap": haskap or [[("call", "propose_task", TASK), ("text", "Proposed.")]],
                 "critic": [critic]}.get(who) or [by[who]]
        s = FakeSession(turns, kw)
        with mu:
            made[who] = s
        return s, {}

    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=open_)
    if haskap is None:
        groupchat.invite(v["id"], "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    return v["id"], open_, made


# Returns: The ask_helpers steps of the conversation's turns.
def _asked(tmp_path, cid):
    return [a for t in activity.view(cid, tmp_path)["turns"] for a in t["actions"]
            if a["tool"] == "ask_helpers"]


def _report(finding, **more):
    return ("call", "report", {"finding": finding, "limits": "Not measured.", **more})


def test_an_agent_asks_two_perspectives_and_gets_both_findings(tmp_path):
    cid, op, made = _world(tmp_path, [("names",), ("call", "ask_helpers", ASK), VERDICT,
                                      ("text", "I used the specialist's finding.")], {
        "accessibility specialist": [
            ("names",), ("call", "web_search", {"query": "contrast ratio"}),
            _report("It needs 4.5:1.", evidence=["WCAG says 4.5:1"],
                    sources=[{"title": "WCAG", "url": "https://w3.org/wcag"},
                             {"title": "Made up", "url": "https://nowhere.example/x"}]),
            ("text", "Done.")],
        "first-time user": [_report("It is below the fold."), ("text", "Done.")]})
    groupchat.mention(cid, "@critic what do you think?", root=tmp_path, opener=op)
    critic = made["critic"]
    assert {"web_search", "read_page", "ask_helpers"} <= set(critic.listed)
    assert "ask_helpers" in critic.kw["instructions"]
    # What came back: both findings, with the source a search returned, and the other named as not.
    text = critic.results[0]["content"][0]["text"]
    assert critic.results[0]["isError"] is False and "evidence to weigh" in text
    got = json.loads(text.split("\n", 1)[1])
    assert [g["perspective"] for g in got] == ["accessibility specialist", "first-time user"]
    assert got[0]["finding"] == "It needs 4.5:1." and got[0]["uncertain"] == "Not measured."
    assert got[0]["sources"] == [{"title": "WCAG", "url": "https://w3.org/wcag"}]
    assert got[0]["links_no_search_returned"] == ["https://nowhere.example/x"]
    # Each a session of its own, on the agent's model, with the task and its question alone; it
    # reports and searches, and asks no helper of its own.
    h = made["accessibility specialist"]
    assert h.kw["model"] == critic.kw["model"] and h.closed
    assert "report" in h.listed and "web_search" in h.listed
    assert not {"ask_helpers", "give_verdict", "ask_you", "propose_task"} & set(h.listed)
    assert "Is the contrast enough?" in h.texts[0] and "whether to object" in h.texts[0]
    assert "login button" not in h.texts[0]
    # Kept on the Critic's step, for the page.
    (step,) = _asked(tmp_path, cid)
    assert step["who"] == "critic" and step["state"] == "done" and step["target"] == "2 helpers"
    rows = step["helpers"]
    assert [r["state"] for r in rows] == ["done", "done"]
    assert [(s["tool"], s["state"]) for s in rows[0]["steps"]] == [("web_search", "done"),
                                                                    ("report", "done")]
    assert rows[0]["steps"][0]["target"] == "“contrast ratio”"
    assert rows[0]["sources"][0]["site"] == "w3.org" and rows[0]["t1"] >= rows[0]["t0"]
    # Its search is on the conversation's research record as its own.
    conv = groupchat._load_conv(planner.Planner, cid, tmp_path)
    assert [r["agent"] for r in researcher.searches(conv)] == ["critic/helper"]


def test_one_that_fails_is_said_and_the_other_is_used(tmp_path):
    cid, op, made = _world(tmp_path, [("call", "ask_helpers", ASK), VERDICT, ("text", "So.")], {
        "accessibility specialist": [("fail", "the plan is at its limit")],
        # (One that wrote its answer instead of calling report.)
        "first-time user": [("text", "I could not find it.")]})
    groupchat.mention(cid, "@critic?", root=tmp_path, opener=op)
    got = json.loads(made["critic"].results[0]["content"][0]["text"].split("\n", 1)[1])
    assert got[0]["no_answer"] == "the plan is at its limit"
    assert got[1]["finding"] == "I could not find it."
    assert [r["state"] for r in _asked(tmp_path, cid)[0]["helpers"]] == ["failed", "done"]


def test_when_none_answers_the_agent_is_told_so(tmp_path):
    by = {p["perspective"]: [("fail", "no")] for p in ASK["helpers"]}
    cid, op, made = _world(tmp_path, [("call", "ask_helpers", ASK), VERDICT, ("text", "So.")], by)
    groupchat.mention(cid, "@critic?", root=tmp_path, opener=op)
    r = made["critic"].results[0]
    assert r["isError"] and "None of your helpers answered" in r["content"][0]["text"]


def test_few_at_once_and_few_times_a_turn(tmp_path):
    one = {"helpers": ASK["helpers"][:1]}
    many = {"helpers": ASK["helpers"] * 3}
    cid, op, made = _world(tmp_path, [
        ("call", "ask_helpers", many), ("call", "ask_helpers", {"helpers": [{"perspective": "x"}]}),
        *[("call", "ask_helpers", one)] * (helpers.CALLS + 1), VERDICT, ("text", "So.")],
        {"accessibility specialist": [_report("Yes."), ("text", "")]})
    groupchat.mention(cid, "@critic?", root=tmp_path, opener=op)
    got = [(r["isError"], r["content"][0]["text"]) for r in made["critic"].results]
    assert got[0] == (True, f"Ask one to {helpers.MOST} helpers at once.")
    assert got[1] == (True, "Each helper needs a perspective and one question.")
    assert [e for e, _ in got[2:]][:-2] == [False] * helpers.CALLS
    assert got[2 + helpers.CALLS][0] and "in this turn" in got[2 + helpers.CALLS][1]


def test_they_show_while_they_run_and_stop_with_the_agent(tmp_path):
    by = {p["perspective"]: [("call", "web_search", {"query": "x"}), ("wait",)]
          for p in ASK["helpers"]}
    cid, op, made = _world(tmp_path, [("call", "ask_helpers", ASK), ("wait",)], by)
    t = threading.Thread(target=groupchat.mention, args=(cid, "@critic?"),
                         kwargs={"root": tmp_path, "opener": op})
    t.start()

    def running():
        rows = [a for a in (activity.running(cid) or {}).get("actions", []) if a.get("helpers")]
        return rows and all(h["state"] == "running" and h["steps"]
                            and h["steps"][0]["state"] == "done" for h in rows[0]["helpers"])

    end = time.monotonic() + 10
    while not running():
        assert time.monotonic() < end
        time.sleep(0.01)
    assert "helpers" not in activity.running(cid, brief=True)["actions"][0]
    from harness.haskap_agents import floor

    floor.of(cid).stop("critic")
    t.join(10)
    assert not t.is_alive()
    assert [h["state"] for h in _asked(tmp_path, cid)[0]["helpers"]] == ["stopped", "stopped"]
    assert all(made[p].closed for p in by)


def test_haskap_asks_them_itself(tmp_path):
    cid, _op, made = _world(tmp_path, [], {
        "accessibility specialist": [_report("4.5:1."), ("text", "")],
        "first-time user": [_report("Hard to find."), ("text", "")]},
        haskap=[[("call", "ask_helpers", ASK), ("text", "Both looked.")]])
    assert "ask_helpers" in made["haskap"].kw["instructions"]
    assert "Hard to find." in made["haskap"].results[0]["content"][0]["text"]
    assert _asked(tmp_path, cid)[0]["who"] == "haskap"


def test_a_saved_agent_searches_only_with_web_access(tmp_path):
    op, _made = opener([[("text", "Hi")]])
    v = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    conv = groupchat._load_conv(planner.Planner, v["id"], tmp_path)
    with_web = SimpleNamespace(capabilities=("read_files", "web_access"))
    without = SimpleNamespace(capabilities=("read_files",))
    assert helpers.may_search(with_web) and not helpers.may_search(without)
    assert [s.name for s in helpers.specs(conv, "a", "A", CLAUDE, web=False)] == ["ask_helpers"]
    assert "web_search" not in helpers.guide(web=False)


# Off: no agent has them, or is told of them.
@pytest.mark.experiments_off
def test_nothing_of_it_while_the_experiments_are_off(tmp_path, monkeypatch):
    monkeypatch.setattr(experiments, "on", lambda: False)
    cid, op, made = _world(tmp_path, [("names",), VERDICT, ("text", "So.")], {"x": []})
    groupchat.mention(cid, "@critic?", root=tmp_path, opener=op)
    for who in ("critic", "haskap"):
        assert not {"web_search", "read_page", "ask_helpers"} & set(
            made[who].listed if who == "critic" else [])
        assert "ask_helpers" not in made[who].kw["instructions"]
