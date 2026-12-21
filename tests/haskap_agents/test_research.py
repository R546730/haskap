# tests/haskap_agents/test_research.py
# Purpose: Checks how a conversation's agents research (harness.haskap_agents.research) offline,
#   with fake host sessions calling their tools over the real MCP socket and a stand-in for a
#   report's run (GPT Researcher): every search and page read is recorded as its agent's, a
#   credential never leaves; any agent has a cited report made, its card in the chat by its name,
#   taking the report when its run ends with only the links its searches returned as sources; one
#   at a time; one that fails or cites nothing says so; Haskap is given a report once; a report is
#   shown on a call's stage and pointed at by source:N; and its run is a host run of the entry.
# Used by: pytest (scripts/run_tests.py collects it), tests/ui/test_sources_card_ui.py and
#   tests/voice/test_sources_on_stage_ui.py (Reports, REPORT).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.entries import registry
from harness.haskap_agents import groupchat, planner, research
from harness.voice import call, stage
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, _error, opener

WIKI = "https://en.wikipedia.org/wiki/Haskap"
GROW = "https://example.org/haskap"
REPORT = (f"# Haskap history\n\nHaskap was bred in Saskatchewan ([Wikipedia]({WIKI})). It is hardy "
          f"([Growing haskap]({GROW})).\n\nUnrelated: [a blog](https://elsewhere.example/b)\n")
QUESTION = "The history of haskap breeding"


# A report's run, standing in: running until ``done``, then its report and what its searches
#   returned.
class Reports:
    def __init__(self, report: str = REPORT, done: bool = False):
        self.asked: list[tuple[str, str]] = []
        self.report, self.done = report, done

    def start(self, question, connection):
        self.asked.append((question, connection))
        return "host-gptr-1"

    def result(self, run_id):
        if not self.done:
            return {"state": "running"}
        return {"state": "done", "report": self.report, "searches": [
            {"status": "searched", "query": "haskap history", "results": [
                {"title": "Haskap - Wikipedia", "url": WIKI},
                {"title": "Growing haskap", "url": GROW}]}]}


@pytest.fixture
def reports(monkeypatch):
    r = Reports()
    monkeypatch.setattr(research, "REPORTS", r)
    return r


# Returns: (conversation id, opener, sessions): a conversation whose first turn of Haskap's is
#   ``turn``; ``scripts`` the sessions opened after it.
def _started(tmp_path, turn, *scripts):
    op, made = opener([turn], *scripts)
    v = planner.start("I want to grow haskap berries", CLAUDE, root=tmp_path, opener=op)
    return v["id"], op, made


ASK = ("call", "research_report", {"question": QUESTION})


def test_searches_and_page_reads_are_recorded_as_their_agents(tmp_path):
    from harness.providers.search.search import Hit, SearchResult

    conv = SimpleNamespace(root=tmp_path, id="planner-0123456789abcdef")

    class Backend:
        def search(self, q, n):
            return SearchResult(query=q, backend="claude-websearch", cost_usd=0.0,
                                hits=(Hit(title="Haskap - Wikipedia", url=WIKI, snippet="s"),))

    hits = research.web_search(conv, "haskap  hardiness", CLAUDE, backend=Backend(), by="critic")
    assert hits[0]["url"] == WIKI and hits[0]["site"] == "en.wikipedia.org"
    page = SimpleNamespace(final_url=GROW, title="Growing haskap", text="Hardy to -46 C.",
                           sha256="0" * 64)
    assert research.read_page(conv, GROW, fetcher=lambda url: page)["text"] == "Hardy to -46 C."
    with pytest.raises(research.ResearchError):
        research.read_page(conv, "https://www.google.com/search?q=haskap")
    with pytest.raises(research.ResearchError):         # a credential never leaves
        research.web_search(conv, "token sk-ant-api03-" + "a" * 40, CLAUDE, backend=Backend())
    rows = research.searches(conv)
    assert [(r["agent"], r["kind"], r["status"]) for r in rows] == [
        ("critic", "search", "searched"), ("haskap", "fetch", "fetched"),
        ("haskap", "fetch", "refused"), ("haskap", "search", "refused")]
    assert rows[0]["query"] == "haskap hardiness" and rows[0]["results"][0]["url"] == WIKI
    assert research.found(conv) == {research.norm(WIKI), research.norm(GROW)}


