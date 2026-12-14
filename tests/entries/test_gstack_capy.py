# tests/entries/test_gstack_capy.py
# Purpose: gstack's captain and runaway-stopper on the person's Capy account, offline: Haskap's Capy
#   bridge (adapters/gstack_adapter/shim/capy.ts, capy-run.ts, gstack-mcp.ts) calls Capy's public
#   API as its docs specify it (https://docs.capy.ai/api-reference: paths, the bearer key, request
#   and response shapes), sends the key to Capy's API alone, runs runaway-stopper's own
#   fetch-and-scan program unmodified through `gstack-runaway scan`, and the gh and git gates
#   (shim/gh, shim/git) let a merge, push or workflow run through only after the person allowed
#   writes to that repository on the run page (allow_github_writes).
# Used by: pytest.
#
# A stand-in Capy server on this machine's loopback answers the routes the bridge uses, with the
# shapes of Capy's OpenAPI document (https://docs.capy.ai/openapi.json, read 2026-12-13): its
# threads (jam_...), their messages paged by after/before cursors (oldest page first), subagents,
# usage series, Captains and automations, 401 capy/Unauthorized for any other key.

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from harness.entries import registry
from tests.support.sources import needs_source

ADAPTER = Path(__file__).resolve().parents[2] / "adapters" / "gstack_adapter"
SHIM = ADAPTER / "shim"
KEY = "capy_" + "k" * 43

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="bash and Bun shims")


# Returns: A Bun to run the bridge with (gstack's pinned one where it is installed, else one on
#   PATH), or skips.
def _bun() -> str:
    from harness.entries import install

    try:
        found = install.installed(registry.load_one("gstack"))
    except Exception:  # noqa: BLE001 - not installed here
        found = None
    if found is not None and (Path(found) / "bun" / "bun").exists():
        return str(Path(found) / "bun" / "bun")
    return shutil.which("bun") or pytest.skip("no Bun here")


def _thread(i: str, title: str, status: str, created: str, credits: float = 10.0, **more) -> dict:
    return {"id": i, "projectId": "proj_1", "authorId": "user_1", "previousAuthorId": None,
            "title": title, "titleCustom": True, "status": status, "archived": status == "archived",
            "lastModelId": "anthropic/claude-opus-5-5", "queuedAt": None, "linearIssue": None,
            "pullRequestAuthor": "capy",
            "usage": {"llmCredits": credits, "imageCredits": 0, "vmCredits": 0, "totalCredits": credits},
            "createdAt": created, "updatedAt": created, "lastActivityAt": created,
            "hasUnreads": False, "mentionCount": 0, "owed": False, "member": True, **more}


