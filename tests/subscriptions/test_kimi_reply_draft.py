# tests/subscriptions/test_kimi_reply_draft.py
# Purpose: Checks that a Kimi Code turn hands its reply to ``on_text`` as the CLI streams it
#   (its agent_message_chunk updates), the text growing to the whole answer, and that a turn
#   without ``on_text`` and everything the turn records stay as they were.
# Used by: pytest (scripts/run_tests.py collects it).
# The CLI's side of stdio is the in-process PipeCli of test_kimi_turn_keeps_its_whole_answer,
# which streams each answer in 16-character chunks.

from __future__ import annotations

from harness.subscription import draft_text
from tests.subscriptions.test_kimi_turn_keeps_its_whole_answer import SID, _runtime


# Checks that ``on_text`` gets every growing prefix of the answer up to the whole of it, that
# the answer and its collection are the same as without it, and that the next turn, given no
# ``on_text``, is unchanged.
def test_on_text_gets_the_answer_as_it_is_streamed(tmp_path, monkeypatch):
    monkeypatch.setattr(draft_text, "EVERY", 0)
    answer = ("The export streams its rows one page at a time, so memory stays flat. " * 2).strip()
    rt, cli = _runtime(tmp_path, [answer, "only this"], journal_pass_seconds=0)
    seen: list[str] = []
    try:
        out = rt.run_turn(SID, [{"type": "text", "text": "go"}], output_schema=None,
                          on_text=seen.append)
        out2 = rt.run_turn(SID, [{"type": "text", "text": "again"}], output_schema=None)
    finally:
        cli.close()
    assert out.status == "completed" and out.text == answer
    assert len(seen) == -(-len(answer) // 16), len(seen)
    assert all(answer.startswith(s) for s in seen)
    assert [len(s) for s in seen] == sorted({len(s) for s in seen})
    assert seen[-1] == answer
    assert out.collection["streamed_chars"] == len(answer)
    assert out.collection["stream_matches_record"] is True
    assert out2.status == "completed" and out2.text == "only this"
    assert out2.collection["stream_matches_record"] is True
