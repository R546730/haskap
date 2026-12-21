# tests/host/test_replan.py
# Purpose: A run's plan changed part way (harness.host.replan): a step put in now or later, one left
#   out, one done again with why, one told to do something else or given another model; the goal, the
#   checks and the person's decision as they were; what has run never left out or changed; and each
#   change that cannot be made refused in plain words. On a plan's own workflow
#   (harness.haskap_agents.planner.plan_to_workflow).
# Used by: pytest (scripts/run_tests.py collects it), tests/host/test_live_driving.py (PLAN).

from __future__ import annotations

import pytest

from harness.haskap_agents.planner import plan_to_workflow
from harness.host import replan
from harness.host import workflow as hw

TASK = {"title": "Log in", "goal": "Users can log in again", "kill_criteria": ["no login"],
        "done_when": ["the login test passes"]}
STEPS = [{"n": 1, "entry": "codex", "entry_point": "change", "does": "Fix the bug", "uses": []},
         {"n": 2, "entry": "claude-code", "entry_point": "change", "does": "Write the docs", "uses": [1]},
         {"n": 3, "entry": "gitleaks", "entry_point": "scan", "does": "Look for secrets",
          "uses": [], "check": {"fail_at": "warning"}}]
PLAN = plan_to_workflow(TASK, STEPS)
ONE, TWO, THREE = "s1-codex", "s2-claude-code", "s3-gitleaks"
NODE = {"id": "add-trivy", "type": "entry", "entry": "trivy", "entry_point": "scan",
        "task": "Users can log in again\n\nThis step: Check the login code", "label": "Check the login code",
        "inputs": ["approve"], "workspace": "shared"}


def _replan(*changes, at=ONE, nxt=TWO, trail=(ONE,), wf=PLAN):
    out, route = replan.replan(wf, at=at, nxt=nxt, trail=list(trail), changes=list(changes))
    hw.parse(out)
    return out, route


def _node(wf, nid):
    return next(n for n in wf["nodes"] if n["id"] == nid)


def _order(wf, start):
    return replan.remaining(wf, start)


def test_what_is_left_and_the_plan_as_it_was():
    assert _order(PLAN, ONE) == [ONE, TWO, THREE] and _order(PLAN, THREE) == [THREE]
    assert replan.onward(PLAN, THREE) == "check"


# Two put in after the same step run in the order given, the second given the first's results.
def test_steps_put_in_after_the_same_one_run_in_the_order_given():
    look, mend = {**NODE, "id": "add-look"}, {**NODE, "id": "add-mend"}
    wf, route = _replan({"kind": "add", "node": look}, {"kind": "add", "node": mend, "after": ONE})
    assert route == "add-look" and _order(wf, route) == ["add-look", "add-mend", TWO, THREE]
    assert _node(wf, "add-mend")["inputs"] == ["approve", ONE, "add-look"]
    wf, route = _replan({"kind": "add", "node": look, "after": TWO},
                        {"kind": "add", "node": mend, "after": TWO})
    assert route == TWO and _order(wf, route) == [TWO, "add-look", "add-mend", THREE]


# Put in after a step that has run, a step comes right now: behind the run it would never be reached
# (seen live: a test asked for after the checks did not pass).
def test_a_step_put_in_after_one_that_has_run_comes_now():
    wf, route = _replan({"kind": "add", "node": NODE, "after": THREE}, at="check", nxt="not-passed",
                        trail=(ONE, TWO, THREE, "check"))
    assert route == "add-trivy" and replan.onward(wf, "add-trivy") == "check"
    wf, route = _replan({"kind": "add", "node": NODE, "after": ONE}, at=TWO, nxt=THREE, trail=(ONE, TWO))
    assert route == "add-trivy" and _order(wf, route) == ["add-trivy", THREE]
    # One done again is to come: the step put in after it waits for it.
    wf, route = _replan({"kind": "redo", "step": ONE, "note": "Smaller"},
                        {"kind": "add", "node": NODE, "after": ONE})
    assert route == ONE and _order(wf, route) == [ONE, "add-trivy", TWO, THREE]