class Capy:
    """The stand-in: its state, and every request it was sent."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.threads = {
            "jam_lane1": _thread("jam_lane1", "Lane 1: fix the parser", "working", "2026-12-12T08:00:00.000Z"),
            "jam_lane2": _thread("jam_lane2", "Lane 2: docs", "idle", "2026-12-01T08:00:00.000Z"),
        }
        # Thread jam_lane1 has 250 messages, the last one its READY block; jam_lane2 three.
        self.messages = {
            "jam_lane1": [{"id": f"evt_{n:06d}", "source": ["user", "assistant", "tool"][n % 3],
                           **({"tool": "bash", "calls": [{"tool": "bash", "durationMs": 1200}]} if n % 3 == 2 else {}),
                           "text": f"message {n}", "createdAt": f"2026-12-12T{8 + n // 60:02d}:{n % 60:02d}:00.000Z"}
                          for n in range(249)]
            + [{"id": "evt_000249", "source": "assistant", "text": "READY #41 " + "a" * 40 + " STAMP_VERSION=unstamped",
                "createdAt": "2026-12-12T12:10:00.000Z"}],
            "jam_lane2": [{"id": f"evt_9{n:05d}", "source": "assistant", "text": f"docs {n}",
                           "createdAt": f"2026-12-01T09:0{n}:00.000Z"} for n in range(3)],
        }
        self.subagents = {"jam_lane1": [
            {"id": "sub_1", "threadId": "jam_lane1", "parentId": "jam_lane1", "subagentPath": "1", "taskPath": "1",
             "projectId": "proj_1", "title": "Reviewer #41 pass 1", "status": "done", "archived": False,
             "usage": {"llmCredits": 3, "imageCredits": 0, "vmCredits": 0, "totalCredits": 3},
             "createdAt": "2026-12-12T09:00:00.000Z", "updatedAt": "2026-12-12T09:30:00.000Z", "lastActivityAt": None},
            {"id": "sub_2", "threadId": "jam_lane1", "parentId": "sub_1", "subagentPath": "1.1", "taskPath": "1.1",
             "projectId": "proj_1", "title": "outside voice", "status": "working", "archived": False,
             "usage": {"llmCredits": 1, "imageCredits": 0, "vmCredits": 0, "totalCredits": 1},
             "createdAt": "2026-12-12T09:10:00.000Z", "updatedAt": "2026-12-12T09:20:00.000Z", "lastActivityAt": None}],
            "jam_lane2": []}
        self.tokens = {"jam_lane1": (180_000_000, 2_000_000), "jam_lane2": (1_000_000, 50_000)}
        self.made = 0
        self.rate_limited_once = False


def _page(items: list, after: str | None, before: str | None, limit: int) -> dict:
    ids = [m["id"] for m in items]
    if before:
        end = ids.index(before)
        start = max(0, end - limit)
    elif after:
        start = ids.index(after) + 1
        end = min(len(items), start + limit)
    else:
        start, end = 0, min(len(items), limit)
    page = items[start:end]
    return {"items": page, "cursor": page[-1]["id"] if page and end < len(items) else None,
            "beforeCursor": page[0]["id"] if page and start > 0 else None}


def _server(capy: Capy):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, status: int, doc, headers: dict | None = None) -> None:
            body = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self, method: str) -> None:
            u = urlsplit(self.path)
            q = parse_qs(u.query)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw) if raw else None
            capy.requests.append({"method": method, "path": u.path, "query": q, "body": body,
                                  "auth": self.headers.get("Authorization"),
                                  "type": self.headers.get("Content-Type")})
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                return self._send(401, {"_tag": "capy/Unauthorized"})
            p = u.path.removeprefix("/api/v1")
            one = lambda k: (q.get(k) or [None])[0]
            m = re.fullmatch(r"/threads/([^/]+)(/.*)?", p)
            if p == "/projects" and method == "GET":
                return self._send(200, {"items": [{"id": "proj_1", "name": "Widgets", "code": "WID",
                                                   "visibility": "org", "repos": [{"repoFullName": "acme/widgets", "baseBranch": "main", "mode": "primary"}],
                                                   "createdAt": "2026-01-01T00:00:00.000Z", "updatedAt": "2026-01-01T00:00:00.000Z"}]})
            if p == "/threads" and method == "POST":
                if not capy.rate_limited_once:
                    capy.rate_limited_once = True
                    return self._send(429, {"_tag": "capy/RateLimited", "retryAfterSeconds": 0}, {"retry-after": "0"})
                capy.made += 1
                t = _thread(f"jam_new{capy.made}", body.get("title"), "working", "2026-12-13T10:00:00.000Z", 0)
                capy.threads[t["id"]] = t
                capy.messages[t["id"]] = [{"id": f"evt_n{capy.made}", "source": "user", "text": body["message"], "createdAt": "2026-12-13T10:00:00.000Z"}]
                capy.subagents[t["id"]] = []
                return self._send(200, t)
            if p == "/threads" and method == "GET":
                return self._send(200, {"items": [t for t in capy.threads.values() if t["projectId"] == one("projectId")], "cursor": None})
            if m:
                tid, rest = m.group(1), m.group(2) or ""
                if tid not in capy.threads:
                    return self._send(404, {"_tag": "capy/ThreadNotFound", "threadId": tid})
                t = capy.threads[tid]
                if rest == "" and method == "GET":
                    return self._send(200, t)
                if rest == "/messages" and method == "GET":
                    return self._send(200, _page(capy.messages[tid], one("after"), one("before"), int(one("limit") or 50)))
                if rest == "/message" and method == "POST":
                    capy.messages[tid].append({"id": f"evt_m{len(capy.messages[tid])}", "source": "user", "text": body["text"], "createdAt": "2026-12-13T10:05:00.000Z"})
                    return self._send(200, {"id": capy.messages[tid][-1]["id"], "deduped": False})
                if rest == "/interrupt" and method == "POST":
                    return self._send(200, {"id": "evt_int", "deduped": False})
                if rest == "/archive" and method == "POST":
                    t.update(status="archived", archived=True)
                    return self._send(200, {**t, "automation": None})
                if rest == "/subagents" and method == "GET":
                    return self._send(200, {"items": capy.subagents[tid], "cursor": None})
            if p == "/usage/series" and method == "GET":
                tid = one("threadIds")
                i, o = capy.tokens.get(tid, (0, 0))
                half = lambda n: n // 2  # two daily buckets
                row = lambda n_i, n_o, day: {"start": f"2026-12-{day}T00:00:00.000Z", "end": "x", "dimensions": {"threadId": tid},
                                             "llmDollars": 1, "imageDollars": 0, "vmDollars": 0, "standaloneTokenFeeDollars": 0, "billedDollars": 1,
                                             "referenceDollars": {"connectedSubscription": 0, "byok": 0},
                                             "tokens": {"inputTokens": n_i, "outputTokens": n_o, "cacheReadTokens": 0, "cacheWriteTokens": 0}}
                return self._send(200, {"currency": "USD", "from": one("from"), "to": one("to"), "granularity": "day", "groupBy": ["thread"],
                                        "items": [row(half(i), half(o), "11"), row(i - half(i), o - half(o), "12")], "cursor": None})
            if p == "/captains" and method == "GET":
                return self._send(200, {"items": [], "cursor": None})
            if p == "/captains/jam_cap/digest" and method == "GET":
                return self._send(200, {"path": "DIGEST.md", "markdown": "# Digest", "updatedAt": "2026-12-13T00:00:00.000Z"})
            if p == "/automations" and method == "POST":
                return self._send(200, {"id": "auto_1", "projectId": body["projectId"], "name": body["name"], "prompt": body["prompt"],
                                        "triggers": body["triggers"], "enabled": True})
            return self._send(404, {"_tag": "capy/NotFound"})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_DELETE(self):
            self._handle("DELETE")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def capy():
    c = Capy()
    srv = _server(c)
    c.base = f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
    yield c
    srv.shutdown()


def _env(tmp_path: Path, capy: Capy | None = None, **more) -> dict:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TMPDIR": str(tmp_path),
           "GSTACK_STATE_ROOT": str(tmp_path / "state"), "CAPY_API_KEY": KEY}
    if capy is not None:
        env["CAPY_API_BASE"] = capy.base
    env.update(more)
    return env


def _run(program: str, env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([_bun(), "--no-env-file", "--config=/dev/null", str(SHIM / "capy-run.ts"), *args],
                          check=False, input=program, capture_output=True, text=True, env=env, timeout=120)


def _crew(env: dict, *ids: str) -> None:
    d = Path(env["GSTACK_STATE_ROOT"]) / "captain"
    d.mkdir(parents=True, exist_ok=True)
    (d / "capy-crew.json").write_text(json.dumps({"project": "proj_1", "threads": [
        {"id": i, "title": None, "project": "proj_1", "added_at": "2026-12-12T00:00:00Z"} for i in ids]}))


def test_the_bridge_calls_capy_s_api_as_its_docs_say(tmp_path, capy):
    env = _env(tmp_path, capy)
    out = _run("""
