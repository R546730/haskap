# tests/subscriptions/test_codex_reply_draft.py
# Purpose: Checks that a Codex turn hands its reply to ``on_text`` as the app-server streams it:
#   the pinned 0.171.0's ``item/agentMessage/delta`` notification ({threadId, turnId, itemId,
#   delta}, all required; codex app-server generate-json-schema, AgentMessageDeltaNotification),
#   each agent message starting the draft again, since the turn's answer is its last one. Another
#   turn's deltas are not this turn's; the answer, its requests and its record are unchanged.
# Used by: pytest (scripts/run_tests.py collects it).
# The app-server's side of stdio is in this process (as in test_codex_turn_binding), so what it
# writes and in which order is exact; the runtime's own reader thread reads it.

from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace

from harness.subscription import draft_text
from harness.subscription.codex_runtime import AppServer

TID = "thread-1"


# In-process stand-in for the Codex app-server over two pipes: each turn says a short message
# before a pause, then its answer, both streamed as deltas, with a late delta of an earlier turn
# between them.
class PipeServer:
    # Opens the pipes, exposes a process-like object for the runtime and starts serving.
    def __init__(self):
        a_r, a_w = os.pipe()
        b_r, b_w = os.pipe()
        self.proc = SimpleNamespace(stdin=os.fdopen(a_w, "w", buffering=1),
                                    stdout=os.fdopen(b_r, "r"), pid=0, poll=lambda: None)
        self._in, self._out = os.fdopen(a_r, "r"), os.fdopen(b_w, "w")
        threading.Thread(target=self._serve, daemon=True).start()

    # Writes one JSON-RPC notification to the runtime's stdout pipe.
    def send(self, method: str, **params) -> None:
        self._out.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self._out.flush()

    # One agent message of turn ``turn``: its deltas, then its completed item.
    def message(self, turn: str, item: str, pieces: list[str]) -> None:
        for p in pieces:
            self.send("item/agentMessage/delta", threadId=TID, turnId=turn, itemId=item, delta=p)
        self.send("item/completed", threadId=TID, turnId=turn, completedAtMs=1,
                  item={"type": "agentMessage", "id": item, "text": "".join(pieces)})

    # Serves turn/start until the runtime's stdin closes.
    def _serve(self) -> None:
        for line in self._in:
            msg = json.loads(line)
            if msg.get("method") != "turn/start":
                continue
            turn = "turn-1"
            self._out.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                        "result": {"turn": {"id": turn}}}) + "\n")
            self._out.flush()
            self.message(turn, "m1", ["Let me ", "check."])
            self.send("item/agentMessage/delta", threadId=TID, turnId="turn-0", itemId="old",
                      delta="NOT THIS TURN'S")
            self.message(turn, "m2", ["The answer", " is ", "42."])
            self.send("thread/tokenUsage/updated", threadId=TID, turnId=turn, tokenUsage={
                "total": {"inputTokens": 10, "outputTokens": 5},
                "last": {"inputTokens": 10, "outputTokens": 5}})
            self.send("turn/completed", threadId=TID,
                      turn={"id": turn, "status": "completed", "error": None})

    # Closes the runtime's stdout pipe, which ends the runtime's reader.
    def close(self) -> None:
        self._out.close()


# Checks that ``on_text`` gets each message's text as it grows (the second message starting
# again), never another turn's delta, and that the answer and its record are what they are
# without it.
def test_on_text_gets_each_agent_message_as_it_is_streamed(tmp_path, monkeypatch):
    monkeypatch.setattr(draft_text, "EVERY", 0)
    server = PipeServer()
    rt = AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path, workdir=tmp_path)
    rt.proc = server.proc
    threading.Thread(target=rt._read, daemon=True).start()
    seen: list[str] = []
    try:
        out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None,
                          on_text=seen.append)
    finally:
        server.close()
    assert out.status == "completed" and out.text == "The answer is 42."
    assert seen == ["Let me ", "Let me check.", "The answer", "The answer is ",
                    "The answer is 42."], seen
    assert out.requests == 1
    assert (out.collection["source"], out.collection["messages"]) == ("agentMessage", 2)
    assert out.collection["foreign_updates"] == 1
