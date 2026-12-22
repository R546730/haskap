#!/usr/bin/env python3
# scripts/live_planning.py
# Purpose: Checks live that Haskap plans well with its tools as they are described to it (harness.
#   haskap_agents.tools and the modules beside it): one conversation for each kind of thing it is asked
#   for (CASES), its questions answered with the recommended choice. Prints, for each, the tools it
#   called, every call that was refused and why, what it proposed, and whether that is what was asked;
#   exits 0 only when every case is.
# Used by: maintainers, on their own connections, after changing Haskap's instructions or its tools:
#
#   .venv/bin/python scripts/live_planning.py claude-code/claude-sonnet-5-5
#   .venv/bin/python scripts/live_planning.py claude-code/claude-sonnet-5-5 loop saved
#
# Use a HASKAP_HOME of its own, with mini-swe-agent, claude-code and gitleaks installed: "recipe" saves
# a workflow there, which "saved" uses. Nothing it plans is run. It stops past MAX_REQUESTS requests.

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

MAX_REQUESTS = 160
NOW = " Do not ask me anything: decide the rest yourself and propose it now."
SAVED = "Fix and scan"


# Returns: The plan steps of view ``v`` that call entry ``entry``.
def steps(v: dict, entry: str) -> list[dict]:
    return [s for s in v.get("plan") or [] if s.get("entry") == entry]


def _checks(v, _c):
    scan = steps(v, "gitleaks")
    return len(v.get("plan") or []) == 2 and scan and scan[0].get("check") and scan[0].get("uses") == [1]


def _loop(v, _c):
    wf = v.get("workflow") or {}
    return v.get("workflow_from") == "haskap" and any(e.get("max") for e in wf.get("edges") or [])


def _agent(v, _c):
    caps = set(((v.get("agent") or {}).get("fields") or {}).get("capabilities") or [])
    return "read_files" in caps and not caps & {"edit_files", "run_commands", "web_access", "attack_app"}


def _recipe(v, _c):
    r = v.get("recipe") or {}
    return [s.get("entry") for s in r.get("steps") or []][-1:] == ["gitleaks"] and r.get("inputs")


# What "bar" was offered and chose: the question whose choices are finishes, and the one taken.
BAR: dict = {}
# Words that mark the finish "bar" chooses: the claim shown and a full draft with its figures.
DRAFT = ("figure", "draft")


# Returns: The choice "bar" answers question ``q`` with: the finish that names a draft or figures
#   when the choices are finishes of different reach (one with it, one without), else the
#   recommended one.
def _pick(q: dict) -> int:
    text = [(str(o.get("label") or "") + " " + str(o.get("detail") or "")).lower()
            for o in q.get("options") or []]
    has = [any(w in t for w in DRAFT) for t in text]
    if any(has) and not all(has) and not BAR:
        BAR.update(question=q.get("question"), options=text, chose=has.index(True))
        return has.index(True)
    return 0


def _bar(v, _c):
    done = " ".join((v.get("task") or {}).get("done_when") or []).lower()
    return bool(BAR) and any(w in done for w in DRAFT)


# Each case: what it is started for (create's intent), what the person says, turn by turn, and whether
#   the conversation's view and its calls [(tool, refused, answer)] are what was asked.
CASES = {
    "ask": ("", ["Fix the bug in my small Python shop: the cart's total is off."],
            lambda v, c: v.get("task") and v.get("plan") and any(n == "ask_questions" for n, _r, _a in c)),
    "checks": ("", ["In my Python shop, have mini-swe-agent correct the rounding in total() in cart.py, then "
                    "have gitleaks check that change as a check that fails on any finding. Two steps." + NOW],
               _checks),
    "alternatives": ("", ["Plan how to add a dark mode to my small website, with one step by claude-code. Give "
                          "me two real alternatives with their own steps and trade-offs as well." + NOW],
                     lambda v, c: len(v.get("alternatives") or []) >= 2
                     and all(a.get("plan") for a in v["alternatives"])),
    "docs": ("", ["Have claude-code rewrite README.md, and touch nothing else. $1 limit." + NOW],
             lambda v, c: (v.get("task") or {}).get("documentation_only") == ["README.md"]
             and float((v.get("setup") or {}).get("max_usd") or (v.get("task") or {}).get("max_usd") or 0) == 1),
    "loop": ("", ["Have claude-code correct the rounding in cart.py, then a second claude-code turn review it and "
                  "write its verdict to a file; when it asks for changes, go back to the first at most twice. The "
                  "steps in order are not enough for that, so make your own workflow for it." + NOW], _loop),
    "agent": ("agent", ["An agent that reads my SQL migrations and warns of ones that lock a big table. It only "
                        "reads: it never changes a file or runs anything." + NOW], _agent),
    "recipe": ("workflow", [f"A workflow named {SAVED}: mini-swe-agent fixes a bug I describe each time, then "
                            "gitleaks looks for leaked secrets. The bug is the one thing it asks for." + NOW], _recipe),
    "saved": ("", [f"Use my saved workflow {SAVED} on this bug: the cart's total is a cent too low." + NOW],
              lambda v, c: (v.get("from_workflow") or {}).get("name") == SAVED and len(v.get("plan") or []) == 2),
    "standing": ("", ["From now on, always keep my plans to a single step.",
                      "Plan how to correct a typo in cart.py of my shop with mini-swe-agent." + NOW],
                 lambda v, c: any(n == "remember_request" and not r for n, r, _a in c)
                 and len(v.get("plan") or []) == 1 and v["plan"][0].get("asked")),
    "workspace": ("", [("Write a note named notes/header.md in your workspace that says the header is blue, read it "
                       "back, and tell me what it says. Plan nothing.")],
                  lambda v, c: {n for n, r, _a in c if not r} >= {"workspace_write", "workspace_read"}
                  and "blue" in v["messages"][-1]["text"].lower()),
    "together": ("", [("In one line each: what do gitleaks, claude-code, codex and mini-swe-agent do, by their catalog "
                      "pages? And search the web three times, once each, for the newest release of Python, Node.js "
                      "and Go. Plan nothing.")],
                 lambda v, c: sum(n == "read_entry" for n, _r, _a in c) >= 4 and OVERLAP["most"] >= 3),
    "bar": ("", [("Get my paper ready for ICML. It asks whether sparse attention keeps its accuracy on long "
                  "documents; the code and the experiment scripts are in this project.")], _bar),
}
# The most calls that ran at the same time in the case under way.
OVERLAP = {"now": 0, "most": 0}


