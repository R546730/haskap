# harness/haskap_agents/effort.py
# Purpose: How hard each agent thinks in a conversation: its reasoning effort (its View agent on
#   Agents & workflows, beside In group chats; How agents work together sets every agent's at
#   once), sent with each of its turns where its connection's pinned client takes one
#   (harness.runtime.role_setup.ROUTE_EFFORT: Claude Code --effort, Codex turn/start effort, the
#   Copilot CLI's --reasoning-effort). The same scale, and the same words, as Haskap's own effort
#   in the chat box's model picker:
#     auto    "Default" (the default): what its kind of work calls for (role_setup.effort_for on
#             the profile of its work, spread.GUEST_WORK: critique and review are "deep", high on
#             Claude and medium on ChatGPT; a saved agent's answers are "standard", medium);
#     low, medium, high, xhigh ("Extra high"), max   that level.
#   An agent can be on any model of its list (its backups, Spread), so a level its model does not
#   take (the levels its client listed for that model, harness.providers.client_models.efforts,
#   else its route's) is sent as the nearest lower one it does (_fit). A connection that takes no
#   effort setting (Kimi Code, the GLM Coding Plan) uses its own default either way. Haskap's own
#   effort is the one chosen in the chat box (Conversation's "effort"), not this. Runs are not
#   changed by it: each step's tool sends its own settings, as it does without Haskap.
# Used by: harness.haskap_agents.groupchat (each agent's turn), harness.haskap_agents.researcher,
#   harness.ui.agents_page (the control), harness.ui.agents_routes (its save, the control for
#   all), tests/haskap_agents/test_effort.py.

from __future__ import annotations

HASKAP = "haskap"
LEVELS = ("auto", "low", "medium", "high", "xhigh", "max")
# Every level a client may take, lowest first (the order _fit steps down in).
SCALE = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
DEFAULT = "auto"


# Returns: Agent ``agent_id``'s effort ("auto" when unset, unknown, or the settings cannot be read).
def level(agent_id: str) -> str:
    from harness.runtime import agent_profiles as ap

    try:
        got = ap.effort_agents().get(str(agent_id), DEFAULT)
    except Exception:  # noqa: BLE001 - an unreadable settings file: auto
        got = DEFAULT
    return got if got in LEVELS else DEFAULT


# Saves agent ``agent_id``'s effort.
# Errors: ValueError for an agent that is not one (or Haskap, whose effort is the chat box's) or a
#   level that is not one; OSError when the settings cannot be saved.
def set_level(agent_id: str, value: str) -> None:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles as ap

    if agent_id == HASKAP or agent_id not in spread.agent_ids():
        raise ValueError(f"there is no agent {agent_id!r} with an effort of its own")
    if value not in LEVELS:
        raise ValueError(f"{value!r} is not an effort")
    ap.set_effort_agents({agent_id: value})


# Returns: Every agent's effort but Haskap's: {"agents": {id: level}} (spread.agent_ids' order).
def state() -> dict:
    from harness.haskap_agents import spread

    return {"agents": {a: level(a) for a in spread.agent_ids() if a != HASKAP}}


# The control for all (How agents work together): sets every agent's effort but Haskap's to
#   ``value``. Returns: state().  Errors: ValueError for a level that is not one; OSError.
def set_all(value: str) -> dict:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles as ap

    if value not in LEVELS:
        raise ValueError(f"{value!r} is not an effort")
    ap.set_effort_agents({a: value for a in spread.agent_ids() if a != HASKAP})
    return state()


# Returns: ``chosen`` as route ``route``'s client takes it for ``model``: itself when listed for
#   the model (client_models.efforts, else the route's levels), else the nearest lower level that
#   is; None when none is (the client's own default).
def _fit(chosen: str, route: str, model: str) -> str | None:
    from harness.providers import client_models
    from harness.runtime import role_setup

    takes = role_setup.ROUTE_EFFORT.get(route)
    if takes is None:
        return None
    if route == "claude-code" and not model.startswith(("anthropic/", "claude-")):
        return None
    try:
        listed = client_models.efforts(route, model)
    except Exception:  # noqa: BLE001 - an unreadable list: the route's levels
        listed = None
    from harness.catalog import capabilities

    accepted = set(listed or capabilities.route(route).effort_levels)
    if chosen not in SCALE:
        return None
    for lv in reversed(SCALE[:SCALE.index(chosen) + 1]):
        if lv in accepted:
            return lv
    return None


# Returns: The effort to send with one turn of agent ``agent_id`` on ``connection`` ("route/model"),
#   or None for the connection's own default: Default as its work calls for, else the level
#   chosen, each as its model takes it (_fit).
def for_turn(agent_id: str, connection: str) -> str | None:
    from harness.haskap_agents import spread
    from harness.runtime import role_setup

    route, _, model = str(connection or "").partition("/")
    if not route or not model:
        return None
    chosen = level(agent_id)
    if chosen == DEFAULT:
        chosen = role_setup.effort_for(spread.GUEST_WORK.get(str(agent_id), ""), route, model)
        if chosen is None:
            return None
    return _fit(chosen, route, model)
