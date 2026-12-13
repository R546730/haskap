# tests/ui/test_discussion_ui.py
# Purpose: The check-in of a long discussion between agents of "Works with others", on the real
#   page (page/new_planner.js npAsk, harness.haskap_agents.groupchat._turns): an ask line, "The
#   agents are still discussing", with Let them go on and That's enough; That's enough answers it
#   and nothing more is said. At 1280 wide; a screenshot (HASKAP_TEST_SHOTS, group-chat).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (Haskap's
#   session is the planner stand-in, tests/support/planner_standin.py).

from __future__ import annotations

from harness.haskap_agents import groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.ui.test_group_chat_ui import BOTH, _open, _shot, chat  # noqa: F401
from tests.ui.test_model_picker import pytestmark, six  # noqa: F401

LINE = """if (typeof npRefresh === 'function') npRefresh();
const d = await until(() => [...document.querySelectorAll('[data-part=np-ask]')]
  .find(x => /still discussing/.test(x.innerText)), 20000);
d.scrollIntoView({block: 'center'});
return {words: d.querySelector('.np-ask-words').innerText, yes: d.querySelector('[data-part=np-ask-yes]').innerText,
  no: d.querySelector('[data-part=np-ask-no]').innerText, side: document.documentElement.scrollWidth > innerWidth + 1}
"""


def test_a_long_discussion_asks_whether_the_agents_go_on(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        groupchat.invite(cid, "reviewer", available=BOTH)
        assert groupchat._edit(cid, None, lambda c: groupchat._ask(
            c, {"kind": "discuss", "since": 0}, "The agents are still discussing"))
        got = page.js(LINE)
        assert got == {"words": "The agents are still discussing", "yes": "Let them go on",
                       "no": "That’s enough", "side": False}, got
        _shot(page, "discussion-check-in-1280-light.png")
        page.js("document.querySelector('[data-part=np-ask-no]').click();"
                " await until(() => /You said not now/.test(document.querySelector('[data-part=np-ask]').innerText), 20000);"
                " return 1")
        ask = next(m["asks"] for m in groupchat._load_conv(groupchat.Planner, cid, None).doc["messages"]
                   if m.get("asks"))
        assert ask["answer"] == "no"
        assert not page.errors, page.errors
    finally:
        page.close()
