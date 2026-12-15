# tests/ui/test_web_search_plan_ui.py
# Purpose: Checks the plan web searches go through: the one chosen in Settings, Models, Web search
#   serves every run while it can search, else Automatic (harness.entries.search_service
#   .route_for); the cards say the plan used, not only that one is connected, and a plan whose
#   provider refused search; a plan that cannot search is not saved; and, in a real Chrome, the
#   row's menu, its refused plan with the reason and Check again, and a card's link to it.
# Used by: pytest (scripts/run_tests.py collects it). The connections are simulated: nothing
#   reads a credential or reaches a provider.

from __future__ import annotations

import pytest

from harness.entries import registry, search_service
from harness.providers.search import refusals, routes
from harness.runtime import confine, search_settings
from harness.ui import catalog_needs, entries_routes, search_settings_view
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import team_world as tw
from tests.support.shots import shots_folder
from tests.ui.test_settings_ui import _page

SHOTS = shots_folder("web-search-plan")
REFUSAL = "http 401 Unauthorized: not authorized (type rejected_by_hardened_oauth_boundary)"


# The search line of an entry that searches through Haskap, as its card has it.
def _line(rts) -> dict:
    w = search_service.ways(rts)
    return catalog_needs.search_need("Hermes", w["plans"], paid=w)


