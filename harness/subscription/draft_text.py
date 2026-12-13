# harness/subscription/draft_text.py
# Purpose: A turn's reply as it is being written, for the page to show while the turn runs: the
#   text so far of the runtime's answer, handed to the caller's ``on_text`` at most once every
#   EVERY seconds. It only reads text the runtime has already printed; nothing is sent anywhere,
#   and a failing ``on_text`` never touches the turn.
# Used by: harness.subscription.claude_runtime, codex_runtime, kimi_runtime and copilot_runtime
#   (each turn's ``on_text``), tests/subscriptions/test_reply_drafts.py.
#
# Each runtime's finished answer is a different part of what it wrote, and the draft follows the
# same part, so the finished message replaces it without the text jumping: Claude Code's answer is
# its last model response (a new response starts a new draft), Codex's its last agent message, the
# GitHub Copilot CLI's its last assistant message, and the Kimi Code CLI's every chunk of the turn.

from __future__ import annotations

import contextlib
import time

# The shortest time between two calls of ``on_text`` (at most four a second).
EVERY = 0.25
# The longest draft passed on (characters); a longer one is passed on cut to this.
MOST = 200_000


# One turn's reply so far, for ``on_text`` (None: nothing is kept and nothing is called).
class Draft:
    # Starts an empty draft for ``on_text``.
    def __init__(self, on_text=None):
        self.on_text = on_text
        self.key: object = None
        self.parts: list[str] = []
        self._last = 0.0
        self._said = ""
        self._tool = ""

    # Adds ``chunk`` to message ``key``'s text (a different key starts a new message, and the
    # draft is that message's text from then on) and passes the text on when it is due.
    # Returns: None.
    def add(self, chunk: str, key: object = None) -> None:
        if self.on_text is None or not isinstance(chunk, str):
            return
        if key != self.key:
            self.key, self.parts = key, []
        if chunk:
            self.parts.append(chunk)
        self.tick()

    # Starts a new message with no text yet (the next chunk begins the draft again).
    # Returns: None.
    def restart(self) -> None:
        self.parts = []
        self.tool("")

    # Says the model is writing a call to tool ``name`` now ("": it no longer is), to the caller's
    #   ``on_text.tool`` when it has one (harness.haskap_agents.drafts.Writer), at once and only
    #   when it changed. A model writing a long call (a whole plan) prints no text meanwhile, so
    #   without it the page would show the turn working on nothing. A runtime that cannot tell
    #   never calls it, and the page shows the turn's steps as before.
    # Returns: None.
    def tool(self, name: str) -> None:
        said = getattr(self.on_text, "tool", None)
        name = str(name or "")
        if said is None or name == self._tool:
            return
        self._tool = name
        with contextlib.suppress(Exception):   # the page's note never fails the turn
            said(name)

    # Passes the text so far on to ``on_text`` when it changed and EVERY seconds have gone by
    #   since the last time. Called again from the runtime's reading loop, so the last chunk of
    #   a burst is passed on even when nothing follows it for a while.
    # Returns: None.
    def tick(self) -> None:
        if self.on_text is None:
            return
        now = time.monotonic()
        if now - self._last < EVERY:
            return
        text = "".join(self.parts)[:MOST]
        if text == self._said:
            return
        self._last, self._said = now, text
        with contextlib.suppress(Exception):   # the page's draft never fails the turn
            self.on_text(text)
