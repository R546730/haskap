# tests/subscriptions/test_reply_draft_text.py
# Purpose: Checks the reply-so-far helper every plan runtime hands its text to
#   (harness.subscription.draft_text.Draft): growing text, at most once every EVERY seconds,
#   a new message starting a new draft, and an ``on_text`` that fails never reaching the turn.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.subscription import draft_text


# Checks that each chunk grows the text passed on, a new message key starts it again, and an
# unchanged text is not passed on twice.
def test_the_text_grows_and_a_new_message_starts_again(monkeypatch):
    monkeypatch.setattr(draft_text, "EVERY", 0)
    seen: list[str] = []
    d = draft_text.Draft(seen.append)
    d.add("Let me ", "m1")
    d.add("check.", "m1")
    d.tick()
    d.add("The answer", "m2")
    d.add(" is 42.", "m2")
    d.restart()
    d.add("Again", "m2")
    assert seen == ["Let me ", "Let me check.", "The answer", "The answer is 42.", "Again"]


# Checks that chunks closer together than EVERY are passed on once, and that the last one is
# passed on by the next tick once EVERY has gone by.
def test_at_most_once_every_quarter_second(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(draft_text.time, "monotonic", lambda: clock[0])
    seen: list[str] = []
    d = draft_text.Draft(seen.append)
    for word in ("a", "b", "c", "d"):
        d.add(word)
        clock[0] += 0.05
    assert seen == ["a"]
    d.tick()
    assert seen == ["a"]
    clock[0] += draft_text.EVERY
    d.tick()
    assert seen == ["a", "abcd"]


# Checks that no ``on_text`` keeps nothing, and that one that raises is not felt by the caller.
def test_no_callback_or_a_failing_one_changes_nothing(monkeypatch):
    monkeypatch.setattr(draft_text, "EVERY", 0)
    quiet = draft_text.Draft(None)
    quiet.add("text")
    assert quiet.parts == []

    def broken(_text):
        raise RuntimeError("the page's draft failed")

    d = draft_text.Draft(broken)
    d.add("still fine")
    d.tick()
    assert d.parts == ["still fine"]
