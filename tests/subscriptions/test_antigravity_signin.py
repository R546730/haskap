# tests/subscriptions/test_antigravity_signin.py
# Purpose: Sign in with Google (Antigravity) as Haskap keeps it (harness.subscription.antigravity_signin),
#   with the stand-in CLI of tests/support/antigravity_standin.py run by the product's own code in its
#   sandbox: before a sign-in a run is refused, saying where to sign in; Check sign-in after the person
#   signed in in a terminal keeps the account and its models, which the model pickers then offer as
#   available (tool calls and pictures being the CLI's own); a sign-in the CLI no longer holds is kept
#   as ended; Disconnect is the CLI's own sign-out. Nothing kept is a credential.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

STANDIN = Path(__file__).resolve().parents[1] / "support" / "antigravity_standin.py"


@pytest.fixture
def signed(monkeypatch):
    from harness.subscription import antigravity_cli

    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv(antigravity_cli.STANDIN_ENV, str(STANDIN))
    antigravity_cli.prepare_home()
    return antigravity_cli.config_home() / "standin-signed-in"


def test_a_run_is_refused_until_the_person_signs_in(signed):
    from harness.subscription import antigravity_signin as si

    assert "Sign in in Settings, Models" in si.run_refusal()
    # Checked before the terminal sign-in: nothing is kept.
    assert si.refresh(connect=True)["connected"] is False and si.account() is None


def test_check_sign_in_keeps_the_account_and_the_pickers_offer_its_models(signed):
    from harness.providers import availability
    from harness.subscription import antigravity_signin as si

    signed.write_text("1", encoding="utf-8")
    view = si.refresh(connect=True)
    assert view["connected"] and view["models"] == ["gemini-3.8-flash-low", "gemini-4-neon-high"]
    assert si.run_refusal() == ""
    rec = json.dumps(si.account())
    assert "standin@example.invalid" not in rec and "token" not in rec.lower()
    offered = {o["model"]: o for o in availability.options("spec")
               if str(o.get("model") or "").startswith("antigravity/")}
    assert set(offered) == {"antigravity/gemini-3.8-flash-low", "antigravity/gemini-4-neon-high"}
    assert all(o["available"] for o in offered.values()), offered


def test_a_sign_in_the_cli_no_longer_holds_is_kept_as_ended(signed):
    from harness.subscription import antigravity_signin as si

    signed.write_text("1", encoding="utf-8")
    si.refresh(connect=True)
    signed.unlink()
    si.refresh()
    assert si.account()["state"] == "expired"
    assert "has ended" in si.run_refusal()