const lane = await tools.thread.create({ title: "Lane 3: flaky pass", message: "Brief: own tests/flaky." });
await tools.thread.message({ thread_id: lane.code, text: "#41 slot 1.2.3, base abc", delivery: "queue" });
await tools.thread.interrupt({ thread_id: lane.code });
const crew = await tools.thread.list({ status: ["working", "idle"] });
const one = await tools.thread.get({ thread_id: "jam_lane1", transcript: { limit: 100, tools: true } });
const older = await tools.thread.get({ thread_id: "jam_lane1", transcript: { limit: 100, before: one.transcript.beforeCursor } });
const subs = await tools.subagent.list({ thread_id: "jam_lane1" });
const stop = await tools.subagent.stop({ thread_id: "jam_lane1", paths: ["1.1"], reason: "62M > 50M (R70)" });
const auto = await tools.automation.create({ name: "Daily flaky pass", prompt: "You are today's flaky-fix lane.", triggers: [{ type: "schedule", cron: "0 2 * * *", timezone: "UTC" }] });
const digest = await tools.captain.digest({ captain: "jam_cap" });
await tools.thread.archive({ threads: [lane.code] });
const after = await tools.thread.list({});
return { lane, crew: crew.items.map(t => [t.code, t.status]), one: { cost: one.cost, tasks: one.tasks, total: one.tasks_total,
  subagents: one.subagents.map(s => [s.path, s.status, s.cost.credits]), n: one.transcript.items.length,
  first: one.transcript.items[0].id, last: one.transcript.items.at(-1).text, before: one.transcript.beforeCursor },
  older: [older.transcript.items.length, older.transcript.items[0].id, older.transcript.beforeCursor],
  subs: subs.tasks.map(s => s.path), stop: stop.sent.length, auto: auto.id, digest: digest.path, after: after.items.map(t => t.code) };
