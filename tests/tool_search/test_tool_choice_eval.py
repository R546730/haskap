# tests/tool_search/test_tool_choice_eval.py
# Purpose: Measures how well Haskap's tool search serves the planner's choice of tools, on the
#   labelled requests of tests/fixtures/tool_search/plans.json, and checks it does not get worse:
#   each request's separate needs, each with its best skills (grade 2), acceptable ones (grade
#   1) and near-identical "siblings" that are wrong for it. It compares searching the whole
#   request as one query with searching each need on its own, ranked in the light of the whole
#   request (tool_search.search_needs, what search_tools does with `needs` and `request`).
# Used by: pytest (scripts/run_tests.py collects it). The keyword test runs everywhere (fast, no
#   model); the model test only where the search model is installed (slow; ./setup.sh install
#   tool-search). Nothing here asks a language model: the planner's own choice among the results
#   is measured by a planner-level run, on demand.
#
# Measures, each over the requests or needs it applies to:
#   completeness@k   every need of a request has a best or acceptable skill in its results
#                    (the whole request: its top 20; per need: each need's top 8);
#   ndcg@10          graded relevance of each need's ranking (best 2, acceptable 1);
#   best@1           a need's first result is one of its best skills (per need only);
#   sibling_first    of the needs that have siblings, the share whose sibling ranks above every
#                    right skill (lower is better).
# A skill counts by its entry and name exactly; a skill two packs both offer is listed under
# each where both are right.
# Research basis: ToolRet and COLT (Completeness@k), Re-Invoke (search per intent), SameCapRisk
# (sibling errors); see the selection report of 2026-12-12.

from __future__ import annotations

import json
import math

import pytest

from harness.haskap_agents import tool_search as ts
from harness.paths import harness_root
from harness.tool_search import runtime

PLANS = harness_root() / "tests" / "fixtures" / "tool_search" / "plans.json"
WHOLE_K, NEED_K = 20, 8


def _plans() -> list[dict]:
    return json.loads(PLANS.read_text(encoding="utf-8"))["requests"]


# Returns: Whether result row r is skill ref ("entry/skill"): by its entry and name exactly. A
#   skill two packs both offer is listed under each where both are right (the same name in
#   another pack can be another skill: HR's onboarding is not marketing's).
def _is(r: dict, ref: str) -> bool:
    entry, name = ref.split("/", 1)
    return r["skill"] == name and r["entry"] == entry


def _grade(r: dict, need: dict) -> int:
    if any(_is(r, x) for x in need.get("best") or []):
        return 2
    if any(_is(r, x) for x in need.get("ok") or []):
        return 1
    return 0


