# adapters/artex_adapter/haskap_artex/drive.py
# Purpose: Drives ARTEX headless over its own REST API (server/server.go routes), so the Haskap
#   agent runs ARTEX from a goal without a person ever touching ARTEX's console. It signs in
#   (the one-time setup token ARTEX prints to the panel's stderr on first start, kept in the
#   entry's home so later runs sign in with the same account), creates a task from the person's
#   target and goal, watches it to a terminal state (answering ARTEX's side-questions through
#   Haskap when it can, stopping on the run's signal or timeout), and exports its findings (the
#   JSON export and the markdown report, server/findings_export) into the run's outputs. The
#   panel preview stays available for anyone who wants to watch, but nothing here needs it.
# Used by: haskap_artex.orchestrate (the drive phase), tests/entries/test_artex_adapter.py.

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

# ARTEX's fixed operator username (server/auth.go login: req.Username must be "ARTEX").
USERNAME = "ARTEX"
# Where the launcher keeps the admin password it made, in the entry's home (persisted, so a
# later run signs in to the same account). Haskap's own secret: the person never needs it.
ADMIN_FILE = "haskap-admin.secret"
# The panel stderr line that carries the one-time setup token (server/auth.go initSetupToken).
_TOKEN_RE = re.compile(r"Setup token for the /setup page:\s*(\S+)")
# Task statuses that mean ARTEX is finished with the task (db task status values).
TERMINAL = {"done", "completed", "stopped", "failed", "cancelled", "canceled", "timeout"}


class DriveError(RuntimeError):
    pass


