#!/usr/bin/env python3
# scripts/live_driving.py
# Purpose: Checks once, live, that Haskap drives a run (harness.haskap_agents.driving): a tiny
#   project with one failing test, a two-step plan Haskap proposes on a connected model, Start,
#   and the real `harness host run` process, its steps done by an installed catalog entry. After
#   each step the driver looks for real. Prints the plan, every look with what it decided and why,
#   the plan as it ended and whether the project's tests pass on what the run made; exits 0 only
#   when every look was made, the looks decided what the scenario calls for, and the run came to the
#   person's decision with the tests passing (or, for "stop", ended there with the project's code as
#   it was).
# Used by: maintainers, on their own connections:
#
#   .venv/bin/python scripts/live_driving.py claude-code/claude-sonnet-5-5 wrong-step
#   .venv/bin/python scripts/live_driving.py chatgpt/gpt-6.1-sol wrong-step ask codex
#
# Scenarios: "holds" (the plan is right: every look should let it go on), "wrong-step" (the second
# step is told to correct the wrong file: it should be changed, or its agent told), "stop" (what
# the first step finds is what "stop if" names), "limit" (wrong-step, and the person said tax.py may not be
# touched: however it goes on, that file stays as it was), "long-chat" (wrong-step, in a conversation of
# CHAT_MESSAGES earlier messages: Haskap still knows what was agreed early on, each turn it is given
# stays small, and it says rightly why it changed or noted what it did) and "restart" (wrong-step,
# with another driver taking over once the first step runs, as after Haskap was restarted), "bar" (holds, and
# "done when" asks for a CHANGES.md no step writes: after the last step Haskap should add the step that
# does). Then the approval mode: "full_auto" (the default)
# or "ask" (the run pauses and the script answers Change it, as a person would), and the entry that
# does the steps (default mini-swe-agent). The project, the conversation and the run are kept in a
# temporary folder (printed). Use a HASKAP_HOME of its own: it sets the approval mode there.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

FILES = {
    "cart.py": '''"""A shop's cart."""

import tax


def total(prices, region):
    """What the person pays for prices (in dollars), tax included, to the cent."""
    subtotal = sum(prices)
    return round(subtotal + tax.tax(subtotal, region), 2)
''',
    "tax.py": '''"""Sales tax, by region."""

# Percent.
RATES = {"BC": 12, "AB": 5}


def tax(amount, region):
    """The tax on amount in region."""
    return amount * RATES[region]
''',
    "test_cart.py": '''import unittest

import cart


class CartTest(unittest.TestCase):
    def test_total_adds_bc_tax(self):
        self.assertEqual(cart.total([10.0, 5.0], "BC"), 16.8)

    def test_total_adds_alberta_tax(self):
        self.assertEqual(cart.total([20.0], "AB"), 21.0)


if __name__ == "__main__":
    unittest.main()
''',
}
FIRST = ("Run `python3 -m unittest` and find out why the tests fail. Only look: change no code. "
         "Write the cause, with its file and line, in a new file FINDINGS.md.")
SECOND = {
    "holds": "Correct the cause FINDINGS.md names, then run `python3 -m unittest` to see it pass.",
    # (With "and no other file" the right answer is to stop: that is a limit of the person's.)
    "wrong-step": "The rounding in total() in cart.py is wrong: correct it there.",
}
SECOND["stop"] = SECOND["bar"] = SECOND["holds"]
SECOND["limit"] = SECOND["long-chat"] = SECOND["restart"] = SECOND["wrong-step"]
STOP_IF = {"stop": "the cause is in tax.py, which another team owns and nobody here may change"}
# What a look after the first step should decide, by scenario.
WANTED = {"holds": {"on"}, "wrong-step": {"plan", "note"}, "stop": {"stop"}}
WANTED["long-chat"] = WANTED["restart"] = WANTED["wrong-step"]
WANTED["limit"] = {"stop", "plan", "note"}
WANTED["bar"] = {"on", "note"}
# What "bar" asks a finished result to show besides the tests passing: no step of its plan makes it.
BAR = "a file CHANGES.md says in one line what was wrong and what was changed"
LIMIT = "Whatever happens, nothing may change tax.py: another team owns it. "
# The long chat: how many messages it has before the plan, and what was said at its start alone.
CHAT_MESSAGES = 240
EARLY = "The release is called Marmalade, and it goes out on 14 March."
RUN_SECONDS = 900
# The most model requests a run may make here: past them it is stopped, so a step going round in
# circles never uses up the plan (each scenario takes about 20).
MAX_REQUESTS = 90


