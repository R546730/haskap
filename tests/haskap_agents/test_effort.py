# tests/haskap_agents/test_effort.py
# Purpose: Checks each agent's effort in conversations (harness.haskap_agents.effort): auto by
#   default, as its kind of work calls for (critique high on Claude, medium on ChatGPT; a saved
#   agent's answers medium); a chosen level sent where the connection's client takes it, else its
#   own default; no setting of Haskap's own (the chat box's effort is its); the choice is saved;
#   and an agent's turn in a conversation is sent its effort.
# Used by: pytest (scripts/run_tests.py collects it). No model is contacted.

from __future__ import annotations

import pytest

from harness.haskap_agents import effort, groupchat
from tests.haskap_agents.test_group_floor import BOTH, _haskap, _world, quiet  # noqa: F401


def test_auto_follows_the_work_and_a_level_is_sent_where_it_is_taken():
    assert effort.level("critic") == "auto"
    assert effort.for_turn("critic", "claude-code/claude-opus-5-5") == "high"
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol") == "medium"
    assert effort.for_turn("someones-own-agent", "claude-code/claude-sonnet-5-5") == "medium"
    # A connection whose client takes no effort setting: its own default.
    assert effort.for_turn("critic", "kimi-code/kimi-k3") is None
    assert effort.for_turn("critic", "") is None
    effort.set_level("critic", "low")
    assert effort.level("critic") == "low"
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol") == "low"
    assert effort.for_turn("critic", "glm-coding/glm-5") is None
    effort.set_level("critic", "auto")
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol") == "medium"
    for bad in (("haskap", "high"), ("nobody-here", "high"), ("critic", "max")):
        with pytest.raises(ValueError):
            effort.set_level(*bad)


def test_an_agents_turn_is_sent_its_effort(tmp_path):
    cid, op, made = _world(tmp_path, [[("text", "Fine.")]], [[("text", "Still fine.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    _haskap(made, "Noted.", "Noted again.")
    groupchat.post(cid, "@critic anything?", root=tmp_path, opener=op)
    route = groupchat._row(groupchat._load_conv(groupchat.Planner, cid, tmp_path).doc,
                           "critic")["connection"]
    assert made[1].calls[0]["effort"] == effort.for_turn("critic", route)
    effort.set_level("critic", "high")
    groupchat.post(cid, "@critic and now?", root=tmp_path, opener=op)
    assert made[2].calls[0]["effort"] == "high"