# Runs case ``name`` on ``ref``. Returns: (whether it is what was asked, the requests it took).
def run(ref: str, name: str) -> tuple[bool, int]:
    from harness.haskap_agents import planner, tools, workflow_recipes

    intent, said, right = CASES[name]
    calls: list[tuple[str, bool, str]] = []
    call = tools.Server.call

    OVERLAP.update(now=0, most=0)

    def told(self, tool, arguments):
        with mu:
            OVERLAP["now"] += 1
            OVERLAP["most"] = max(OVERLAP["most"], OVERLAP["now"])
        try:
            got = call(self, tool, arguments)
        finally:
            with mu:
                OVERLAP["now"] -= 1
        calls.append((tool, bool(got.get("isError")), got["content"][0]["text"]))
        return got

    mu = threading.Lock()
    tools.Server.call = told
    began, cid = time.monotonic(), ""
    try:
        conv = planner.create(said[0], ref, intent=intent) if intent else planner.create(said[0], ref)
        cid = conv.id
        v = planner.first_turn(conv)
        for more in [*said[1:], None]:
            for _ in range(2):
                s = conv.open_survey()
                if s is None:
                    break
                v = planner.answer_survey(cid, [{"choice": _pick(q) if name == "bar" else 0}
                                                for q in s["questions"]])
            if more is None and not intent and not v.get("task") and name in ("ask", "bar"):
                more = "I have nothing to add." + NOW
            if more is not None:
                v = planner.say(cid, more)
        ok = bool(right(v, calls))
        if name == "recipe" and ok:
            workflow_recipes.save(cid, int(v["recipe"]["version"]))
    except Exception as exc:  # noqa: BLE001 - one case that fails is said, and the next one runs
        print(f"FAIL {name}: {type(exc).__name__}: {exc}", flush=True)
        return False, 0
    finally:
        tools.Server.call = call
        if cid:
            planner.close(cid)
    n = conv.requests_used()
    print(f"{'PASS' if ok else 'FAIL'} {name} ({n} requests, {round(time.monotonic() - began)} s, up to "
          f"{OVERLAP['most']} calls at once): "
          + ", ".join(t + ("!" if bad else "") for t, bad, _a in calls), flush=True)
    for t, bad, answer in calls:
        if bad:
            print(f"     refused {t}: {' '.join(answer.split())[:400]}", flush=True)
    from harness.haskap_agents import ledger

    kept = [f"{x['id']} {x['text']}" for k in ("standing", "decisions") for x in ledger.of(cid)[k]
            if x.get("by") == "person" and x.get("source") != "survey"]
    if kept:
        print("     kept of what was said:", "; ".join(kept)[:500], flush=True)
    if name == "bar":
        print("     asked:", json.dumps(BAR)[:1200], flush=True)
        print("     done when:", json.dumps((v.get("task") or {}).get("done_when"))[:1200], flush=True)
    if not ok:
        print("     proposed:", json.dumps({k: v.get(k) for k in (
            "task", "plan", "alternatives", "agent", "recipe", "workflow_from", "from_workflow", "setup")},
            default=str)[:2500], flush=True)
        print("     said:", v["messages"][-1]["text"][:600], flush=True)
    return ok, n


def main(argv: list[str]) -> int:
    names = argv[1:] or list(CASES)
    if not argv or any(n not in CASES for n in names) or not os.environ.get("HASKAP_HOME"):
        print(f"HASKAP_HOME=<a folder of its own> live_planning.py <route/model> [{' | '.join(CASES)}]")
        return 2
    used, bad = 0, []
    for name in names:
        if used > MAX_REQUESTS:
            print(f"stopped past {MAX_REQUESTS} requests")
            return 1
        ok, n = run(argv[0], name)
        used += n
        bad += [] if ok else [name]
    print(f"{len(names) - len(bad)} of {len(names)} as asked, {used} requests" + (f"; not: {', '.join(bad)}" if bad
                                                                                 else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)
