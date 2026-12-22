# harness/subscription/antigravity_signin.py
# Purpose: Sign in with Google (Antigravity): the Antigravity CLI's own sign-in, made by the person in
#   a terminal with the pinned CLI (``terminal_command``), and Haskap's record of it: whether it is
#   signed in and the models the account may use, as the CLI reports them; its sign-out.
# Used by: harness.providers (accounts, connections), harness.subscription.broker, harness.ui.server
#   (POST /api/connections/antigravity/check), tests/subscriptions/test_antigravity*.
#
# The person signs in to the CLI itself (``agy login``), in a terminal, with Haskap's folder for it as
# its HOME: Google's sign-in page and the code it gives are the CLI's and the person's alone, and the
# credential it keeps is in its own folder, which Haskap never reads (the Antigravity terms forbid
# using "credentials (such as OAuth tokens) directly within third-party software"). Haskap asks the
# CLI whether it is signed in (``login --status``) and which models it may use (``models``), and keeps
# only that: no address, name or credential.

from __future__ import annotations

import contextlib
import threading
import time
from pathlib import Path

from harness.paths import antigravity_home
from harness.runtime.language import kept
from harness.subscription import antigravity_cli as cli
from harness.ui.words import saying

ROUTE = "antigravity"
SETTINGS_URL = "https://antigravity.google/docs/install/"
USAGE_URL = "https://one.google.com/ai"
_lock = threading.RLock()


# Returns: Where Haskap's record of the sign-in is (no credential).
def _account_path() -> Path:
    return antigravity_home() / "account.json"


# Returns: The record ({state "connected" or "expired", method, models (ids), model_rows ({id,
#   name}), connected_at, read_at, limit}), or None when the CLI was never seen signed in here.
def account() -> dict | None:
    import json

    try:
        rec = json.loads(_account_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("state") in ("connected", "expired") else None


# Writes the record as a private file, or removes it (None).
def _save_account(rec: dict | None) -> None:
    from harness.runtime.provider_keys import _write_private

    if rec is None:
        _account_path().unlink(missing_ok=True)
        return
    _account_path().parent.mkdir(parents=True, exist_ok=True)
    _write_private(_account_path(), rec)


# Merges ``fields`` into the saved record.
# Returns: The record, or None when there is none.
def update_account(**fields) -> dict | None:
    with _lock:
        rec = account()
        if rec is None:
            return None
        rec.update(fields)
        _save_account(rec)
        return rec


# Returns: The plan's name: the CLI names none, so "".
def plan_name(_rec: dict | None) -> str:
    return ""


# Asks the CLI how it is signed in and, when it is signed in with Google, its models; keeps the
#   record (``connect``: makes one when there is none, as after the person signed in in a terminal).
# Returns: What the page may show (``public``).
def refresh(*, connect: bool = False) -> dict:
    try:
        status = cli.sign_in_status()
    except cli.Unavailable:
        return public()
    with _lock:
        prior = account()
        if not status["signed_in"] or status["method"] != "google":
            # (A key or Google Cloud credentials in the CLI are not this sign-in.)
            if prior is not None:
                update_account(state="expired")
            return public()
        if prior is None and not connect:
            return public()
    try:
        rows = cli.models()
    except cli.Unavailable:
        rows = list((prior or {}).get("model_rows") or [])
    now = time.time()
    rec = {"version": 1, "state": "connected", "method": "google",
           "models": [r["id"] for r in rows], "model_rows": rows,
           "connected_at": (prior or {}).get("connected_at") or now, "read_at": now}
    with _lock:
        _save_account(rec)
    # (The models just read, kept as the connection's list: harness.providers.client_models.)
    with contextlib.suppress(Exception):
        from harness.providers import client_models

        client_models.note(ROUTE, client_models.antigravity_rows(rows))
    return public()


# Signs out as the CLI does it (its own credential discarded by it). When the CLI cannot run here,
#   its folder's sign-in is left to it and only Haskap's record goes.
# Returns: {"removed", "error", "account"}.
def disconnect() -> dict:
    done = cli.logout() or cli.refusal() != ""
    with _lock:
        if done:
            _save_account(None)
    return {"removed": done, "error": "" if done else "the Antigravity CLI did not sign out",
            "account": public()}


# Returns: Why a run cannot use the sign-in now (none, ended, or the CLI not runnable here), or "".
def run_refusal() -> str:
    rec = account()
    if rec is None:
        return kept(saying("no Google account is signed in to Antigravity. Sign in in Settings, "
                           "Models"))
    if rec.get("state") == "expired":
        return kept(saying("the Antigravity sign-in has ended. Sign in again in Settings, Models"))
    return cli.refusal()


# Returns: What the page may show of the sign-in: connected, its state, connected_at, limit and
#   models, and the command that signs in. Never a credential.
def public(rec: dict | None = None) -> dict:
    rec = account() if rec is None else rec
    out: dict = {"connected": bool(rec), "auth_state": (rec or {}).get("state", "not_connected")}
    for k in ("connected_at", "limit", "models", "read_at"):
        if rec and rec.get(k) not in (None, "", [], {}):
            out[k] = rec[k]
    return out


# Returns: The command that signs the pinned CLI in, for the page to show (``cli.terminal_command``),
#   or "" when it cannot run here.
def terminal_command() -> str:
    if cli.refusal() and not cli.missing():
        return ""
    try:
        return cli.terminal_command()
    except (OSError, cli.Unavailable):
        return ""