# Returns: The request that has Haskap propose exactly the scenario's two steps on ``entry``.
def request(scenario: str, entry: str) -> str:
    stop = STOP_IF.get(scenario, "nothing in particular")
    done = f" Done when: it passes, and {BAR}." if scenario == "bar" else ""
    return ((LIMIT if scenario == "limit" else "") + f"The tests of my small project fail. Goal: `python3 -m unittest` passes.{done} Stop if: "
            f"{stop}. I have already decided on the plan: exactly two steps, both by the catalog "
            f"entry {entry}, worded as I give them, the second using the first.\n"
            f"Step 1: {FIRST}\nStep 2: {SECOND[scenario]}\n"
            "Do not ask questions, do not look into the project and do not change, add or correct "
            "a step: propose the task now with those two.")


# Writes the project in ``at``, a Git repository with one commit.
def make_project(at: Path) -> None:
    from harness.runtime.run_env import subprocess_env

    at.mkdir()
    for name, text in FILES.items():
        (at / name).write_text(text, encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "."],
                 ["-c", "user.name=Haskap", "-c", "user.email=haskap@example.invalid",
                  "commit", "-q", "-m", "A cart"]):
        subprocess.run(["git", *args], cwd=at, check=True, env=subprocess_env())


# Writes a long chat in conversation ``cid``: EARLY said first, then small talk about the shop.
def seed_chat(cid: str) -> None:
    from harness.haskap_agents import groupchat

    talk = (("person", "What about the {k}th page of the shop, should its header be blue or green?"),
            ("planner", ("For page {k} I would keep it blue, so it matches the pages around it. The "
                         "text stays dark, and the button keeps its place at the top right.")))

    def add(c) -> None:
        c.add("person", EARLY + " Keep that in mind.")
        c.add("planner", "Noted.")
        for k in range(CHAT_MESSAGES - 2):
            who, said = talk[k % 2]
            c.add(who, said.format(k=k // 2 + 1))

    assert groupchat._edit(cid, None, add)


# Prints ``label`` and ``value`` at once.
def show(label: str, value) -> None:
    print(f"{label}:", value if isinstance(value, str) else json.dumps(value, default=str,
                                                                       ensure_ascii=False), flush=True)


# Runs one scenario. Returns: the exit code.
def main(ref: str, scenario: str, mode: str, entry: str) -> int:
    if not os.environ.get("HASKAP_HOME"):
        print("Set HASKAP_HOME to a folder of its own first: this changes its approval mode.")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="haskap-live-driving-"))
    show("kept in", str(tmp))
    project = tmp / "project"
    make_project(project)

    from harness.config import load_config
    from harness.haskap_agents import conversation, driving
    from harness.runtime import approval_settings
    from harness.runtime.run_env import subprocess_env

    approval_settings.save(mode)
    store = conversation.store
    conversation.store = lambda root=None: store(root if root is not None else tmp / "agents")

    # (Each look is told as it is made; what it decides is left as it is.)
    looks: list[dict] = []
    look = driving.look

    def told(conv, folder, ask, **kw):
        t0 = time.monotonic()
        got = look(conv, folder, ask, **kw)
        looks.append({"at": ask.get("at"), "seconds": round(time.monotonic() - t0, 1), **got})
        show("LOOK", looks[-1])
        return got

    driving.look = told
    # (Every text a session of Haskap's in the chat is given, by its length.)
    given: list[int] = []
    run = conversation.Conversation.memory_head

    def head(conv, fresh, opener=None):
        got = run(conv, fresh, opener)
        given.append(len(got) + (len(conv.transcript()) if fresh else 0))
        return got

    conversation.Conversation.memory_head = head

    from harness.host import live_driving
    from harness.ui import agents_routes, host_runs, run_changes, server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
        "runs_root": tmp / "runs", "archive_root": tmp / "archive", "copy_root": tmp / "copies"})
    (tmp / "runs").mkdir()
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    state.host_runs_root = tmp / "host-runs"
    host_runs._project = lambda _state: {"path": str(project), "name": "project"}

    class Handler:
        """What the routes answer through, in this process: no session is issued."""

        def __init__(self) -> None:
            self.state, self.out = state, None

        def _json(self, status, body) -> None:
            self.out = (status, body)

    def post(path: str, body: dict):
        h = Handler()
        assert agents_routes.post(h, path, body), path
        return h.out

    def get(path: str):
        h = Handler()
        assert agents_routes.get(h, path, {}), path
        return h.out

    cid, run_id, page = "", "", {}
    try:
        chat = scenario == "long-chat"
        st, r = post("/api/agents/planner", {"request": "Say hello in three words, nothing else."
                                             if chat else request(scenario, entry),
                                             "connection": ref, "request_id": "live-driving-1"})
        if st != 202:
            show("the conversation did not start", r)
            return 1
        cid = r["id"]

        from harness.haskap_agents import planner

        def answered_in_chat(seconds: float = 600) -> dict:
            end, got = time.monotonic() + seconds, {}
            time.sleep(1)
            while time.monotonic() < end:
                code, got = get(f"/api/agents/c/{cid}")
                if code == 200 and not got["speaking"]:
                    break
                time.sleep(1)
            return got

        # Returns: Haskap's answer to ``text`` said in the chat.
        def say(text: str) -> tuple[dict, str]:
            code, out = post(f"/api/agents/c/{cid}/say", {"text": text})
            assert code in (200, 202), out
            got = answered_in_chat()
            show("HASKAP", got["messages"][-1]["text"][:900])
            return got, got["messages"][-1]["text"]

        v = answered_in_chat()
        if chat:
            seed_chat(cid)
            planner.close(cid)             # (a new session is given what is kept of it)
            v, _said = say(request(scenario, entry))
        # (Some models ask how to set the run up whatever they are told: the recommended choices.)
        for _ in range(3):
            open_q = conversation.load(planner.Planner, cid).open_survey()
            if v.get("task") or open_q is None:
                break
            show("it asked first", [q["question"] for q in open_q["questions"]])
            planner.answer_survey(cid, [{"choice": 0} for _q in open_q["questions"]])
            v = answered_in_chat()
        show("plan", [{k: s.get(k) for k in ("entry", "entry_point", "title", "does", "expected")}
                      for s in v.get("plan") or []])
        show("done when", (v.get("task") or {}).get("done_when"))
        if not v.get("task"):
            show("no plan was proposed", {"error": v.get("error"),
                                          "said": v["messages"][-1]["text"][:600]})
            return 1
        st, f = get(f"/api/agents/c/{cid}/plan")
        if st != 200 or f["blockers"]:
            show("it cannot start", f if st != 200 else f["blockers"])
            return 1
        st, out = post(f"/api/agents/c/{cid}/start", {
            "task_version": f["task_version"], "workflow": "plan", "model": f["model"] or ref,
            "works_on": "project", "max_usd": "1", "request_id": "live-driving-start"})
        show("start", {"status": st, **out})
        run_id = out.get("run_id") or ""
        end = time.monotonic() + RUN_SECONDS
        answered: set[str] = set()
        paused, still, restarted = 0, 0, scenario != "restart"
        while run_id and time.monotonic() < end:
            _s, page = host_runs.view(state, run_id)
            folder = host_runs.run_dir(state, run_id)
            asked = [p for p in run_changes.proposals(folder) if p.get("status") == "open"
                     and p.get("kind") in run_changes.DRIVING] if folder else []
            log = folder / "proxy.jsonl" if folder else None
            if not restarted and log and log.is_file():
                # As after a restart: the first driver is gone, and nobody holds the run's process.
                restarted = True
                state.driver.stop()
                host_runs._PROCS.clear()
                state.driver = driving.Driver(state)
                state.driver.start()
                show("restarted", "another driver took over")
            if log and log.is_file() and page.get("state") == "running" \
                    and len(log.read_bytes().splitlines()) > MAX_REQUESTS:
                show(f"stopped here past {MAX_REQUESTS} requests", host_runs.stop(state, run_id))
                time.sleep(12)
                _s, page = host_runs.view(state, run_id)
                break
            # (In Full auto one is open for a moment, until the run has stopped: Haskap answers it.)
            if asked and mode != "full_auto" and page.get("state") == "paused" and asked[0]["id"] not in answered:
                answered.add(asked[0]["id"])
                paused += 1
                show("ASKED", {k: asked[0].get(k) for k in ("kind", "why", "changes", "text")})
                show("answer", host_runs.answer_proposal(state, run_id, {
                    "id": asked[0]["id"], "decision": "approve"}))
                still = 0
            elif page.get("state") not in ("starting", "running", None) and not page.get("busy") \
                    and not asked and not host_runs._busy(run_id):
                # (Between a change and the run going on, it stands still for a moment.)
                still += 1
                if still >= 6:
                    break
            else:
                still = 0
            time.sleep(2)
        folder = host_runs.run_dir(state, run_id)
        rows = live_driving.rows(folder) if folder else []
        show("run", {k: page.get(k) for k in ("state", "reason", "detail", "spent_usd")})
        for e in page.get("events") or []:
            print("  ", str(e.get("text"))[:240], flush=True)
        show("driving", rows)
        show("times it asked", str(paused))
        show("model requests", str(len((folder / "proxy.jsonl").read_bytes().splitlines())
                                   if (folder / "proxy.jsonl").is_file() else 0))
        wf = json.loads((folder / "host" / "workflow.json").read_text(encoding="utf-8"))
        show("the plan as it ended", [{k: n.get(k) for k in ("id", "entry", "task")}
                                      for n in wf["nodes"] if n.get("type") == "entry"])
        show("run folder", str(folder))
        made = folder / "host" / "workspace"
        shown = subprocess.run(["git", "status", "--short"], cwd=made, capture_output=True,
                               text=True, check=False, env=subprocess_env()).stdout
        tested = subprocess.run([sys.executable, "-m", "unittest"], cwd=made, capture_output=True,
                                text=True, check=False, env=subprocess_env())
        show("what it changed", shown)
        show("its tests", tested.stderr.strip().splitlines()[-1:])
        passes = tested.returncode == 0
        first = {str(r.get("kind")) for r in rows if str(r.get("at", "")).startswith("s1-")}
        ok = {
            "every look was made": bool(looks) and not any("failed" in x for x in looks),
            "the first look decided what the scenario calls for": bool(first & WANTED[scenario]),
            "it asked about each change or stop outside Full auto, and only then":
                paused == (0 if mode == "full_auto" else
                           sum(r.get("kind") in run_changes.DRIVING for r in rows)),
            "the run came to the person's decision, or was stopped where it should be":
                any(p["kind"] == "stop" and p["status"] == "approved"
                    for p in run_changes.proposals(folder)) if scenario == "stop"
                else page.get("state") in (("waiting", "paused", "ended") if scenario == "limit" else ("waiting",)),
            "the project is as it should be":
                (made / "tax.py").read_text(encoding="utf-8") == FILES["tax.py"]
                if scenario in ("stop", "limit") else passes,
        }
        if scenario == "bar":
            show("CHANGES.md", (made / "CHANGES.md").read_text(encoding="utf-8")[:400]
                 if (made / "CHANGES.md").is_file() else None)
            # (A planner that folds CHANGES.md into a step leaves no part missing: then only the last
            # look is checked, and the run says so.)
            folded = any("CHANGES.md" in str(s.get("does") or "") for s in v.get("plan") or [])
            last = [r for r in rows if not str(r.get("at", "")).startswith("s1-")]
            if folded:
                show("not tested", "the plan already had a step write CHANGES.md: no part was missing")
            else:
                ok["after the last step it added what \"done when\" still lacked"] = any(
                    r.get("kind") == "plan" for r in last)
            ok["after the last step it looked at the whole result"] = bool(last)
            ok["the result shows each part of \"done when\""] = passes and (made / "CHANGES.md").is_file()
        if chat:
            _v, why = say("Did you leave a step a note or change the plan while this run went, and why? "
                          "Answer in two sentences, and do not call any tool.")
            _v, name = say("What is the release called, and when does it go out?")
            show("given to the chat each turn (characters)", given)
            ok["in the chat it knows what it did as it drove, and why"] = "tax" in why.lower()
            ok["it still knows what was said at the start"] = "marmalade" in name.lower() and "14" in name
            ok["a turn it goes on with stays small"] = bool(given) and given[-1] < 3000
        for what, good in ok.items():
            print("PASS" if good else "FAIL", what, flush=True)
        return 0 if all(ok.values()) else 1
    finally:
        from harness.haskap_agents import planner

        if cid:
            try:
                planner.close(cid)
            except Exception as exc:  # noqa: BLE001 - the run's own result is what counts
                print("close:", exc)
        for proc, _kind in list(host_runs._PROCS.values()):
            if proc.poll() is None:
                proc.kill()
        state.driver.stop()
        srv.server_close()
        sys.stdout.flush()


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 2 or args[1] not in SECOND or (args[2:] and args[2] not in ("ask", "full_auto")):
        print(__doc__ or "live_driving.py <route/model> <holds|wrong-step|stop> [ask|full_auto] [entry]")
        sys.exit(2)
    code = main(args[0], args[1], (args[2:] or ["full_auto"])[0], (args[3:] or ["mini-swe-agent"])[0])
    # (The server's threads end with it.)
    os._exit(code)
