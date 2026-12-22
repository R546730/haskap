# tests/subscriptions/test_antigravity_runtime.py
# Purpose: Haskap's Antigravity runtime (harness.subscription.antigravity_runtime) on the real pinned
#   Antigravity CLI, offline: its documented Gemini API key mode pointed at a local stand-in Gemini API
#   (tests/support/gemini_standin.py), Haskap's own tool server, in the CLI's own sandbox. The model is
#   offered Haskap's tools and nothing of the CLI's own but reading Haskap's server's resources and
#   background tasks; Haskap's role is the whole system prompt; a tool call reaches Haskap's server,
#   with its own arguments only; the turn's requests are counted (the conversation's title among
#   them) and its grant holds at the permission before a tool; a refusal of Google's is a failure of
#   its kind; a conversation is taken up again in a new process; nothing is sent to Google's
#   telemetry; nothing is read from or written to the person's own ~/.gemini.
# Used by: pytest (scripts/run_tests.py collects it), where the pinned Antigravity CLI is installed.

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from harness.haskap_agents import tools
from harness.runtime import toolchains
from harness.subscription import antigravity_runtime as ar
from harness.subscription import classify
from tests.support.gemini_standin import GeminiStandin, call, error, text

pytestmark = [pytest.mark.toolchain,
              pytest.mark.skipif(toolchains.antigravity() is None,
                                 reason="the pinned Antigravity CLI is not installed "
                                        "(./setup.sh install antigravity)")]

ROLE = "You are Haskap's test role. Use the tools you are given."


# Haskap's tool server with one tool, ``note``, and what it was given.
class Notes:
    def __init__(self):
        self.got: list[dict] = []
        self.mu = threading.Lock()
        self.server = tools.Server([tools.Spec("note", "Keep a note.", {
            "type": "object", "properties": {"words": {"type": "string"}},
            "required": ["words"]}, self._note)])

    def _note(self, a: dict) -> tuple[str, bool]:
        with self.mu:
            self.got.append(dict(a))
        return "Noted.", False


@pytest.fixture
def world(tmp_path, monkeypatch):
    model = GeminiStandin()
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_ANTIGRAVITY_HOME", str(tmp_path / "antigravity"))
    monkeypatch.setenv("HASKAP_ANTIGRAVITY_STANDIN_MODEL", model.url)
    notes = Notes()
    yield model, notes
    notes.server.close()
    model.close()


# Starts a runtime on Haskap's tool server ``notes`` and opens a conversation.
def _open(notes, model_id="gemini-3.8-flash-low"):
    r = ar.AntigravityRuntime(instructions=ROLE, tools_socket=notes.server.path)
    r.start()
    tid = r.start_thread(model=model_id, instructions=ROLE)["id"]
    return r, tid


def test_a_turn_offers_haskaps_tools_only_and_counts_its_requests(world):
    model, notes = world
    model.replies = [call("mcp_haskap_note", words="hello"), text("All done.")]
    r, tid = _open(notes)
    try:
        out = r.run_turn(tid, [{"type": "text", "text": "Keep a note, then say done."}],
                         output_schema=None, timeout=90, max_requests=5)
    finally:
        r.close()
    assert out.status == "completed", out.error
    assert out.text == "All done."
    # Haskap's tool ran once, with its own arguments only (the CLI's toolSummary is its own).
    assert notes.got == [{"words": "hello"}]
    assert [i["tool"] for i in out.items] == ["note"] and out.items[0]["status"] == "completed"
    # The model was offered Haskap's tools and nothing else of the CLI's own that acts.
    main = model.main()
    assert len(main) == 2
    for req in main:
        assert set(req["tools"]) == {"mcp_haskap_note", *ar.OWN_ALLOWED}, req["tools"]
        assert ROLE in req["system"] and "You are Antigravity" not in req["system"]
    assert {m["model"] for m in main} == {"gemini-3.8-flash"}
    # Two main requests and the conversation's title.
    assert out.requests == 2 + ar.TITLE_REQUESTS
    assert r.boundary["native_tools"] is False and "broken" not in r.boundary


