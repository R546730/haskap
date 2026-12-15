# harness/ui/search_settings_view.py
# Purpose: Settings, Models, Web search: the plan web searches go through (Automatic, or a connected
#   plan), with a plan its provider refused search on and why; and which agent profiles search.
# Used by: harness.ui.server (GET and POST /api/web-search, drawn by page/search.js searchPlanRow;
#   capable_profiles for the profiles' list).
#
# The choice is kept as harness.runtime.search_settings' "fallback" and applied by
# harness.entries.search_service.route_for: the chosen plan searches for every run, whatever plan
# the run's model is on, while it can search; else Automatic. Reads local records only; saving
# sends nothing to any provider and starts no search.

from __future__ import annotations

from harness.providers.search import routes
from harness.runtime import search_settings


# Returns the ids of the agent profiles whose role can be given web search: profiles
# whose catalogue base profile lists the web_search tool or has exec.web_when_allowed.
def capable_profiles() -> set[str]:
    from harness import catalog as cat_mod
    from harness.runtime import agent_profiles as ap

    cat = cat_mod.catalog()
    out: set[str] = set()
    for p in ap.PROFILES:
        base = cat.profiles.get(p.variant_of or p.id)
        if base is not None and ("web_search" in base.tools or base.exec.web_when_allowed):
            out.add(p.id)
    return out


# Returns: The line of plan ``conn``, its provider having refused search on it: who and which plan, the
#   provider's own words, and what Check again does.
def _refused_line(conn: str, name: str) -> str:
    from harness.providers.search import refusals
    from harness.ui.words import tr

    said = refusals.own_words(str((refusals.current(conn) or {}).get("reason") or "")).rstrip(".")
    return " ".join(x for x in (
        tr("{who} refused web search on your {plan} plan.", who=refusals.who(conn), plan=name),
        f"({said})" if said else "", tr("Check again sends one search.")) if x)


# Returns: {"chosen" ("" for Automatic), "plans" ([{"id", "name" ("ChatGPT"), "available",
#   "search" (when its provider refused search: search_view.card, its line naming the plan; else
#   None)}]: each connected plan that has web search, and the chosen one), "uses" (the plans a
#   search can go through now, by name), "notice" (a saved value that could not be used; "")}.
#   rts are the connections (default accounts.routes()).
def view(rts=None) -> dict:
    from harness.entries import search_service
    from harness.providers import accounts, plan_names
    from harness.ui import search_view

    rts = accounts.routes() if rts is None else rts
    choice = search_service.plan_choice(rts)
    rows = []
    for c in routes.SUBSCRIPTION_ROUTES:
        r = routes.route_for(c, rts)
        if r.status == routes.DISCONNECTED and c != choice["chosen"]:
            continue
        name = plan_names.PROVIDER.get(c, c)
        rows.append({"id": c, "name": name, "available": r.available,
                     "search": {**search_view.card(c, rts), "line": _refused_line(c, name)}
                     if r.status == routes.REFUSED else None})
    return {"chosen": choice["chosen"], "plans": rows, "uses": choice["uses"],
            "notice": " ".join(p for p in search_settings.current().problems
                               if "plan chosen for web search" in p)}


# Saves {"plan": "" for Automatic, or a connected plan that can search now}.
# Returns: (200, {"ok", "web_search": view()}) or (422, {"ok": False, "error"}), nothing written.
# Side effects: Writes the search settings file.
def save(body) -> tuple[int, dict]:
    plan = body.get("plan") if isinstance(body, dict) else None
    out = search_settings.save({"fallback": plan})
    if not out["ok"]:
        return 422, {"ok": False, "error": (out.get("errors") or {}).get("fallback")
                     or out["error"]}
    return 200, {"ok": True, "web_search": view()}
