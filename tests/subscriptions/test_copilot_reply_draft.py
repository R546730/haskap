# tests/subscriptions/test_copilot_reply_draft.py
# Purpose: Checks that a GitHub Copilot CLI turn hands its reply to ``on_text`` as the CLI prints
#   it: in `-p --output-format json` the pinned 1.0.119 prints its session events, streaming on
#   by default (``--stream``), and ``assistant.message_delta`` ({messageId, deltaContent},
#   schemas/session-events.schema.json in its package) is one of them. Deltas grow the draft;
#   the answer and the turn's record are unchanged.
# Used by: pytest (scripts/run_tests.py collects it).
# The CLI is the stand-in of tests/support/copilot_standin.py (copilot fixture), which streams
# its final answer as those deltas before its assistant.message.

from __future__ import annotations

from harness.subscription import draft_text
from tests.subscriptions.test_copilot import _session, _turn


# Checks that ``on_text`` gets the answer growing to the whole of it through the broker's session,
# and that the answer and its record are what they are without it.
def test_on_text_gets_the_answer_as_the_cli_streams_it(copilot, monkeypatch):
    monkeypatch.setattr(draft_text, "EVERY", 0)
    copilot.sign_in()
    s, items = _session()
    seen: list[str] = []
    try:
        out = _turn(s, "SAY The export streams its rows one page at a time.",
                    on_text=seen.append)
        again = _turn(s, "SAY Only this.")
    finally:
        s.close()
    answer = "The export streams its rows one page at a time."
    assert out["status"] == "completed" and out["text"] == answer, out
    assert len(seen) >= 3 and seen[-1] == answer, seen
    assert all(answer.startswith(t) for t in seen)
    assert [len(t) for t in seen] == sorted({len(t) for t in seen})
    assert out["requests"] == 1
    assert [i["type"] for i in items] == ["agentMessage", "agentMessage"]
    assert again["status"] == "completed" and again["text"] == "Only this."
