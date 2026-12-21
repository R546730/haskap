# tests/host/test_live_driving.py
# Purpose: A run Haskap drives live, on the host's side (harness.host.live_driving, graph): after each
#   step of the plan it waits for Haskap to look, then goes on; it stops for its plan to be changed,
#   and a new process goes on where the change says, with what has run kept; with nobody there to
#   look it goes on; a pause ends the wait; checks that passed wait for nobody; and a run that is not
#   driven waits for nothing.
# Used by: pytest (scripts/run_tests.py collects it). Entries are stand-ins (tests/host/host_world.py).

from __future__ import annotations

import threading
import time

import pytest

from harness.host import graph, live_driving, replan
from harness.record import events
from harness.runtime import pause_request
from tests.host.host_world import World, act
from tests.host.test_host_graph import CODE, RESEARCH, _report, _wf

ADDED = {"id": "added", "type": "entry", "entry": "claude-code", "entry_point": "change",
         "task": "Add a test.", "workspace": "shared"}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(live_driving, "POLL_SECONDS", 0.01)


def _flow():
    data = _wf([RESEARCH, CODE], [{"from": "research", "to": "code", "when": ["completed"]},
                                  {"from": "research", "to": "stuck"}, {"from": "code", "to": "end"}])
    data["nodes"].append({"id": "stuck", "type": "end", "outcome": "external_blocker"})
    return data


def _world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report, "claude-code": lambda n: act(workspace={"app.py": "x\n"})}
    return w


# Haskap, standing in: looks at each step the run waits at and answers with ``decide(ask)``
#   ("on" or "pause"), until stopped. Returns: (what it was asked, a function that stops it).
def _haskap(run_dir, decide):
    seen, stop = [], threading.Event()

    def loop():
        while not stop.is_set():
            ask = live_driving.waiting(run_dir)
            if ask is not None and live_driving.claim(run_dir, ask["n"]):
                seen.append(ask)
                live_driving.answer(run_dir, ask["n"], decide(ask))
            time.sleep(0.005)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return seen, lambda: (stop.set(), t.join(5))


def test_it_looks_at_each_step_before_the_next_one_starts(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    seen, stop = _haskap(w.run_dir, lambda ask: "on")
    status = w.host(_flow(), live=True).start()
    stop()
    assert status["outcome"] == "completed" and status["trail"] == ["research", "code"]
    # (The last step goes to the end: nothing is left to change, so nobody is waited for.)
    [ask] = seen
    assert (ask["at"], ask["next"], ask["status"], ask["trail"]) == (
        "research", "code", "completed", ["research"])
    assert not list((w.run_dir / live_driving.FOLDER).glob("[0-9].json"))


def test_it_stops_and_goes_on_with_the_changed_plan(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    seen, stop = _haskap(w.run_dir, lambda ask: "pause")
    data = _flow()
    status = w.host(data, live=True).start()
    stop()
    assert (status["status"], status["reason"], status["node"]) == ("paused", "plan", "code")
    assert w.ran("claude-code") == 0
    assert [e.reason for e in w.events() if isinstance(e, events.HostPaused)] == ["plan"]
    ask = seen[0]
    new, route = replan.replan(data, at=ask["at"], nxt=ask["next"], trail=ask["trail"], changes=[
        {"kind": "drop", "step": "code"}, {"kind": "add", "node": ADDED}])
    live_driving.reroute(w.run_dir, ask["at"], route)
    _seen, stop = _haskap(w.run_dir, lambda ask: "on")
    status = w.host(new, live=True).resume()
    stop()
    assert status["outcome"] == "completed" and status["trail"] == ["research", "added"]
    assert w.ran("researcher") == 1 and "Add a test." in w.calls[-1]["task"]
    assert live_driving.take_route(w.run_dir) is None


def test_a_step_that_failed_is_done_again(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    w.script["researcher"] = lambda n: act("failed", note="no network") if n == 0 else _report(n)
    seen, stop = _haskap(w.run_dir, lambda ask: "pause")
    data = _flow()
    w.host(data, live=True).start()
    stop()
    assert (seen[0]["status"], seen[0]["next"]) == ("failed", "stuck")
    assert "no network" in seen[0]["detail"]
    new, route = replan.replan(data, at="research", nxt="stuck", trail=["research"], changes=[
        {"kind": "redo", "step": "research", "note": "Use the cached pages."}])
    live_driving.reroute(w.run_dir, "research", route)
    _seen, stop = _haskap(w.run_dir, lambda ask: "on")
    status = w.host(new, live=True).resume()
    stop()
    assert status["outcome"] == "completed" and status["trail"] == ["research", "research", "code"]
    assert "Use the cached pages." in w.calls[1]["task"]


def test_nobody_there_to_look_never_holds_a_run(tmp_path, monkeypatch):
    monkeypatch.setattr(live_driving, "CLAIM_SECONDS", 0.05)
    w = _world(tmp_path, monkeypatch)
    assert w.host(_flow(), live=True).start()["outcome"] == "completed"
    assert [r["kind"] for r in live_driving.rows(w.run_dir)] == ["late"]


def test_a_pause_ends_the_wait(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    got = {}
    t = threading.Thread(target=lambda: got.update(w.host(_flow(), live=True).start()))
    t.start()
    end = time.monotonic() + 10
    while live_driving.waiting(w.run_dir) is None:
        assert time.monotonic() < end
        time.sleep(0.01)
    pause_request.request_pause(w.run_dir)
    t.join(10)
    assert (got["status"], got["reason"]) == ("paused", "owner")
    assert w.ran("claude-code") == 0


def test_a_run_that_is_not_driven_waits_for_nobody(tmp_path, monkeypatch):
    monkeypatch.setattr(live_driving, "wait", lambda *a, **k: pytest.fail("it waited"))
    w = _world(tmp_path, monkeypatch)
    assert w.host(_flow()).start()["outcome"] == "completed"
    assert graph.HostRun.__dataclass_fields__["live"].default is False
    assert live_driving.rows(w.run_dir) == [] and live_driving.waiting(w.run_dir) is None


# With nobody there to look, only the first step waits out the whole while: a run left alone is not
# held up at every one, and a look that did come sets it back.
def test_a_run_left_alone_is_held_up_once(tmp_path, monkeypatch):
    monkeypatch.setattr(live_driving, "CLAIM_SECONDS", 0.6)
    monkeypatch.setattr(live_driving, "ALONE_SECONDS", 0.05)
    took = []
    for n in range(3):
        t0 = time.monotonic()
        assert live_driving.wait(tmp_path, {"n": n, "at": f"s{n}"}) == "on"
        took.append(time.monotonic() - t0)
    assert took[0] >= 0.6 and max(took[1:]) < 0.5
    live_driving.log(tmp_path, {"at": "s2", "kind": "on", "words": "Fine."})
    t0 = time.monotonic()
    live_driving.wait(tmp_path, {"n": 4, "at": "s4"})
    assert time.monotonic() - t0 >= 0.6
