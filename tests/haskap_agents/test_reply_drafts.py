# tests/haskap_agents/test_reply_drafts.py
# Purpose: Checks that a conversation shows each reply as it is written (harness.haskap_agents.
#   drafts): while Haskap's or an agent's session streams its text (the ``on_text`` its turn is
#   given), the conversation's view has it under "drafts" by who writes it ("haskap" or the
#   agent's id); agents writing at once each have theirs; when the turn ends (finished or failed)
#   its draft is gone, a finished one replaced by its message in the same step; nothing of a
#   draft is saved with the conversation.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: the sessions below write
#   their text through ``on_text`` and wait until the test lets them finish; Haskap's first turn
#   is tests.haskap_agents' fake host session. No model is contacted.

from __future__ import annotations

import json
import threading

import pytest

from harness.haskap_agents import drafts, floor, groupchat, planner
from harness.haskap_agents.conversation import load
from harness.haskap_agents.planner import Planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, opener

BOTH = [CLAUDE, CHATGPT]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    from harness.haskap_agents import acting

    # Agents act on their own here; a guest's catalog skill without its source fetched; the
    # plan's entries count as installed.
    monkeypatch.setattr(acting, "on", lambda aid: True)
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    floor.reset()
    yield
    floor.reset()


# A session that writes ``pieces`` through its turn's ``on_text``, one after another, then waits
# for ``go`` before it ends with ``reply`` (or fails, with ``fail``).
class Writing:
    def __init__(self, pieces: list[str], reply: str, *, fail: bool = False):
        self.pieces, self.reply, self.fail = pieces, reply, fail
        self.written = threading.Event()
        self.go = threading.Event()

    # Returns: The turn's result, as a plan session gives it.
    def turn(self, **kw):
        text = ""
        for p in self.pieces:
            text += p
            kw["on_text"](text)
        self.written.set()
        self.go.wait(20)
        if self.fail:
            return {"status": "failed", "requests": 1,
                    "failure": {"detail": "the stand-in failed"}}
        return {"status": "completed", "text": self.reply, "usage": {}, "requests": 1}

    def close(self):
        pass


# Returns: An opener whose first session is Haskap's (``first``, a fake host session's script
#   when a list), each later one the next of ``later``.
def _opener(first, *later):
    op, _made = opener(first) if isinstance(first, list) else (None, None)
    queue = list(later)
    opened = {"n": 0}

    def open_(**kw):
        opened["n"] += 1
        if opened["n"] == 1:
            return op(**kw) if op is not None else (first, {})
        return queue.pop(0), {}

    return open_


# Runs ``fn`` on a thread of its own. Returns: the thread, and a list that holds its result.
def _run(fn):
    got: list = []
    t = threading.Thread(target=lambda: got.append(fn()), daemon=True)
    t.start()
    return t, got


# Haskap's reply is in the view as its draft while it is written, and is its message once
# finished: never both, and nothing of the draft is on disk.
def test_haskaps_reply_is_in_the_view_while_it_is_written(tmp_path):
    w = Writing(["Let me look", " at the login code."], "Let me look at the login code. Done.")
    conv = planner.create("Fix my login bug", CLAUDE, root=tmp_path)
    t, _got = _run(lambda: planner.first_turn(conv, _opener(w)))
    assert w.written.wait(10)
    v = planner.get(conv.id, root=tmp_path)
    assert v["drafts"] == {"haskap": "Let me look at the login code."}
    assert not any(m["who"] == "planner" for m in v["messages"])
    assert "drafts" not in json.loads((tmp_path / f"{conv.id}.json").read_text())
    w.go.set()
    t.join(20)
    v = planner.get(conv.id, root=tmp_path)
    assert v["drafts"] == {}
    assert [m["text"] for m in v["messages"] if m["who"] == "planner"] == \
        ["Let me look at the login code. Done."]
    assert drafts.of(conv.id) == {}


# Two agents writing at once (as groupchat._turns runs a wave's agents side by side): each one's
# draft is in the view under its own id; each is replaced by its message, and none is left once
# they finished.
def test_agents_writing_at_once_each_have_their_draft(tmp_path):
    a = Writing(["First", " thoughts"], "First thoughts, finished.")
    b = Writing(["Second", " view"], "Second view, finished.")
    op = _opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], a, b)
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    for g in ("critic", "reviewer"):
        groupchat.invite(cid, g, available=BOTH, root=tmp_path)
    conv = load(Planner, cid, tmp_path)
    rows = {r["id"]: r for r in conv.doc["guests"]}
    ta, _ = _run(lambda: groupchat._speak(conv, rows["critic"], "What do you think?", op))
    assert a.written.wait(10)
    tb, _ = _run(lambda: groupchat._speak(conv, rows["reviewer"], "What do you think?", op))
    assert b.written.wait(10)
    v = planner.get(cid, root=tmp_path)
    assert v["drafts"] == {"critic": "First thoughts", "reviewer": "Second view"}, v["drafts"]
    assert not any(m["who"] == "guest" for m in v["messages"])
    a.go.set()
    ta.join(20)
    v = planner.get(cid, root=tmp_path)
    assert v["drafts"] == {"reviewer": "Second view"}
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == \
        ["First thoughts, finished."]
    b.go.set()
    tb.join(20)
    v = planner.get(cid, root=tmp_path)
    assert v["drafts"] == {}
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == \
        ["First thoughts, finished.", "Second view, finished."]