def test_a_step_is_put_in_right_now():
    wf, route = _replan({"kind": "add", "node": NODE})
    assert route == "add-trivy" and _order(wf, route) == ["add-trivy", TWO, THREE]
    # Taken on a later round too, checked and decided on with the rest, given what came before.
    assert _order(wf, ONE) == [ONE, "add-trivy", TWO, THREE]
    assert "add-trivy" in _node(wf, "check")["of"] and "add-trivy" in _node(wf, "approve")["of"]
    assert _node(wf, "add-trivy")["inputs"] == ["approve", ONE]
    # Its failure ends the run as any step's does, never as completed.
    ways = [(e["to"], e.get("when")) for e in wf["edges"] if e["from"] == "add-trivy"]
    assert ways == [(TWO, ["completed"]), ("blocked", [])] or ways == [(TWO, ["completed"]), ("blocked", None)]
    assert wf["max_steps"] > PLAN["max_steps"] and PLAN["nodes"][0]["id"] == ONE
    assert not any(n["id"] == "add-trivy" for n in PLAN["nodes"]), "the plan given is not changed"


def test_a_step_is_put_in_later_and_two_of_one_name():
    wf, route = _replan({"kind": "add", "node": NODE, "after": TWO}, {"kind": "add", "node": NODE})
    assert route == "add-trivy-2"
    assert _order(wf, route) == ["add-trivy-2", TWO, "add-trivy", THREE]


def test_a_step_is_left_out():
    wf, route = _replan({"kind": "drop", "step": TWO})
    assert route == THREE and _order(wf, ONE) == [ONE, THREE]
    assert not any(TWO in (n.get("of") or []) + (n.get("inputs") or []) for n in wf["nodes"])
    # The first one: a later round starts at the next.
    wf, _ = _replan({"kind": "drop", "step": THREE})
    assert replan.onward(wf, TWO) == "check"


def test_a_step_is_done_again_with_why():
    wf, route = _replan({"kind": "redo", "step": ONE, "note": "Keep the old cookie name."},
                        at=TWO, nxt=THREE, trail=(ONE, TWO))
    assert route == ONE and _order(wf, route) == [ONE, TWO, THREE]
    assert _node(wf, ONE)["task"].endswith("This step is done again: Keep the old cookie name.")
    assert TWO in _node(wf, ONE)["inputs"]


def test_a_failed_step_is_done_again_or_another_put_in_its_place():
    _wf, route = _replan({"kind": "redo", "step": ONE, "note": "The test runner is pytest."},
                         nxt="blocked")
    assert route == ONE
    wf, route = _replan({"kind": "add", "node": NODE}, nxt="blocked")
    assert route == "add-trivy" and _order(wf, route) == ["add-trivy", TWO, THREE]


def test_after_checks_that_did_not_pass_a_step_mends_it_and_they_run_again():
    wf, route = _replan({"kind": "add", "node": NODE}, at="check", nxt="not-passed",
                        trail=(ONE, TWO, THREE, "check"))
    assert route == "add-trivy" and replan.onward(wf, "add-trivy") == "check"
    assert replan.onward(wf, THREE) == "check"


def test_a_step_still_to_run_does_something_else():
    wf, route = _replan({"kind": "change", "step": TWO, "does": "Write the release notes",
                         "model": "chatgpt/gpt-6-luna"})
    n = _node(wf, TWO)
    assert route == TWO and n["label"] == "Write the release notes" and n["model"] == "chatgpt/gpt-6-luna"
    assert n["task"] == ("Users can log in again\n\nThis step: Write the release notes\n\n"
                         "A finished result shows: the login test passes")


@pytest.mark.parametrize("change,why", [
    ({"kind": "drop", "step": ONE}, "has run already"),
    ({"kind": "change", "step": ONE, "does": "x"}, "has run already"),
    ({"kind": "change", "step": TWO}, "say what the step does now"),
    ({"kind": "redo", "step": TWO, "note": "x"}, "has not run yet"),
    ({"kind": "redo", "step": ONE}, "do differently"),
    ({"kind": "drop", "step": "check"}, "not a step of this plan"),
    ({"kind": "drop", "step": "approve"}, "not a step of this plan"),
    ({"kind": "add", "node": {"id": "x", "type": "person"}}, "needs an entry or an agent"),
    ({"kind": "add", "node": NODE, "after": "nope"}, "not a step of this plan"),
    ({"kind": "add", "node": NODE, "after": "approve"}, "nothing is put in after"),
    ({"kind": "swap"}, "is not a change")])
def test_what_cannot_be_done_is_said(change, why):
    with pytest.raises(replan.ReplanError, match=why):
        _replan(change)


def test_one_redo_at_a_time_and_never_the_only_step_left_out():
    with pytest.raises(replan.ReplanError, match="one step again at a time"):
        _replan({"kind": "redo", "step": ONE, "note": "a"}, {"kind": "redo", "step": ONE, "note": "b"})
    one = plan_to_workflow(TASK, STEPS[:1])
    with pytest.raises(replan.ReplanError, match="only step"):
        _replan({"kind": "drop", "step": ONE}, wf=one, trail=())