# Returns: ARTEX's JSON answer to ``method`` ``path`` (body a dict, sent as JSON), with the
#   session ``token`` when given. Errors: DriveError on a transport error or a non-2xx status.
def api(base: str, method: str, path: str, token: str = "", body: dict | None = None,
        timeout: float = 60.0):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "json" in ctype and raw:
                return json.loads(raw)
            return raw
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        raise DriveError(f"{method} {path} -> {exc.code}: {detail}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise DriveError(f"{method} {path}: {exc}") from None


# Waits until ARTEX's API answers (GET /api/health). Errors: DriveError on timeout.
def wait_ready(base: str, timeout_s: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            api(base, "GET", "/api/health", timeout=5)
            return
        except DriveError:
            time.sleep(2)
    raise DriveError(f"ARTEX's API did not answer in {timeout_s:.0f} s")


# Returns: The one-time setup token ARTEX printed to the panel container's stderr.
# Errors: DriveError when it is not found (a later run, where a password is already set, does
#   not print one; the caller signs in with the stored password instead).
def setup_token(container: str, tries: int = 30) -> str:
    for _ in range(tries):
        out = subprocess.run(["docker", "logs", container], capture_output=True, text=True,
                             timeout=30, check=False)
        m = _TOKEN_RE.search(out.stdout + out.stderr)
        if m:
            return m.group(1)
        time.sleep(1)
    raise DriveError("ARTEX did not print a setup token")


# Signs in and returns a session token: on the first run it sets the admin password (the setup
# token) and keeps it in the entry's home; on a later run it signs in with the kept password.
# Errors: DriveError when neither path works.
def sign_in(base: str, home: Path, container: str) -> str:
    import secrets

    admin = home / ADMIN_FILE
    status = api(base, "GET", "/api/auth/status")
    needs_init = isinstance(status, dict) and not status.get("password_set", status.get("initialized", False))
    if needs_init and not admin.exists():
        password = secrets.token_urlsafe(24)
        try:
            out = api(base, "POST", "/api/auth/init",
                      body={"password": password, "setup_token": setup_token(container)})
        except DriveError:
            # Another path set it first (or it was set on an earlier run with no stored file):
            # fall through to sign-in, which needs a stored password we do not have.
            out = None
        if isinstance(out, dict) and out.get("token"):
            admin.write_text(password, encoding="utf-8")
            admin.chmod(0o600)
            return out["token"]
    if not admin.exists():
        raise DriveError("ARTEX already has an admin password, but Haskap has no record of it; "
                         "remove the entry's home to start a fresh ARTEX")
    out = api(base, "POST", "/api/auth/login",
              body={"username": USERNAME, "password": admin.read_text(encoding="utf-8").strip()})
    if not (isinstance(out, dict) and out.get("token")):
        raise DriveError("ARTEX sign-in returned no token")
    return out["token"]


# Tests the model path ARTEX will use (POST /api/llm/test with the same OpenAI-compatible
# config the launcher wires into ARTEX's containers): one small real request from a container,
# through the daemon's way out, to the run's model proxy. Returns: (ok, detail).
def test_llm(base: str, token: str, model_base: str, api_key: str, model: str) -> tuple[bool, str]:
    try:
        out = api(base, "POST", "/api/llm/test", token, timeout=120, body={
            "provider": "openai", "base_url": model_base, "api_key": api_key, "model": model})
    except DriveError as exc:
        return False, str(exc)
    if isinstance(out, dict):
        ok = bool(out.get("ok", out.get("success", out.get("valid", False))))
        return ok, json.dumps(out)[:400]
    return True, str(out)[:400]


# Creates and activates an ARTEX LLM profile for the run's model connection, so every
# OpenAI-compatible model the person connects works, not only the older ones the env default fits.
# OpenAI's current API deprecates max_tokens in favour of max_completion_tokens, which its
# reasoning models (o-series, GPT-5 and newer) require and its older models accept; ARTEX honours
# this per profile (llm_profiles.max_tokens_field), so Haskap sets it for every openai-format
# connection. A created profile overrides the container's env-built default for the tasks that
# follow. Returns the profile id. Errors: DriveError when ARTEX will not create or activate it.
def configure_model(base: str, token: str, *, model_base: str, api_key: str, model: str,
                    streaming: bool = False) -> str:
    out = api(base, "POST", "/api/llm/profiles", token, body={
        "name": "haskap", "format": "openai", "base_url": model_base, "model": model,
        "api_key": api_key, "max_tokens_field": "max_completion_tokens", "streaming": streaming})
    pid = out.get("id") if isinstance(out, dict) else None
    if pid is None:
        raise DriveError(f"ARTEX created no LLM profile: {out!r}")
    api(base, "POST", "/api/llm/profiles/active", token, body={"id": pid})
    return str(pid)


# Returns: (description, goal) from the person's task text: its first non-empty line is the
#   description (a short name), the whole text is the goal ARTEX plans from (the target and what
#   to test are in it, as the person wrote them).
def task_from(text: str) -> tuple[str, str]:
    goal = text.strip()
    first = next((ln.strip() for ln in goal.splitlines() if ln.strip()), "ARTEX test")
    return first[:120], goal


# Creates the task and returns its id. Errors: DriveError when ARTEX refuses it.
def create_task(base: str, token: str, description: str, goal: str) -> str:
    out = api(base, "POST", "/api/tasks", token,
              body={"description": description, "goal": goal, "seed_first_intent": True})
    tid = None
    if isinstance(out, dict):
        tid = out.get("id") or out.get("task_id") or (out.get("task") or {}).get("id")
    if tid is None:
        raise DriveError(f"ARTEX created no task: {out!r}")
    return str(tid)


# Returns: The task's current status string (lower-case), or "" when it cannot be read.
def task_status(base: str, token: str, tid: str) -> str:
    try:
        out = api(base, "GET", f"/api/tasks/{tid}", token)
    except DriveError:
        return ""
    if isinstance(out, dict):
        task = out.get("task") if isinstance(out.get("task"), dict) else out
        return str(task.get("status", "")).lower()
    return ""


# Watches the task until ARTEX is finished with it, the run is stopped, or the deadline passes.
# ``is_stopped`` is checked between polls (the run's signal). ``idle_quiet_s``: once ARTEX goes
# idle (no pending work) and stays idle this long, the task is treated as finished. ``log`` is
# called with each status change. Returns: the last status seen.
def watch(base: str, token: str, tid: str, *, is_stopped, deadline: float,
          idle_quiet_s: float = 120.0, log=lambda _s: None) -> str:
    last = ""
    idle_since = None
    while time.monotonic() < deadline and not is_stopped():
        status = task_status(base, token, tid)
        if status and status != last:
            log(status)
            last = status
        if status in TERMINAL:
            return status
        if status == "idle":
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since >= idle_quiet_s:
                return "idle"
        else:
            idle_since = None
        time.sleep(5)
    return last


# Writes ARTEX's findings export and markdown report into the run's outputs (best-effort: an
# export that is not ready yet is skipped, not fatal). Returns the names written.
def export_findings(base: str, token: str, outputs: Path) -> list[str]:
    written: list[str] = []
    for params, name, binary in (("scope=all&format=json", "findings.json", False),
                                 ("scope=all&format=md-single", "report.md", False)):
        try:
            data = api(base, "GET", f"/api/exploration/findings/export?{params}", token,
                       timeout=120)
        except DriveError:
            continue
        raw = data if isinstance(data, (bytes, bytearray)) else json.dumps(data, indent=2).encode()
        try:
            (outputs / name).write_bytes(raw)
            written.append(name)
        except OSError:
            pass
    return written