# An agent whose turn fails after writing part of its reply: its draft is gone and the chat says
# it could not answer.
def test_a_failed_turns_draft_is_gone(tmp_path):
    a = Writing(["Half of"], "", fail=True)
    op = _opener([[("call", "propose_task", TASK), ("text", "Proposed.")], [("text", "Noted.")]],
                 a)
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    t, _got = _run(lambda: groupchat.post(cid, "@critic what could fail?", root=tmp_path,
                                          opener=op))
    assert a.written.wait(10)
    assert planner.get(cid, root=tmp_path)["drafts"] == {"critic": "Half of"}
    a.go.set()
    t.join(30)
    v = planner.get(cid, root=tmp_path)
    assert v["drafts"] == {}
    assert not any(m["who"] == "guest" for m in v["messages"])
    assert any(c.get("failed") for c in v["cards"]), v["cards"]


# A session that gives no partial text (its runtime cannot stream, or the provider sends the
# reply whole) never calls ``on_text``: no draft is ever in the view, and the chat is as it was,
# the finished message alone. What Haskap is given of the agent is its message, never a draft.
def test_a_session_that_cannot_stream_shows_no_draft(tmp_path):
    a = Writing([], "The whole reply at once.")
    op = _opener([[("call", "propose_task", TASK), ("text", "Proposed.")], [("text", "Noted.")]],
                 a)
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    t, _got = _run(lambda: groupchat.post(cid, "@critic what could fail?", root=tmp_path,
                                          opener=op))
    assert a.written.wait(10)
    v = planner.get(cid, root=tmp_path)
    assert v["drafts"] == {} and v["speaking"] is True
    a.go.set()
    t.join(30)
    v = planner.get(cid, root=tmp_path)
    assert v["drafts"] == {}
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == ["The whole reply at once."]


# What a guest's card keeps (and so what Haskap is given) is its finished reply, never the draft
# it was writing.
def test_only_the_finished_reply_is_kept(tmp_path):
    a = Writing(["A first draft that changes"], "The finished reply.")
    op = _opener([[("call", "propose_task", TASK), ("text", "Proposed.")], [("text", "Noted.")]],
                 a)
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    t, _got = _run(lambda: groupchat.post(cid, "@critic what could fail?", root=tmp_path,
                                          opener=op))
    assert a.written.wait(10)
    a.go.set()
    t.join(30)
    v = planner.get(cid, root=tmp_path)
    kept = json.dumps({k: v[k] for k in ("messages", "cards")})
    assert "A first draft that changes" not in kept
    assert "The finished reply." in kept


# A draft writer: a newer turn's writer takes its agent's place; an older one closing leaves the
# newer one's draft; a closed writer changes nothing.
def test_a_writer_keeps_only_its_own_draft():
    old = drafts.Writer("c1", "critic")
    old("old text")
    new = drafts.Writer("c1", "critic")
    old("late old text")
    assert drafts.of("c1") == {}
    new("new text")
    old.close()
    assert drafts.of("c1") == {"critic": "new text"}
    new.reset()
    assert drafts.of("c1") == {}
    new("again")
    new.close()
    new("after the end")
    assert drafts.of("c1") == {}


# The tool call a turn's model is writing (drafts.Writer.tool, activity.preparing): shown on the
# running turn as "preparing" (an MCP tool by its own name, with its kind), gone once the call
# starts (activity.Recorder.start) or the writer says none; a writer that is not the agent's
# latest, or no running turn, changes nothing.
def test_the_tool_call_being_written_is_shown_until_it_runs(tmp_path):
    from harness.haskap_agents import activity

    t = activity.begin_turn("c2", tmp_path, "haskap", "Haskap")
    try:
        w = drafts.Writer("c2", "haskap")
        w.tool("mcp__haskap__propose_task")
        p = activity.running("c2")["preparing"]
        assert (p["tool"], p["kind"]) == ("propose_task", "propose_task") and p["t0"]
        w.tool("")
        assert "preparing" not in activity.running("c2")
        w.tool("mcp__haskap__propose_task")
        rec = activity.Recorder("c2", tmp_path)
        a = rec.start("propose_task", {"title": "x"})
        assert "preparing" not in activity.running("c2")
        rec.finish(a, "ok", False)
        drafts.Writer("c2", "haskap")      # a newer writer: the old one says nothing now
        w.tool("read_document")
        assert "preparing" not in activity.running("c2")
        drafts.Writer("c3", "critic").tool("read_document")   # no running turn: nothing
        w.close()
    finally:
        activity.end_turn("c2", tmp_path, t)
