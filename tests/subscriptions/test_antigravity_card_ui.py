# tests/subscriptions/test_antigravity_card_ui.py
# Purpose: Checks Sign in with Google on the Antigravity card through the real page with real clicks,
#   at desktop and phone widths: the command that signs the pinned CLI in (its own `login`, Haskap's
#   folder as its HOME), Check sign-in before the person signed in (said plainly, nothing connected),
#   then after (the card connected, with the models the CLI lists), and Disconnect (the CLI's own
#   sign-out). No page or answer holds a credential.
# Used by: pytest (scripts/run_tests.py collects it). The CLI is the stand-in of
#   tests/support/antigravity_standin.py, run by the product's own code in its sandbox; the Google
#   sign-in is the stand-in's file in the CLI's own folder.

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
STANDIN = Path(__file__).resolve().parents[1] / "support" / "antigravity_standin.py"


@pytest.fixture
def antigravity(monkeypatch):
    from harness.subscription import antigravity_cli

    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv(antigravity_cli.STANDIN_ENV, str(STANDIN))
    antigravity_cli.prepare_home()
    return antigravity_cli.config_home() / "standin-signed-in"


def _card(page) -> str:
    return page.js("return (document.getElementById('route-antigravity') || {}).innerText || ''")


def _msg(page, words: str) -> None:
    page.js("await until(() => (document.getElementById('msg-antigravity')?.textContent || '')"
            f".includes({words!r}), 20000); return 1")


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_sign_in_with_google_shows_the_command_then_checks_it(journey, antigravity, tmp_path,
                                                             size):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, journey, "/#settings/providers/antigravity")
        page.js("await until(() => document.getElementById('antigravity-connect'), 30000); return 1")
        assert "Sign in with Google" in _card(page)
        page.click("#antigravity-connect")
        cmd = page.js("return (await until(() => document.getElementById('antigravity-terminal-cmd'),"
                      " 15000)).innerText")
        # The CLI's own sign-in, with Haskap's folder for it as its HOME.
        assert cmd.endswith(" login --no-browser") and "HOME=" in cmd and \
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1" in cmd and "AGY_CLI_DISABLE_AUTO_UPDATE=1" in cmd, cmd
        assert "terminal" in page.js("return document.getElementById('antigravity-terminal').innerText")
        # Checked before the person signed in: said plainly, nothing connected.
        page.click("#antigravity-check")
        _msg(page, "not signed in with Google yet")
        assert "Sign in with Google" in _card(page)
        # Signed in in a terminal (the stand-in's file), then checked: connected, with its models.
        antigravity.write_text("1", encoding="utf-8")
        page.click("#antigravity-check")
        page.js("await until(() => !document.getElementById('antigravity-connect'), 20000); return 1")
        text = page.js("return document.body.innerText")
        assert "Gemini 3.8 Flash" in text or "gemini-3.8-flash-low" in text, text[-1500:]
        dom = page.js("return document.documentElement.outerHTML")
        assert "ya29." not in dom and "refresh_token" not in dom
        assert page.errors == [], page.errors
    finally:
        page.close()


def test_disconnect_signs_the_cli_out(journey, antigravity, tmp_path):
    from harness.providers import accounts
    from harness.subscription import antigravity_signin

    antigravity.write_text("1", encoding="utf-8")
    assert antigravity_signin.refresh(connect=True)["connected"]
    out = accounts.disconnect("antigravity")
    assert out["removed"] and not out.get("error"), out
    # The CLI's own sign-out ran (the stand-in's file is gone) and Haskap's record went with it.
    assert not antigravity.exists() and antigravity_signin.account() is None
