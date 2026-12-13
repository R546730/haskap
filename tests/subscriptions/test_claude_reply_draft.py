# tests/subscriptions/test_claude_reply_draft.py
# Purpose: Checks that a Claude Code turn hands its reply to ``on_text`` as Claude Code prints it:
#   with its documented ``--include-partial-messages`` (only with --print and
#   --output-format=stream-json), the pinned Claude Code prints ``stream_event`` lines, and each
#   content_block_delta's text_delta grows the draft. Those lines are read for the draft only:
#   the turn's answer, requests, usage and record are what they are without them.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the pinned Claude Code against the stand-in Anthropic of tests/support/claude_standin.py,
# whose answer streams its text in the pieces the test gives.

from __future__ import annotations

from harness.subscription import claude_runtime as cr
from harness.subscription import draft_text
from tests.subscriptions.test_claude_runtime import (  # noqa: F401
    _no_claude_left,
    _turn,
    lift_claude_relay,
    pytestmark,
    world,
)

PIECES = ["The export ", "streams its rows ", "one page at a time."]


# Checks that the flag is on every turn's command line, that the pinned Claude Code printed
# stream_event lines, that ``on_text`` got the reply growing piece by piece to the whole answer,
# and that the answer and its record are as without the flag.
def test_on_text_gets_the_reply_as_claude_code_prints_it(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(draft_text, "EVERY", 0)
    kinds: list[str] = []
    argvs: list[list[str]] = []
    real_event, real_flags = cr.ClaudeRuntime._event, cr.flags

    # Keeps each event's type before the runtime takes it.
    def event(self, ev, st, out):
        kinds.append(str(ev.get("type")))
        return real_event(self, ev, st, out)

    # Keeps each turn's arguments.
    def flags(**kw):
        argv = real_flags(**kw)
        argvs.append(argv)
        return argv

    monkeypatch.setattr(cr.ClaudeRuntime, "_event", event)
    monkeypatch.setattr(cr, "flags", flags)
    world.queue({"text": "".join(PIECES), "pieces": PIECES})
    seen: list[str] = []
    rt, _, out = _turn(on_text=seen.append)
    assert out.status == "completed" and out.text == "".join(PIECES)
    assert argvs and all("--include-partial-messages" in a for a in argvs)
    assert "stream_event" in kinds, kinds
    assert seen == ["The export ", "The export streams its rows ", "".join(PIECES)], seen
    # The record is the same as without partial messages: one request, the result's text.
    assert out.requests == 1 and len(out.request_usage) == 1
    c = out.collection
    assert (c["source"], c["chars"], c["assistant_texts"]) == ("result", len(out.text), 1)
    assert rt.boundary["collection"] == c
    _no_claude_left(rt)


# Checks that a turn given no ``on_text`` ends as before, with the same answer.
def test_a_turn_without_on_text_is_unchanged(world):  # noqa: F811
    world.queue({"text": "".join(PIECES), "pieces": PIECES})
    rt, _, out = _turn()
    assert out.status == "completed" and out.text == "".join(PIECES)
    assert out.requests == 1 and out.collection["source"] == "result"
    _no_claude_left(rt)


# Keeps what a turn says of its reply, in order: ("text", the text so far) and ("tool", the tool
# the model is writing a call to, "" once it no longer is).
class _Said(list):
    def __call__(self, text):
        self.append(("text", text))

    def tool(self, name):
        self.append(("tool", name))


# Checks that while the model writes a tool call (no text meanwhile) ``on_text.tool`` is told
# which tool, from Claude Code's content_block_start of the tool_use block, that the next model
# response says it no longer is, and that the answer is as before.
def test_on_text_is_told_the_tool_call_being_written(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(draft_text, "EVERY", 0)
    world.queue({"tool": "Bash", "input": {"command": "true"}}, {"text": "Done."})
    said = _Said()
    rt, _, out = _turn(on_text=said)
    assert out.text == "Done."
    assert ("tool", "Bash") in said, said
    i = said.index(("tool", "Bash"))
    assert ("tool", "") in said[i:] and said[-1] == ("text", "Done."), said
    _no_claude_left(rt)