def test_the_grant_holds_before_a_tool_runs(world):
    model, notes = world
    model.replies = [call("mcp_haskap_note", words="one"), call("mcp_haskap_note", words="two"),
                     text("Never said.")]
    r, tid = _open(notes)
    try:
        out = r.run_turn(tid, [{"type": "text", "text": "Keep two notes."}],
                         output_schema=None, timeout=90, max_requests=2)
    finally:
        r.close()
    # The title and the first request make the grant: the first tool never runs, and no request
    # follows it.
    assert out.status == "failed" and out.error["code"] == "haskapRequestBound", out.error
    assert notes.got == []
    assert len(model.main()) == 1
    assert ar.failure_of(out).kind == classify.BOUND


@pytest.mark.parametrize("code,kind", [(401, classify.AUTH), (403, classify.UNSUPPORTED)])
def test_a_refusal_of_googles_is_a_failure_of_its_kind(world, code, kind):
    model, notes = world
    model.replies = [error(code)]
    r, tid = _open(notes)
    try:
        out = r.run_turn(tid, [{"type": "text", "text": "Say hello."}],
                         output_schema=None, timeout=90, max_requests=5)
    finally:
        r.close()
    assert out.status == "failed" and out.text == "", out
    assert ar.failure_of(out).kind == kind


def test_a_conversation_is_taken_up_again_in_a_new_process(world):
    model, notes = world
    model.replies = [text("First."), text("Second.")]
    r, tid = _open(notes)
    try:
        first = r.run_turn(tid, [{"type": "text", "text": "One."}], output_schema=None,
                           timeout=90, max_requests=5)
    finally:
        r.close()
    again = ar.AntigravityRuntime(instructions=ROLE, tools_socket=notes.server.path)
    again.start()
    try:
        again.resume_thread(tid, model="gemini-3.8-flash-low", instructions=ROLE)
        second = again.run_turn(tid, [{"type": "text", "text": "Two."}], output_schema=None,
                                timeout=90, max_requests=5)
    finally:
        again.close()
    assert (first.text, second.text) == ("First.", "Second.")
    # A conversation taken up again makes no new title.
    assert second.requests == 1


def test_nothing_goes_to_telemetry_and_the_persons_gemini_is_untouched(world, tmp_path,
                                                                     monkeypatch):
    model, notes = world
    mine = Path.home() / ".gemini"
    before = sorted(p.name for p in mine.iterdir()) if mine.is_dir() else None
    model.replies = [text("Hi.")]
    r, tid = _open(notes)
    try:
        out = r.run_turn(tid, [{"type": "text", "text": "Hi."}], output_schema=None,
                         timeout=90, max_requests=5)
    finally:
        r.close()
    assert out.status == "completed"
    logs = list((tmp_path / "antigravity" / "home" / ".gemini" / "antigravity-cli" / "log")
                .glob("*.log"))
    # (Offline every request but the stand-in's goes to a proxy that is not there: an attempt the CLI
    # makes at Google's telemetry host ends there. Outside a test its way out, the gate, has no
    # route to that host: test_its_only_way_out_is_the_gate_to_googles_api_hosts.)
    tried = [line for f in logs for line in f.read_text(errors="replace").splitlines()
             if "play.googleapis.com" in line]
    assert logs and all("127.0.0.1:9" in line for line in tried), tried
    settings = tmp_path / "antigravity" / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    assert '"telemetryEnabled": false' in settings.read_text()
    assert (sorted(p.name for p in mine.iterdir()) if mine.is_dir() else None) == before


# Outside a test the CLI's sandbox has no network of its own: its one way out is the gate to Google's
#   API hosts, whose list holds no telemetry host.
def test_its_only_way_out_is_the_gate_to_googles_api_hosts(tmp_path, monkeypatch):
    from harness.subscription import antigravity_cli as cli

    monkeypatch.delenv("HASKAP_LOCAL_ONLY", raising=False)
    monkeypatch.setenv("HASKAP_ANTIGRAVITY_HOME", str(tmp_path / "antigravity"))
    assert "play.googleapis.com" not in cli.HOSTS
    assert all(h.endswith((".googleapis.com", ".google.com")) for h in cli.HOSTS)
    argv = cli.jail_argv(["/bin/true"], ro=[])
    assert "--unshare-net" in argv
    env = cli.env()
    assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{cli.PROXY_PORT}"
    assert not {"GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH"} & set(env)
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1"
