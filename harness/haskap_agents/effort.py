# harness/haskap_agents/effort.py
# Purpose: How hard each agent thinks in a conversation: its reasoning effort (its View agent on
#   Agents & workflows, beside In group chats), sent with each of its turns where its connection's
#   pinned client takes one (harness.runtime.role_setup.ROUTE_EFFORT: Claude Code --effort, Codex
#   turn/start effort, the Copilot CLI's --reasoning-effort). Four choices:
#     auto    (the default) what its kind of work calls for (role_setup.effort_for on the profile
#             of its work, spread.GUEST_WORK: critique and review are "deep", high on Claude and
#             medium on ChatGPT; a saved agent's answers are "standard", medium);
#     low, medium, high   that level, where its connection takes it.
#   A connection that takes no effort setting (Kimi Code, the GLM Coding Plan) uses its own
#   default either way, as does a level its client does not take. Haskap's own effort is the one
#   chosen in the chat box (Conversation's "effort"), not this. Runs are not changed by it: each
#   step's tool sends its own settings, as it does without Haskap.
# Used by: harness.haskap_agents.groupchat (each agent's turn), harness.haskap_agents.researcher,
#   harness.ui.agents_page (the control), harness.ui.agents_routes (its save),
#   tests/haskap_agents/test_effort.py.

from __future__ import annotations

HASKAP = "haskap"
LEVELS = ("auto", "low", "medium", "high")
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


# Returns: The effort to send with one turn of agent ``agent_id`` on ``connection`` ("route/model"),
#   or None for the connection's own default: auto as its work calls for; a chosen level when its
#   connection's client takes that level (on Claude Code, for a Claude model only).
def for_turn(agent_id: str, connection: str) -> str | None:
    from harness.haskap_agents import spread
    from harness.runtime import role_setup

    route, _, model = str(connection or "").partition("/")
    if not route or not model:
        return None
    chosen = level(agent_id)
    if chosen == DEFAULT:
        return role_setup.effort_for(spread.GUEST_WORK.get(str(agent_id), ""), route, model)
    takes = role_setup.ROUTE_EFFORT.get(route)
    if takes is None or chosen not in takes[1]:
        return None
    if route == "claude-code" and not model.startswith(("anthropic/", "claude-")):
        return None
    return chosen