# Scratch settings, with the ChatGPT and Claude plans connected.
@pytest.fixture
def rts(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tw.routes(monkeypatch, connected=("chatgpt", "claude-code"))


def test_the_chosen_plan_searches_for_every_run_whatever_plan_it_is_on(rts):
    for own in ("chatgpt", "claude-code"):
        assert search_service.route_for(own, rts)[0].connection == own      # Automatic: its own
    assert _line(rts)["done"] == "✓ Web search: uses your ChatGPT or Claude plan"
    assert search_settings_view.save({"plan": "claude-code"})[0] == 200
    for own in ("chatgpt", "claude-code", "anthropic", "local"):
        assert search_service.route_for(own, rts)[0].connection == "claude-code", own
    assert _line(rts)["done"] == "✓ Web search: uses your Claude plan"
    assert search_settings_view.save({"plan": ""})[1]["web_search"]["chosen"] == ""
    assert search_service.route_for("chatgpt", rts)[0].connection == "chatgpt"


def test_a_chosen_plan_that_is_refused_search_gives_way_and_is_said(rts):
    assert search_settings_view.save({"plan": "chatgpt"})[0] == 200
    refusals.record("chatgpt", REFUSAL)
    for own in ("chatgpt", "claude-code", "anthropic"):
        assert search_service.route_for(own, rts)[0].connection == "claude-code", own
    line = _line(rts)
    assert line["done"] == "✓ Web search: uses your Claude plan" and line["setup"] == "search"
    assert line["state"] == "OpenAI refused web search on your ChatGPT plan."
    v = search_settings_view.view(rts)
    assert v["chosen"] == "chatgpt" and v["uses"] == ["Claude"]
    [gpt, claude] = v["plans"]
    assert not gpt["available"] and gpt["search"]["check_again"]
    assert "rejected_by_hardened_oauth_boundary" in gpt["search"]["line"]
    assert claude["available"] and claude["search"] is None


def test_only_a_plan_that_can_search_now_is_saved(rts):
    refusals.record("chatgpt", REFUSAL)
    for bad in ("chatgpt", "kimi-code", "openai", "nope", None, 3):
        status, out = search_settings_view.save({"plan": bad})
        assert status == 422 and not out["ok"] and out["error"], bad
    assert search_settings.saved().fallback == ""


browser = [pytest.mark.browser,
           pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
           pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
           pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
READ = """const r = await until(() => document.getElementById('web-search'), 20000);
  const s = r.querySelector('#web-search-plan');
  return {options: [...s.options].map(o => [o.value, o.textContent, o.disabled]), value: s.value,
    says: r.querySelector('[data-part=web-search-says]').textContent,
    refused: [...r.querySelectorAll('[data-part=route-search]')].map(p => p.firstChild.textContent),
    check: r.querySelectorAll('[data-part=search-check]').length,
    ids: [...document.querySelectorAll('[id]')].map(e => e.id).filter((x, i, a) => a.indexOf(x) !== i),
    focus: document.activeElement === s, wide: document.documentElement.scrollWidth - innerWidth}"""


@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_settings_chooses_the_plan_and_says_a_refusal(journey, tmp_path, monkeypatch, _):
    tw.routes(monkeypatch, connected=("chatgpt", "claude-code"))
    refusals.record("chatgpt", REFUSAL)
    page = _page(journey, tmp_path)
    try:
        page.size(1280, 900)
        # A card's line says the plan used; its View workflow the refusal, and its link opens the row.
        assert entries_routes.card(registry.get("hermes-agent"))["feature_needs"][-1]["met"]
        page.js("location.hash = '#catalog/hermes-agent'; return 1")
        line = page.js("""const f = () => [...document.querySelectorAll('[data-part=catalog-optional-line]')].find(p => /Web search/.test(p.textContent));
            await until(f, 20000); const t = f().textContent; f().querySelector('[data-part=catalog-optional-go]').click();
            await until(() => location.hash === '#settings/models/web-search', 8000); return t""")
        assert line == ("Web search: uses your Claude plan. OpenAI refused web search on your "
                        "ChatGPT plan. Change it in Settings"), line
        page.js("await until(() => document.activeElement && document.activeElement.id === 'web-search-plan', 10000); return 1")
        got = page.js(READ)
        assert got["options"] == [["", "Automatic", False],
                                  ["chatgpt", "ChatGPT plan (can’t search now)", True],
                                  ["claude-code", "Claude plan", False]], got
        assert got["value"] == "" and got["says"].startswith("Automatic uses the plan a run is on"), got
        assert got["refused"] == ["OpenAI refused web search on your ChatGPT plan. (" + REFUSAL
                                  + ") Check again sends one search."], got
        assert got["check"] >= 1 and got["focus"] and not got["ids"], got
        page.js("""const s = document.getElementById('web-search-plan'); s.value = 'claude-code'; s.dispatchEvent(new Event('change'));
            await until(() => /goes through your Claude plan/.test(document.getElementById('web-search').innerText), 8000); return 1""")
        assert search_settings.saved().fallback == "claude-code"
        for w, h in ((1280, 900), (390, 844)):
            page.size(w, h)
            for scheme in ("light", "dark"):
                page.call("Emulation.setEmulatedMedia",
                          features=[{"name": "prefers-color-scheme", "value": scheme}])
                page.js("document.getElementById('web-search').scrollIntoView({block: 'center'}); await new Promise(r => setTimeout(r, 300)); return 1")
                assert page.js(READ)["wide"] <= 1
                if SHOTS.name:
                    page.shot(SHOTS / f"row-{w}-{scheme}.png")
        # Check again, refused still: said, the line staying; then let through: chosen at once.
        answers = [False, True]

        def check(conn, **_kw):
            ok = answers.pop(0)
            if ok:
                refusals.clear(conn)
            return {"ok": ok, "outcome": "searched" if ok else "refused", "reason": ""}

        monkeypatch.setattr(refusals, "check_again", check)
        said = page.js("""document.getElementById('search-check-plan-chatgpt').click();
            const p = document.getElementById('search-plan-chatgpt');
            await until(() => /still refused/.test(p.innerText), 8000); return p.innerText""")
        assert said.startswith("OpenAI refused web search on your ChatGPT plan."), said
        page.js("""document.getElementById('search-check-plan-chatgpt').click();
            await until(() => !document.querySelector('#web-search [data-part=route-search]'), 8000); return 1""")
        assert page.js(READ)["options"][1] == ["chatgpt", "ChatGPT plan", False]
        assert routes.route_for("chatgpt").available and not page.errors, page.errors
    finally:
        page.close()