def test_an_agent_has_a_report_made_and_its_card_takes_it(tmp_path, reports, monkeypatch):
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(groupchat, "reply_to_guests", lambda cid, names, **kw: None)
    cid, op, made = _started(
        tmp_path, [("call", "propose_task", TASK), ("text", "Proposed.")],
        [[ASK, ASK, ("call", "give_verdict", {"verdict": "agree", "summary": "Fine."}),
          ("text", "I am having it researched.")]])
    groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    groupchat.mention(cid, "@critic research its history in depth", root=tmp_path, opener=op)
    # One at a time: the second is refused.
    assert not _error(made[1].results[0])[0]
    assert _error(made[1].results[1]) == (True, (
        "A report is being made in this conversation already. Wait for it, or search yourself "
        "with web_search."))
    [(question, model)] = reports.asked
    assert question == QUESTION and model.split("/", 1)[1] == made[1].kw["model"]
    v = planner.get(cid, root=tmp_path)
    [card], [said] = v["answers"], [m for m in v["messages"] if m["who"] == "sources"]
    assert (card["status"], card["asked"], card["engine"]["run_id"]) == (
        "researching", "critic", "host-gptr-1")
    assert (said["guest"], said["name"], said["answer"]) == ("critic", "Critic", card["id"])
    # Its run is still going: nothing changes. Ended: only links its searches returned are sources.
    research.settle(cid, root=tmp_path)
    assert planner.get(cid, root=tmp_path)["answers"][0]["status"] == "researching"
    reports.done = True
    research.settle(cid, root=tmp_path)
    v = planner.get(cid, root=tmp_path)
    [card] = v["answers"]
    assert card["status"] == "answered" and card["searches"] == 1
    assert [(s["n"], s["url"]) for s in card["sources"]] == [(1, WIKI), (2, GROW)]
    assert f"([Wikipedia]({WIKI}) [1])" in card["answer"]
    assert next(m for m in v["messages"] if m["who"] == "sources")["text"] == card["answer"]
    # Haskap is given it once, as a report.
    conv = groupchat._load_conv(planner.Planner, cid, tmp_path)
    told = conv.unseen_cards()
    assert f"[Research report] Q: {QUESTION}" in told
    assert "[Research report]" not in conv.unseen_cards()


@pytest.mark.parametrize("report,why", [
    ("No links at all.", "cites no link its searches returned"),
    ("See [a blog](https://elsewhere.example/b).", "cites no link its searches returned")])
def test_a_report_that_cites_nothing_it_found_is_not_kept(tmp_path, reports, report, why):
    cid, _op, _made = _started(tmp_path, [ASK, ("text", "Started.")])
    reports.report, reports.done = report, True
    research.settle(cid, root=tmp_path)
    v = planner.get(cid, root=tmp_path)
    assert v["answers"][0]["status"] == "failed" and why in v["answers"][0]["why"]
    assert v["messages"][-1]["text"].startswith("The report could not be made: ") \
        or any(m["text"].startswith("The report could not be made: ") for m in v["messages"])


def test_one_that_cannot_start_is_said_and_leaves_no_card(tmp_path):
    # (No UI here to start its run: harness.haskap_agents.research.use_ui.)
    cid, _op, made = _started(tmp_path, [ASK, ("call", "research_report", {"question": " "}),
                                         ("text", "So.")])
    bad, why = _error(made[0].results[0])
    assert bad and "GPT Researcher could not start" in why and "web_search" in why
    assert _error(made[0].results[1])[0]
    assert not planner.get(cid, root=tmp_path).get("answers")


