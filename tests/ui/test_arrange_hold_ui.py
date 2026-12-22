# tests/ui/test_arrange_hold_ui.py
# Purpose: Press and hold to arrange the workspace (page/appearance_studio.js), on the real page with
#   real mouse presses: holding a scrollbar inside the composer (its strip of attached files) only
#   scrolls and never starts arranging, while holding the composer itself still does.
# Used by: pytest browser runs, one file at a time (the journey world's real UI on its stand-ins).

from __future__ import annotations

import time

import pytest

from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CAN or CHROME is None, reason=WHY)]

# Twelve ready text files on the draft, more than the strip shows, so it scrolls sideways; where
# its scrollbar and the composer's own edge are.
FILL = """
const ids = [];
for (let i = 0; i < 12; i++) { fileRecs.set('att-' + i, {id: 'att-' + i, name: 'notes-' + i + '.txt', kind: 'text', state: 'ready'}); ids.push('att-' + i); }
setDraftFiles(whereNow(), ids, []); drawFiles();
const strip = document.querySelector('#files .file-strip'), b = strip.getBoundingClientRect();
const c = document.querySelector('.composer .box').getBoundingClientRect();
return {bar: [(b.left + b.right) / 2, b.bottom - 3], barHeight: strip.offsetHeight - strip.clientHeight,
  scrolls: strip.scrollWidth > strip.clientWidth, edge: [(c.left + c.right) / 2, c.bottom - 4]}"""


# Presses the left button at (x, y), holds it 0.9 s (past the 550 ms hold) and lets go.
# Returns: Whether arranging had started while it was held; arranging is left again after.
def _hold(page, x: float, y: float) -> bool:
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, button="none")
    page.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
    time.sleep(0.9)
    on = page.js("return document.documentElement.classList.contains('as-arranging')")
    page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)
    page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'})); return 1")
    return on


def test_holding_a_scrollbar_in_the_composer_never_starts_arranging(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js("await until(() => document.getElementById('input'), 30000); return 1")
        got = page.js(FILL)
        assert got["scrolls"] and got["barHeight"] > 0, got
        hit = page.js(f"return document.elementFromPoint({got['bar'][0]}, {got['bar'][1]}).className")
        assert hit == "file-strip", hit
        # (The page's first press after it loads holds nothing in this browser: one press first.)
        _hold(page, *got["edge"])
        # Holding the composer itself starts arranging (Escape leaves it again).
        assert _hold(page, *got["edge"]) is True, "holding the composer no longer starts arranging"
        # Holding its strip's scrollbar, once or again, only scrolls.
        for _ in range(2):
            assert _hold(page, *got["bar"]) is False, "holding the file strip's scrollbar started arranging"
        assert page.errors == [], page.errors
    finally:
        page.close()
