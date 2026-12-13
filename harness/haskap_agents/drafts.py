# harness/haskap_agents/drafts.py
# Purpose: What each agent of a conversation is writing now, before its reply is finished: an
#   in-memory store, in this process only and never saved, of {conversation id: {agent id or
#   "haskap": the reply's text so far}}, which the conversation's view shows as "drafts" so the
#   page can draw each reply as it is written.
# Used by: harness.haskap_agents.conversation (Haskap's own turn, Conversation.view),
#   harness.haskap_agents.groupchat (an agent's turn) and researcher (the Researcher's),
#   tests/haskap_agents/test_reply_drafts.py.
#
# A draft is for the page only: it lives in this process alone and is never saved, never put in
# the conversation's record, never given to Haskap or another agent, and gone when its turn ends.
# Only the finished message counts. A turn whose runtime gives no partial text never writes one,
# and the page then shows the agent's one-line working status, as before.
#
# Several agents write at once (groupchat runs their turns side by side), so the store has one
# lock. A turn holds a Writer: the runtime calls it with the text so far (harness.subscription.
# draft_text), and the turn closes it when it ends, finished, failed or stopped. A finished turn
# closes it while holding the conversation's lock in the same step that adds its message, so a
# view (read under that lock) shows the draft or the message, never both and never neither.

from __future__ import annotations

import itertools
import threading

_MU = threading.Lock()
# {conversation id: {who: text so far}}
_DRAFTS: dict[str, dict[str, str]] = {}
# {(conversation id, who): the number of the latest writer opened for it}
_LATEST: dict[tuple[str, str], int] = {}
_NUMBERS = itertools.count(1)


# One turn's draft in the store: call it with the text so far; ``close`` takes it away for good.
class Writer:
    # Opens agent ``who``'s draft in conversation ``cid`` (empty until the first text). A newer
    #   writer for the same agent takes its place; this one then changes nothing.
    def __init__(self, cid: str, who: str):
        self.cid, self.who = str(cid), str(who)
        self.number = next(_NUMBERS)
        self.closed = False
        with _MU:
            _LATEST[(self.cid, self.who)] = self.number
            self._drop()

    # Keeps ``text`` as the draft, while this writer is open and still the agent's latest.
    # Returns: None.
    def __call__(self, text: str) -> None:
        with _MU:
            if not self.closed and self._latest():
                _DRAFTS.setdefault(self.cid, {})[self.who] = str(text or "")

    # Notes on the agent's running turn the tool call its model is writing now ("": none), for
    #   the page (activity.preparing), while this writer is open and still the agent's latest.
    # Returns: None.
    def tool(self, name: str) -> None:
        with _MU:
            mine = not self.closed and self._latest()
        if mine:
            from harness.haskap_agents import activity

            activity.preparing(self.cid, self.who, name)

    # Empties the draft, keeping the writer open (a turn trying its next model starts again).
    # Returns: None.
    def reset(self) -> None:
        with _MU:
            if not self.closed and self._latest():
                self._drop()

    # Takes the draft away for good; calling it again does nothing.
    # Returns: None.
    def close(self) -> None:
        with _MU:
            if self.closed:
                return
            self.closed = True
            if self._latest():
                self._drop()
                del _LATEST[(self.cid, self.who)]

    # Returns: Whether this is the latest writer opened for its agent. Holds _MU.
    def _latest(self) -> bool:
        return _LATEST.get((self.cid, self.who)) == self.number

    # Removes the agent's draft. Holds _MU.
    def _drop(self) -> None:
        mine = _DRAFTS.get(self.cid)
        if mine is None:
            return
        mine.pop(self.who, None)
        if not mine:
            del _DRAFTS[self.cid]


# Returns: Conversation ``cid``'s drafts now, {who: text}, those with some text only.
def of(cid: str) -> dict[str, str]:
    with _MU:
        return {who: text for who, text in (_DRAFTS.get(str(cid)) or {}).items()
                if text.strip()}