def test_on_a_call_haskap_shows_a_report_and_points_at_a_source(tmp_path, reports):
    from tests.voice.test_voice_call import FakeEngine

    cid, op, made = _started(
        tmp_path, [ASK, ("text", "Started.")],
        [[("call", "share_on_stage", {"what": "sources"}),
          ("call", "draw_on_stage", {"shape": "circle", "at": "source:2"}),
          ("call", "draw_on_stage", {"shape": "circle", "at": "source:x"}),
          ("text", "Here is the report. [[point source:1]]")]])
    reports.done = True
    research.settle(cid, root=tmp_path)
    c = call.start(cid, engine=FakeEngine(), agents=call.Agents(root=tmp_path, opener=op))
    try:
        c.route("Show me the report.", spoken=True)
        st = c.view()["call"]["stage"]
        card = planner.get(cid, root=tmp_path)["answers"][-1]
        assert st["kind"] == "sources" and st["answer"] == card["id"]
        assert c.ink_key() == f"sources:{card['id']}"
        r = made[-1].results
        assert not _error(r[-3])[0] and not _error(r[-2])[0]
        assert _error(r[-1])[0] and "not an anchor" in _error(r[-1])[1]
    finally:
        c.ended = True
        call.CALLS.clear()
    assert stage.anchor("source:3") == "source:3"


def test_with_no_report_yet_there_are_no_sources_to_show(tmp_path):
    from harness.voice import call_tools

    cid, _op, _made = _started(tmp_path, [("text", "Hello!")])
    conv = SimpleNamespace(id=cid, doc={"answers": []})
    call.CALLS[cid] = SimpleNamespace(ended=False, share=lambda *a, **k: None)
    try:
        share = next(s for s in call_tools.specs(conv) if s.name == "share_on_stage")
        said, bad = share.handler({"what": "sources"})
        assert bad and "No report" in said
    finally:
        call.CALLS.clear()


# A report as the UI runs it: a host run started as from its entry's page (harness.ui.host_runs
# .start), its step's outputs and searches read from its own folder.
def _host_run(tmp_path, monkeypatch, status: str, outputs: dict[str, str]):
    from harness.ui import host_runs

    d = tmp_path / "host-run"
    (d / "host" / "loop").mkdir(parents=True)
    made = []
    for name, text in outputs.items():
        f = d / "host" / "nodes" / "run-1" / "outputs" / f"{name}.out"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        made.append({"name": name, "path": str(f.relative_to(d))})
    (d / "host" / "loop" / "journal.jsonl").write_text("\n".join(json.dumps(x) for x in (
        {"event": "started", "node": "run", "op_id": "o1", "kind": "entry"},
        {"event": "finished", "op_id": "o1", "result": {"status": status, "outputs": made}})),
        encoding="utf-8")
    (d / "searches.jsonl").write_text(json.dumps(
        {"status": "searched", "query": "q", "results": [{"title": "W", "url": WIKI}]}) + "\n",
        encoding="utf-8")
    started = []
    monkeypatch.setattr(host_runs, "start", lambda state, entry, body: (
        started.append((entry, body)) or (202, {"run_id": "host-x"})))
    monkeypatch.setattr(host_runs, "run_dir", lambda state, run_id: d)
    r = research.HostReports()
    r.state = object()
    return r, started


def test_a_report_is_a_host_run_of_its_entry(tmp_path, monkeypatch):
    r, started = _host_run(tmp_path, monkeypatch, "completed",
                           {"report": "# R\n\nSee [W](" + WIKI + ")."})
    assert r.start("History of haskap", CLAUDE) == "host-x"
    entry, body = started[0]
    assert entry == research.ENTRY and body["entry_point"] == research.POINT
    assert body["task"] == "History of haskap" and body["model"] == CLAUDE
    assert body["works_on"] == "nothing" and body["max_usd"] == research.RUN_USD
    assert research.POINT in {p.id for p in registry.get(research.ENTRY).manifest.entry_points}
    got = r.result("host-x")
    assert got["state"] == "done" and got["report"].startswith("# R")
    assert got["searches"][0]["query"] == "q"


def test_a_step_that_failed_or_a_run_not_there_yet(tmp_path, monkeypatch):
    from harness.ui import host_runs

    r, _ = _host_run(tmp_path, monkeypatch, "failed", {"report": "# R"})
    assert r.result("host-x")["state"] == "failed"
    # A run just started has no folder yet: while its process runs it is waited for.
    monkeypatch.setattr(r, "_dir", lambda run_id: None)
    monkeypatch.setattr(host_runs, "working", lambda run_id: True)
    assert r.result("host-x")["state"] == "running"
    monkeypatch.setattr(host_runs, "working", lambda run_id: False)
    assert r.result("host-x")["state"] == "failed"