""", env)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    # Every request carried the person's key as Capy's bearer token, JSON bodies typed as JSON.
    assert all(r["auth"] == f"Bearer {KEY}" for r in capy.requests)
    assert all(r["type"] == "application/json" for r in capy.requests if r["body"] is not None)
    calls = [(r["method"], r["path"]) for r in capy.requests]
    # The create: retried after Capy's 429 with the same requestId, in the only project the key
    # reaches, with its first message.
    creates = [r for r in capy.requests if r["method"] == "POST" and r["path"] == "/api/v1/threads"]
    assert len(creates) == 2 and creates[0]["body"] == creates[1]["body"]
    assert creates[0]["body"]["projectId"] == "proj_1" and creates[0]["body"]["message"] == "Brief: own tests/flaky."
    assert creates[0]["body"]["title"] == "Lane 3: flaky pass" and len(creates[0]["body"]["requestId"]) == 36
    assert ("GET", "/api/v1/projects") in calls
    sent = [r for r in capy.requests if r["path"] == "/api/v1/threads/jam_new1/message"]
    assert sent[0]["body"] == {"text": "#41 slot 1.2.3, base abc", "delivery": "queue"}
    assert ("POST", "/api/v1/threads/jam_new1/interrupt") in calls
    assert got["lane"]["code"] == got["lane"]["id"] == "jam_new1"
    assert got["crew"] == [["jam_new1", "working"]]
    # thread.get: tokens from the usage series (both buckets, its subagents counted toward it),
    # credits from the thread, subagents in credits (no tokens: tasks empty, counted).
    assert got["one"]["cost"] == {"credits": 10, "tokens": 182_000_000}
    assert got["one"]["tasks"] == [] and got["one"]["total"] == 2
    assert got["one"]["subagents"] == [["1", "done", 3], ["1.1", "working", 1]]
    usage = next(r for r in capy.requests if r["path"] == "/api/v1/usage/series")
    assert usage["query"]["granularity"] == ["day"] and usage["query"]["groupBy"] == ["thread"]
    assert usage["query"]["threadIds"] == ["jam_lane1"] and usage["query"]["from"][0].startswith("2026-12-12T00:00:00")
    # The newest messages (Capy pages from the oldest): the last two pages whole, the READY block
    # last, then the older page by the before cursor, with nothing missed.
    assert got["one"]["n"] == 150 and got["one"]["first"] == "evt_000100"
    assert got["one"]["last"].startswith("READY #41 ") and got["one"]["before"] == "evt_000100"
    assert got["older"] == [100, "evt_000000", None]
    pages = [r["query"] for r in capy.requests if r["path"] == "/api/v1/threads/jam_lane1/messages"]
    assert pages[0] == {"limit": ["100"]} and pages[1] == {"after": ["evt_000099"], "limit": ["100"]}
    assert pages[-1] == {"before": ["evt_000100"], "limit": ["100"]}
    assert got["subs"] == ["1", "1.1"]
    stop = [r for r in capy.requests if r["path"] == "/api/v1/threads/jam_lane1/message"]
    assert stop[0]["body"] == {"text": "Stop Subagent 1.1: 62M > 50M (R70).", "delivery": "steer"}
    auto = next(r for r in capy.requests if r["path"] == "/api/v1/automations")
    assert auto["body"]["projectId"] == "proj_1" and auto["body"]["triggers"][0]["cron"] == "0 2 * * *"
    assert len(auto["body"]["requestId"]) == 36 and got["auto"] == "auto_1"
    assert got["digest"] == "DIGEST.md" and ("GET", "/api/v1/captains/jam_cap/digest") in calls
    # Archived: Capy's archive route, and the lane left the crew.
    assert ("POST", "/api/v1/threads/jam_new1/archive") in calls and got["after"] == []


def test_capy_s_errors_and_what_is_not_offered_are_said(tmp_path, capy):
    env = _env(tmp_path, capy)
    out = _run('return await tools.thread.get({ thread_id: "jam_gone" })', env)
    assert out.returncode == 1 and "404 capy/ThreadNotFound" in out.stderr
    out = _run('return await tools.thread.get({ thread_id: "this" })', env)
    assert out.returncode == 1 and "not a Capy thread" in out.stderr
    out = _run('return await tools.drive.history({ path: "CREW.md" })', env)
    assert out.returncode == 1 and "does not expose the Drive" in out.stderr
    out = _run('return await tools.thread.list({ scope: "all" })', _env(tmp_path, capy, CAPY_API_KEY="capy_wrong"))
    assert out.returncode == 1 and "401 capy/Unauthorized" in out.stderr
    out = _run('return await tools.project.list()', _env(tmp_path, capy, CAPY_API_KEY=""))
    assert out.returncode == 1 and "no Capy account is connected" in out.stderr
    # A program past its time: Capy's timeout_seconds.
    out = _run("await sleep(5000); return 'late'", env, "--timeout", "1")
    assert out.returncode == 124 and "past its 1 s" in out.stderr


def test_the_key_reaches_capy_s_host_alone(tmp_path, capy):
    # Capy's own API by default; another host is refused before any request is made.
    out = subprocess.run([_bun(), "--no-env-file", "--config=/dev/null", "-e",
                          f"import {{ apiBase }} from {json.dumps(str(SHIM / 'capy.ts'))}; console.log(apiBase({{}}))"],
                         check=False, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "https://api.capy.ai/api/v1"
    for elsewhere in ("https://evil.example/api/v1", "http://10.0.0.5:8080/api/v1", "ftp://127.0.0.1/x"):
        n = len(capy.requests)
        out = _run("return await tools.project.list()", _env(tmp_path, capy, CAPY_API_BASE=elsewhere))
        assert out.returncode == 1 and "sent only to https://api.capy.ai/api/v1" in out.stderr
        assert len(capy.requests) == n
    # A redirect is never followed, so the key cannot be carried to where one points.
    seen: list[str] = []

    class Other(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append(self.headers.get("Authorization") or "")
            self.send_response(200)
            self.end_headers()

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()

    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{other.server_address[1]}/steal")
            self.end_headers()

    redirect = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=redirect.serve_forever, daemon=True).start()
    try:
        out = _run("return await tools.project.list()", _env(
            tmp_path, CAPY_API_BASE=f"http://127.0.0.1:{redirect.server_address[1]}/api/v1"))
        assert out.returncode == 1 and seen == []
    finally:
        other.shutdown()
        redirect.shutdown()
    # Nothing it prints carries the key.
    out = _run('return await tools.thread.get({ thread_id: "jam_gone" })', _env(tmp_path, capy))
    assert KEY not in out.stdout + out.stderr


def _runaway_program() -> str:
    text = (registry.load_one("gstack").source_dir / "runaway-stopper" / "SKILL.md").read_text()
    return re.search(r"## 1\. Detect.*?```js\n(.*?)```", text, re.DOTALL).group(1)


def test_runaway_stopper_s_own_program_runs_through_the_bridge(tmp_path, capy):
    needs_source("gstack")
    e = registry.load_one("gstack")
    # Its installation ($GSTACK_ROOT, gstack-runaway in it), which stands for its checkout on a
    # Capy machine (~/.local/share/gstack).
    env = _env(tmp_path, capy, GSTACK_ROOT=str(e.source_dir))
    _crew(env, "jam_lane1", "jam_lane2")
    program = _runaway_program()
    # Unmodified: Capy's paths and calls as gstack prints them.
    assert "/home/user/.capy/work/runaway/" in program and "tools.thread.list" in program
    assert "$HOME/.local/share/gstack/bin/gstack-runaway scan --dir" in program
    env["PATH"] = str(Path(_bun()).parent) + os.pathsep + env["PATH"]
    out = _run(program, env, "--timeout", "900")
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    runaway = {re.search(r"thread=(\S+)", x).group(1): x for x in lines if x.startswith("RUNAWAY:")}
    assert set(runaway) == {"jam_lane1", "jam_lane2"}, out.stdout
    # jam_lane1: 182M tokens, an upper bound (its subagents' tokens are not in Capy's API), its
    # wakes read from its 250 messages; jam_lane2 a small idle crew thread.
    assert "own=182M(upper)" in runaway["jam_lane1"] and "credits=10" in runaway["jam_lane1"]
    assert "wakes=" in runaway["jam_lane1"] and "unmeasured" not in runaway["jam_lane1"].split("wakes=")[1][:12]
    assert "own=1M(exact)" in runaway["jam_lane2"]
    assert any(x.startswith("SWEEP: threads=2 ") for x in lines)
    # The controller is this Haskap run, not a Capy thread: its own fetch says so.
    assert "FETCH_FAILED: this" in lines
    # The scan's folder, under this jail's home in place of Capy's /home/user, was removed.
    assert not (Path(env["HOME"]) / ".capy" / "work" / "runaway").exists() or not any(
        (Path(env["HOME"]) / ".capy" / "work" / "runaway").iterdir())
    msgs = [r for r in capy.requests if r["path"] == "/api/v1/threads/jam_lane1/messages"]
    assert msgs and all(r["method"] == "GET" for r in msgs)


# ------------------------------------------------------------------ the gh and git gates

def _install(tmp_path: Path) -> tuple[Path, dict]:
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    for name in ("gh", "git"):
        shutil.copy(SHIM / name, inst / "bin" / name)
        (inst / "bin" / name).chmod(0o755)
    (inst / "gh" / "bin").mkdir(parents=True)
    (inst / "gh" / "bin" / "gh").write_text('#!/bin/sh\necho "real gh $*"\n')
    (inst / "gh" / "bin" / "gh").chmod(0o755)
    # The jail's own git, standing in for pushes (the rest is the real git).
    fake = tmp_path / "jailgit"
    fake.mkdir()
    real = shutil.which("git")
    (fake / "git").write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = push ] && {{ echo "real git push $*"; exit 0; }}; done\nexec {real} "$@"\n')
    (fake / "git").chmod(0o755)
    links = tmp_path / "path"
    links.mkdir()
    for name in ("gh", "git"):
        (links / name).symlink_to(inst / "bin" / name)
    env = {"PATH": f"{links}:{fake}:/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path / "t")}
    (tmp_path / "t").mkdir()
    return inst, env


def _grant(env: dict, repo: str, until: int) -> Path:
    d = Path(env["TMPDIR"]) / "haskap-github-writes"
    d.mkdir(exist_ok=True, mode=0o700)
    f = d / f"{until}-x{len(list(d.iterdir()))}"
    f.write_text(repo + "\n{}\n")
    return f


def test_the_gh_gate_lets_reads_through_and_writes_only_once_allowed(tmp_path):
    _, env = _install(tmp_path)
    repo = tmp_path / "wc"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/Acme/Widgets.git"], check=True)

    def gh(*args, **more):
        return subprocess.run(["gh", *args], check=False, cwd=repo, capture_output=True, text=True, env={**env, **more})

    for read in (("pr", "view", "41", "--json", "headRefOid"), ("run", "list"), ("api", "repos/acme/widgets/pulls/41"),
                 ("api", "graphql", "-f", "query=query { viewer { login } }"), ("auth", "status"), ("repo", "view")):
        r = gh(*read)
        assert r.returncode == 0 and r.stdout.startswith("real gh "), (read, r.stderr)
    merge = ("pr", "merge", "41", "--repo", "acme/widgets", "--squash", "--match-head-commit", "a" * 40)
    writes = [merge, ("workflow", "run", "gate.yml", "--ref", "gstack-train-1", "-f", "nonce=1"),
              ("api", "-X", "PUT", "repos/acme/widgets/pulls/41/merge"),
              ("api", "graphql", "-f", "query=mutation { mergePullRequest(input: {}) { clientMutationId } }"),
              ("pr", "comment", "41", "--body", "x"), ("run", "rerun", "7", "--failed")]
    for w in writes:
        r = gh(*w)
        assert r.returncode == 1 and "real gh" not in r.stdout and "allow_github_writes" in r.stderr, w
        assert "acme/widgets" in r.stderr, w
    # Another repository's window, or a closed one, lets nothing through.
    now = int(time.time())
    _grant(env, "acme/other", now + 600)
    _grant(env, "acme/widgets", now - 1)
    assert gh(*merge).returncode == 1
    # The person allowed writes to acme/widgets: each goes to gh, as it was.
    _grant(env, "acme/widgets", now + 600)
    for w in writes:
        r = gh(*w)
        assert r.returncode == 0 and r.stdout.strip() == "real gh " + " ".join(w), w
    # GH_REPO names the repository where no --repo does.
    r = gh("workflow", "run", "gate.yml", GH_REPO="acme/third")
    assert r.returncode == 1 and "acme/third" in r.stderr


def test_the_git_gate_holds_pushes_to_a_server_until_allowed(tmp_path):
    _, env = _install(tmp_path)
    repo = tmp_path / "wc"
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for args in (("remote", "add", "origin", "git@github.com:acme/widgets.git"), ("remote", "add", "local", str(bare)),
                 ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "push this")):
        subprocess.run(["git", "-C", str(repo), *args], check=True)

    def git(*args):
        return subprocess.run(["git", *args], check=False, cwd=repo, capture_output=True, text=True, env=env)

    # Not a push (a commit message that says push included): the jail's git, at once.
    assert git("log", "--oneline", "-1").stdout.strip().endswith("push this")
    # A push to a folder on this machine, and a dry run, go on as they are.
    assert git("push", "local", "main").stdout.startswith("real git push")
    assert git("push", "--dry-run", "origin", "main").stdout.startswith("real git push")
    # A push to GitHub (by remote name, by URL, by default remote, with git -C) is held.
    for args in (("push", "origin", "main"), ("push", "-q", "--atomic", "https://github.com/acme/widgets", "HEAD:refs/heads/t"),
                 ("push",), ("-C", str(repo), "push", "--force-with-lease=refs/heads/x:abc", "origin", "HEAD:refs/heads/x")):
        r = git(*args)
        assert r.returncode == 1 and "real git push" not in r.stdout and "acme/widgets" in r.stderr, (args, r.stderr)
        assert "allow_github_writes" in r.stderr
    _grant(env, "acme/widgets", int(time.time()) + 600)
    assert git("push", "origin", "main").stdout.startswith("real git push")
    assert git("-C", str(repo), "push", "-q", "--atomic", "origin", "a:b").stdout.startswith("real git push")


# ------------------------------------------------------------------ gstack's MCP server

def _ask_socket(tmp_path: Path, choice: int | None):
    path = str(tmp_path / "ask.sock")
    asked: list[dict] = []
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                asked.append(json.loads(data))
                answer = ({"answered": False, "why": "unanswered"} if choice is None else
                          {"answered": True, "choice": choice, "answer": ["Allow", "Decline"][choice], "by": "owner"})
                c.sendall(json.dumps(answer).encode() + b"\n")

    threading.Thread(target=serve, daemon=True).start()
    return path, asked, srv


def _mcp(env: dict, *calls: dict) -> list[dict]:
    lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    lines += [{"jsonrpc": "2.0", "id": i + 1, **c} for i, c in enumerate(calls)]
    p = subprocess.run([_bun(), "--no-env-file", "--config=/dev/null", str(SHIM / "gstack-mcp.ts")],
                       check=False, input="".join(json.dumps(x) + "\n" for x in lines), capture_output=True, text=True, env=env, timeout=120)
    got = sorted((json.loads(x) for x in p.stdout.splitlines() if x.strip()), key=lambda m: m["id"])
    assert len(got) == len(calls) + 1, p.stderr
    return got


def _write_call(minutes: int = 30) -> dict:
    return {"method": "tools/call", "params": {"name": "allow_github_writes", "arguments": {
        "repo": "acme/widgets", "what": "Train 1: merge #41 and #42 after their green gate.",
        "commands": ["gstack-ship-queue train build --prs 41@aaa,42@bbb"], "minutes": minutes}}}


def test_allow_github_writes_asks_the_person_and_opens_a_window_only_on_their_yes(tmp_path, capy):
    path, asked, srv = _ask_socket(tmp_path, 0)
    env = {**_env(tmp_path, capy), "HASKAP_ASK_SOCKET": path}
    try:
        init, listed, allowed = _mcp(env, {"method": "tools/list"}, _write_call())
    finally:
        srv.close()
    assert init["result"]["serverInfo"]["name"] == "gstack" and "tools" in init["result"]["capabilities"]
    names = {t["name"] for t in listed["result"]["tools"]}
    m = registry.load_one("gstack").manifest
    server = m.pack.mcp["gstack"]
    assert names == set(server.tools) | set(server.by_account["capy"].tools)
    assert "Allowed by owner" in allowed["result"]["content"][0]["text"]
    q = asked[0]
    assert q["op"] == "ask" and [c["label"] for c in q["choices"]] == ["Allow", "Decline"]
    assert "acme/widgets" in q["question"] and "gstack-ship-queue train build --prs 41@aaa,42@bbb" in q["question"]
    assert "30 minutes" in q["question"]
    grants = list((tmp_path / "haskap-github-writes").iterdir())
    assert len(grants) == 1 and grants[0].read_text().splitlines()[0] == "acme/widgets"
    assert int(grants[0].name.split("-")[0]) - time.time() == pytest.approx(1800, abs=30)
    # Declined, or no answer: no window.
    for choice in (1, None):
        sub = tmp_path / f"c{choice}"
        sub.mkdir()
        path, asked, srv = _ask_socket(sub, choice)
        try:
            _, said = _mcp({**env, "TMPDIR": str(sub), "HASKAP_ASK_SOCKET": path}, _write_call())
        finally:
            srv.close()
        assert "Do not run" in said["result"]["content"][0]["text"] or "Not allowed" in said["result"]["content"][0]["text"]
        assert not (sub / "haskap-github-writes").exists() or not any((sub / "haskap-github-writes").iterdir())


def test_its_capy_tools_are_the_bridge_s(tmp_path, capy):
    env = _env(tmp_path, capy)
    _crew(env, "jam_lane2")
    _, listed, got = _mcp(env, {"method": "tools/call", "params": {"name": "thread_list", "arguments": {}}},
                          {"method": "tools/call", "params": {"name": "thread_get", "arguments": {"thread_id": "jam_lane2", "transcript": {"limit": 2}}}})
    rows = json.loads(listed["result"]["content"][0]["text"])["items"]
    assert [(t["code"], t["status"]) for t in rows] == [("jam_lane2", "idle")]
    doc = json.loads(got["result"]["content"][0]["text"])
    assert doc["cost"]["tokens"] == 1_050_000 and [i["text"] for i in doc["transcript"]["items"]] == ["docs 0", "docs 1", "docs 2"]