# Returns: nDCG@k of ranking rows for need (graded: best 2, acceptable 1).
def _ndcg(rows: list[dict], need: dict, k: int = 10) -> float:
    gains = [_grade(r, need) for r in rows[:k]]
    dcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))
    ideal = sorted([2] * len(need.get("best") or []) + [1] * len(need.get("ok") or []),
                   reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


# Returns: Whether a sibling of need ranks above every right skill in rows (a sibling first).
def _sibling_first(rows: list[dict], need: dict) -> bool:
    sib = [i for i, r in enumerate(rows)
           if any(_is(r, x) for x in need.get("siblings") or [])]
    right = [i for i, r in enumerate(rows) if _grade(r, need)]
    return bool(sib) and (not right or min(sib) < min(right))


# Returns: The measures of searching with ``search_fn`` (a tool_search.search-like function), for
#   requests ``plans``: {"whole": {...}, "split": {...}} as described above, and the counts.
def measure(plans: list[dict], search_fn, needs_fn) -> dict:
    out = {}
    for mode in ("whole", "split"):
        complete, ndcg, best1, sib, sib_n, needs_n = 0, 0.0, 0, 0, 0, 0
        for p in plans:
            needs = [n for n in p["needs"] if n.get("best")]
            if mode == "whole":
                rows = list(search_fn(p["request"], WHOLE_K))
                per = [rows for _ in needs]
            else:
                per = [g["results"] for g in needs_fn([n["need"] for n in needs], NEED_K,
                                                      p["request"])]
            complete += all(any(_grade(r, n) for r in rows) for rows, n in zip(per, needs))
            for rows, n in zip(per, needs):
                needs_n += 1
                ndcg += _ndcg(rows, n)
                best1 += bool(rows) and _grade(rows[0], n) == 2
                if n.get("siblings"):
                    sib_n += 1
                    sib += _sibling_first(rows, n)
        out[mode] = {"completeness": round(complete / len(plans), 4),
                     "ndcg@10": round(ndcg / needs_n, 4),
                     "best@1": round(best1 / needs_n, 4),
                     "sibling_first": round(sib / sib_n, 4) if sib_n else 0.0}
    out["requests"] = len(plans)
    return out


def _library_plans(skills) -> list[dict]:
    refs = {f"{s.entry}/{s.name}" for s in skills}
    keep = []
    for p in _plans():
        needs = []
        for n in p["needs"]:
            n = {**n, "best": [x for x in n.get("best") or [] if x in refs],
                 "ok": [x for x in n.get("ok") or [] if x in refs]}
            needs.append(n)
        if any(n["best"] for n in needs):
            keep.append({**p, "needs": needs})
    return keep


# The test set itself: every request has an id, a split and at least one need with best skills;
# every skill it names is one of the catalog's skills as its pinned source has it (a skill renamed
# or dropped upstream is found here). A skill its pack does not offer yet is still named where it
# is the right answer: search cannot return it, so it counts as missed, which is what it is.
def test_the_test_set_is_sound():
    from harness.tool_search import library

    plans = _plans()
    assert len(plans) >= 100 and len({p["id"] for p in plans}) == len(plans)
    assert {p["split"] for p in plans} <= {"dev", "held-out"}
    assert sum(p["split"] == "held-out" for p in plans) >= len(plans) // 5
    refs = {f"{e}/{r['name']}" for e, x in (library.read_skills().get("entries") or {}).items()
            for r in x.get("skills") or []}
    missing = sorted({x for p in plans for n in p["needs"]
                      for x in [*(n.get("best") or []), *(n.get("ok") or []),
                                *(n.get("siblings") or [])] if x not in refs})
    assert not missing, missing
    assert all(any(n.get("best") for n in p["needs"]) for p in plans)


# Keyword search (every installation has it): searching need by need covers every part of a job
# at least as often as searching the request whole, and none of the measures falls below what it
# was when the test set was made.
def test_keyword_search_need_by_need_covers_jobs(capsys):
    skills = ts.library_skills()
    plans = _library_plans(skills)
    got = measure(plans, lambda q, k: ts.search(q, k, embed=None, skills=skills),
                  lambda needs, k, req: ts.search_needs(needs, k, embed=None, skills=skills,
                                                        request=req))
    with capsys.disabled():
        print(f"\ntool choice, keyword search, {got['requests']} requests: "
              f"whole {got['whole']}, per need {got['split']}")
    assert got["split"]["completeness"] >= got["whole"]["completeness"]
    assert got["split"]["completeness"] >= KEYWORD_FLOOR["completeness"]
    assert got["split"]["ndcg@10"] >= KEYWORD_FLOOR["ndcg@10"]


# The same with the search model (where it is installed): the numbers a change to search, to the
# skills' written lines or to the catalog must not lower.
@pytest.mark.slow
@pytest.mark.skipif(runtime.find() is None,
                    reason="the search model is not installed here (./setup.sh install tool-search)")
def test_model_search_need_by_need_covers_jobs(tmp_path, capsys):
    from harness.tool_search import worker

    skills = ts.library_skills()
    plans = _library_plans(skills)
    embed, why = ts.model_embedder()
    assert embed is not None, why
    where = tmp_path / "index.json"
    try:
        ts.refresh(skills, embed, path=where)
        got = measure(plans, lambda q, k: ts.search(q, k, embed=embed, skills=skills, index=where),
                      lambda needs, k, req: ts.search_needs(needs, k, embed=embed, skills=skills,
                                                            index=where, request=req))
    finally:
        worker.close_all()
    with capsys.disabled():
        print(f"\ntool choice, search model, {got['requests']} requests: "
              f"whole {got['whole']}, per need {got['split']}")
    assert got["split"]["completeness"] >= got["whole"]["completeness"]


# What keyword search reached need by need (0.950 and 0.768, best@1 0.735, on 2026-12-13 once
# each need was ranked in the light of the whole request; 0.950 and 0.741, best@1 0.678, before;
# 0.857 and 0.686 before the labels were read again for PM Claude Skills' 1,386 skills): a floor
# that catches a change that makes it worse (raise it when search or the labels get better).
KEYWORD_FLOOR = {"completeness": 0.94, "ndcg@10": 0.76}
