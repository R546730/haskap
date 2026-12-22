# harness/subscription/antigravity_runtime.py
# Purpose: Drives the pinned Antigravity CLI (``agy acp``, the Agent Client Protocol over stdio, in
#   its own sandbox) for turns on Sign in with Google (Antigravity), with Haskap's tools only.
# Used by: harness.subscription.broker (Session._start_antigravity),
#   tests/subscriptions/test_antigravity*.
#
# Google documents ACP as the way an editor runs the CLI as its agent
# (antigravity.google/docs/cli/acp), and the Antigravity terms permit "running the unmodified
# Antigravity harness through its supported interfaces", "wrapping it with a third-party user
# interface (e.g., via agent client protocol)" and "calling it as a tool or subagent from another
# harness" (docs/models/providers-policy.md). One session is one process of the unmodified CLI
# (antigravity_cli.command: bubblewrap, its own HOME, its own folder only) with:
# * the role's instructions as a custom agent of the session's own (``.agents/agents/haskap.md`` in
#   the session's working folder, chosen with ``--agent``): its body is the whole system prompt,
#   ``excludeDefaultComponents: true`` leaves out the CLI's own prompt sections and built-in tools,
#   and ``tools: []`` names none of them (checked on the pinned 1.6.1 against a local stand-in
#   model, 2026-12-21: the model is offered Haskap's tools and the CLI's ``list_resources``,
#   ``read_resource`` (of Haskap's MCP server) and ``manage_task`` (background tasks, which nothing
#   can start without a command tool), and nothing else);
# * Haskap's tools through Haskap's MCP bridge, given in ``session/new`` and offered to the model
#   at once (``_meta.antigravity.eagerMcpServers``), as ``mcp_haskap_<tool>``;
# * every permission the CLI asks for answered by Haskap: Haskap's tools approved once, anything
#   else rejected (``_answer``).
# The request grant: the CLI reports each model request's tokens as it ends (``usage_update`` with
# ``_meta.antigravity.turnUsage``), and asks Haskap's permission before each Haskap tool runs, after
# that report. A tool's result goes back to the model in a new request, so the permission is the
# hop Haskap holds: at the grant it is answered ``cancelled`` and the turn cancelled, and no request
# follows. The CLI's own calls of the model Haskap cannot see are counted all the same: a session's
# first turn makes one more, a short title for the conversation (``TITLE_REQUESTS``).
# A failure the CLI reports comes as the turn's own words (``⚠ agent executor error: ...: Error
# <code>, Message: <text>, Status: <STATUS>``), the turn still ending ``end_turn``: it is read from
# there (``_error_of``).

from __future__ import annotations

import base64
import contextlib
import json
import mimetypes
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from harness.paths import local_only
from harness.runtime import file_lock, run_control
from harness.runtime.run_env import subprocess_env
from harness.subscription import antigravity_cli as cli
from harness.subscription import classify
from harness.subscription.codex_runtime import (
    BRIDGE,
    RpcError,
    RuntimeUnavailable,
    TurnResult,
)

PROVIDER = "antigravity"
MCP_SERVER = "haskap"
TOOL_PREFIX = f"mcp_{MCP_SERVER}_"
AGENT = "haskap"
ACP_VERSION = 1
# Tools of the CLI's own the model is offered beside Haskap's (see above): reading Haskap's MCP
# server's resources, and background tasks, which nothing can start. Any other tool of its own that
# runs breaks the boundary.
OWN_ALLOWED = ("list_resources", "read_resource", "manage_task")
# The model requests a session's first turn makes beyond the turn's own: the conversation's title.
TITLE_REQUESTS = 1
_ERROR = re.compile(r"agent executor error:.*?Error (\d{3})(?:, Message: (.*?))?(?:, Status: "
                    r"([A-Z_]+))?(?:, Details:|$)", re.DOTALL)


# Returns: The instruction to answer with one JSON object matching ``schema`` ("" without one):
#   ACP has no structured-output field.
def schema_note(schema: dict | None) -> str:
    if not schema:
        return ""
    return ("\n\nWhen you have finished, reply with only one JSON object, with no other text, "
            "that matches this JSON schema:\n" + json.dumps(schema, separators=(",", ":")))


# Returns: The session's agent file: Haskap's role as its whole system prompt, none of the CLI's own
#   prompt sections or tools.
def agent_file(instructions: str) -> str:
    body = instructions.strip() or "Follow the instructions in the message."
    return ("---\n" f"name: {AGENT}\n"
            "description: A Haskap role, with Haskap's tools only\n"
            "tools: []\nexcludeDefaultComponents: true\n---\n" f"{body}\n")


# Returns: The failure the CLI said in the turn's words ``text``, as {code, message, statusCode,
#   status}, or None when it said none.
def _error_of(text: str) -> dict | None:
    if "agent executor error" not in text:
        return None
    m = _ERROR.search(text)
    status = int(m.group(1)) if m else None
    return {"code": "antigravity_error", "statusCode": status,
            "status": (m.group(3) or "") if m else "",
            "message": ((m.group(2) or "").strip() if m else "") or text.strip()[:400]}


# One role session on the Antigravity CLI: ``start``, ``start_thread``/``resume_thread``,
# ``run_turn``, ``interrupt``, ``close``; the same calls as ``codex_runtime.AppServer``.
class AntigravityRuntime:
    # Inputs: ``instructions`` the role's system prompt; ``tools_socket`` Haskap's tool server for
    #   the session; ``on_item`` gets each completed ``mcpToolCall`` and the ``agentMessage``;
    #   ``context`` the call's context strategy. The session has no web search of its own here.
    def __init__(self, *, instructions: str, tools_socket: Path | None = None, on_item=None,
                 context=None, **_ignored):
        self.instructions = instructions
        self.tools_socket = Path(tools_socket) if tools_socket else None
        self.on_item = on_item
        self.on_started = None
        self.context = context
        self.boundary: dict = {}
        self.proc: subprocess.Popen | None = None
        self._ident: run_control.Identity | None = None
        self._plock = threading.Lock()
        self._wlock = threading.Lock()
        self._tag = threading.Lock()
        self._next = 0
        self._pending: dict[int, tuple[threading.Event, list]] = {}
        self._events: queue.Queue = queue.Queue()
        self._cut = False
        self._name = uuid.uuid4().hex[:12]
        self.workdir: Path | None = None
        self.stderr_tail: list[str] = []
        self.declined: list[str] = []
        # The running turn: its grant and the requests it made so far (``_answer``).
        self._grant: dict | None = None
        # Sessions opened in this process whose first turn has not run (their title request).
        self._fresh: set[str] = set()
        self.model = ""

    # ---- process

    # Checks the CLI can run, makes the session's working folder with its agent file, copies the
    # MCP bridge, starts ``agy acp --agent haskap`` in its sandbox and ``initialize``s it.
    # Returns: The CLI's ``initialize`` answer.
    # Errors: RuntimeUnavailable when it cannot run or speaks another ACP version; RpcError.
    def start(self) -> dict:
        why = cli.refusal()
        if why:
            raise RuntimeUnavailable(why)
        try:
            cli.prepare_home()
            self.workdir = cli.work_root() / self._name
            agents = self.workdir / ".agents" / "agents"
            agents.mkdir(parents=True, exist_ok=True)
            for d in (self.workdir, self.workdir / ".agents", agents):
                os.chmod(d, 0o700)
            (agents / f"{AGENT}.md").write_text(agent_file(self.instructions), encoding="utf-8")
            bridge = cli.antigravity_home() / "mcp_bridge.py"
            if not bridge.is_file() or bridge.read_text(encoding="utf-8") != BRIDGE.read_text(
                    encoding="utf-8"):
                bridge.write_text(BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
            argv = cli.command("acp", "--agent", AGENT, workdir=self.workdir,
                               sockets=[self.tools_socket] if self.tools_socket else [])
        except (OSError, cli.Unavailable) as exc:
            raise RuntimeUnavailable(f"the Antigravity CLI could not be prepared: {exc}") from exc
        extra = dict(self.context.settings) if self.context is not None else {}
        with self._plock:
            if self._cut:
                raise RuntimeUnavailable("the connection was turned off")
            try:
                # (cli.env is built by subprocess_env already; passed through it at the spawn
                # too, with the stand-in model's placeholder key its only credential.)
                grant = ({"GEMINI_API_KEY": "standin-key"}
                         if local_only() and cli.standin_model() else None)
                self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE, text=True, bufsize=1,
                                             env=subprocess_env(cli.env(**extra),
                                                                harness_tools=False, grant=grant),
                                             cwd=str(self.workdir),
                                             start_new_session=True)
            except OSError as exc:
                raise RuntimeUnavailable(f"the Antigravity CLI did not start: {exc}") from exc
            self._ident = run_control.identify(self.proc.pid)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        got = self.request("initialize", {"protocolVersion": ACP_VERSION, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}})
        if not isinstance(got, dict) or got.get("protocolVersion") != ACP_VERSION:
            self.close()
            raise RuntimeUnavailable("the Antigravity CLI speaks another version of ACP")
        found = cli.installed() or {}
        self.boundary = {"runtime": "antigravity", "cli_version": str(found.get("version") or ""),
                         "sandbox": "bwrap", "writable": str(cli.antigravity_home()),
                         "tool_server": str(self.tools_socket) if self.tools_socket else "",
                         "standin": bool(found.get("standin")), "native_tools": False,
                         "own_tools_offered": list(OWN_ALLOWED), "agent": AGENT,
                         "working_dir": str(self.workdir), "working_dir_empty": True,
                         "mcp_command": (["python3", "-I", "mcp_bridge.py"]
                                         if self.tools_socket else []),
                         "credential_owner": "antigravity-cli", "telemetry": "off",
                         "updates": "off",
                         "network": "loopback stand-ins" if cli.way() is None else
                         {"gate": list(cli.HOSTS)}}
        if self.context is not None:
            self.boundary["context"] = {"behaviour": self.context.behaviour,
                                        "working": self.context.working,
                                        "settings": dict(self.context.settings)}
        return got

    # The connection was turned off: kills the CLI's process tree; no process starts after this.
    def cut(self) -> None:
        with self._plock:
            self._cut = True
            p, ident = self.proc, self._ident
        if ident is not None:
            run_control.end_group(ident, grace=0, term=False)
        if p is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(timeout=5)

    # After ``cut`` on a Disconnect: removes the session's working folder.
    def purge(self) -> None:
        if self.workdir is not None:
            file_lock.rmtree(self.workdir, ignore_errors=True)

    # Ends the CLI's process and removes the session's working folder. The CLI keeps its record
    # of the conversation, in its own folder.
    def close(self) -> None:
        p, ident, self.proc = self.proc, self._ident, None
        if p is not None:
            with contextlib.suppress(OSError):
                p.stdin.close()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if ident is not None:
                    run_control.end_group(ident, grace=0, term=False)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(timeout=5)
        if self.workdir is not None:
            file_lock.rmtree(self.workdir, ignore_errors=True)

    # Whether the CLI process is running.
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # ---- wire

    # Writes one JSON-RPC line under the write lock.
    # Errors: RuntimeUnavailable when the CLI is not running.
    def _send(self, msg: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeUnavailable("the Antigravity CLI is not running")
        with self._wlock:
            try:
                self.proc.stdin.write(json.dumps(msg) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise RuntimeUnavailable("the Antigravity CLI is not running") from exc

    # Sends a JSON-RPC request and waits for its answer.
    # Returns: Its ``result``.
    # Errors: RpcError for an error answer; RuntimeUnavailable when none comes within ``timeout``.
    def request(self, method: str, params: dict, timeout: float = 120):
        done: tuple[threading.Event, list] = (threading.Event(), [])
        with self._tag:
            self._next += 1
            rid = self._next
            self._pending[rid] = done
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except BaseException:
            self._pending.pop(rid, None)
            raise
        if not done[0].wait(timeout):
            self._pending.pop(rid, None)
            raise RuntimeUnavailable(f"the Antigravity CLI did not answer {method}")
        msg = done[1][0]
        if "error" in msg:
            raise RpcError(method, msg["error"])
        return msg.get("result")

    # Reads the CLI's output in order: answers its requests (``_answer``), hands responses to the
    # requests waiting for them, and queues each notification and each prompt's answer. At the end
    # queues ``_exit`` and fails every request still waiting.
    def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        with contextlib.suppress(OSError, ValueError):
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and "method" in msg:
                    self._answer(msg)
                elif "id" in msg:
                    waiting = self._pending.pop(msg["id"], None)
                    if waiting is not None:
                        waiting[1].append(msg)
                        waiting[0].set()
                    else:
                        self._events.put({"method": "_answered", "message": msg})
                else:
                    self._events.put(msg)
        self._events.put({"method": "_exit"})
        for _rid, waiting in list(self._pending.items()):
            waiting[1].append({"error": {"message": "the Antigravity CLI exited"}})
            waiting[0].set()

    # Keeps the last 40 lines of the CLI's stderr.
    def _read_err(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.rstrip()[:400]])[-40:]

    # Answers the CLI's requests. A permission for one of Haskap's tools is approved once, unless
    # the turn has made its whole grant: then the turn is cancelled and the permission answered
    # ``cancelled``, so the tool never runs and no request follows. Every other permission is
    # rejected; any other method gets error -32601.
    def _answer(self, msg: dict) -> None:
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "session/request_permission":
            call = params.get("toolCall") or {}
            name = str(call.get("name") or call.get("title") or "")
            ok = name.startswith(TOOL_PREFIX)
            g = self._grant
            if ok and g is not None and g["max"] is not None and g["requests"] >= g["max"]:
                g["held"] = True
                with contextlib.suppress(RuntimeUnavailable):
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                        "outcome": {"outcome": "cancelled"}}})
                self.interrupt(str(params.get("sessionId") or ""))
                return
            if not ok:
                self.declined.append(name or method)
            offered = [o for o in params.get("options") or [] if isinstance(o, dict)]
            want = "allow_once" if ok else "reject_once"
            pick = next((o.get("optionId") for o in offered if o.get("kind") == want), None) \
                or next((o.get("optionId") for o in offered
                         if str(o.get("kind") or "").startswith("allow" if ok else "reject")),
                        None)
            if pick is None and not ok:
                with contextlib.suppress(RuntimeUnavailable):
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                        "outcome": {"outcome": "cancelled"}}})
                return
            with contextlib.suppress(RuntimeUnavailable):
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "outcome": {"outcome": "selected", "optionId": pick or ""}}})
            return
        self.declined.append(method)
        with contextlib.suppress(RuntimeUnavailable):
            self._send({"jsonrpc": "2.0", "id": msg["id"],
                        "error": {"code": -32601, "message": "not supported by Haskap"}})

    # ---- sessions

    # The session's MCP servers and its request to offer Haskap's tools at once.
    def _session_params(self) -> dict:
        servers = []
        if self.tools_socket is not None:
            bridge = cli.antigravity_home() / "mcp_bridge.py"
            servers.append({"name": MCP_SERVER, "command": cli.system_python(),
                            "args": ["-I", str(bridge), str(self.tools_socket)], "env": []})
        return {"cwd": str(self.workdir), "mcpServers": servers,
                "_meta": {"antigravity": {"eagerMcpServers": [MCP_SERVER] if servers else []}}}

    # Sets the session's model (its id names its thinking level, as the CLI's ``models`` lists it).
    def _set_model(self, sid: str, model: str) -> None:
        if model:
            self.request("session/set_model", {"sessionId": sid, "modelId": model})

    # Returns: {"id"}: a new conversation of the CLI's, on ``model``.
    # Errors: RpcError, RuntimeUnavailable.
    def start_thread(self, *, model: str, instructions: str) -> dict:
        self.model = model
        got = self.request("session/new", self._session_params())
        sid = str((got or {}).get("sessionId") or "")
        if not sid:
            raise RuntimeUnavailable("the Antigravity CLI opened no session")
        self._set_model(sid, model)
        self._fresh.add(sid)
        return {"id": sid}

    # Returns: {"id"} of a conversation the CLI keeps, loaded into this process.
    # Errors: RpcError when the CLI has no record of it.
    def resume_thread(self, thread_id: str, *, model: str, instructions: str) -> dict:
        self.model = model
        try:
            uuid.UUID(str(thread_id))
        except ValueError:
            raise RpcError("resume", {"message": "not an Antigravity conversation id"}) from None
        self.request("session/load", {"sessionId": thread_id, **self._session_params()})
        while True:
            # (Loading replays the conversation as updates: they belong to no turn.)
            try:
                self._events.get_nowait()
            except queue.Empty:
                break
        self._set_model(thread_id, model)
        return {"id": thread_id}

    # Cancels the running turn of ``thread_id`` (a notification: the CLI answers the prompt).
    def interrupt(self, thread_id: str, turn_id: str = "") -> None:
        if thread_id:
            with contextlib.suppress(RuntimeUnavailable):
                self._send({"jsonrpc": "2.0", "method": "session/cancel",
                            "params": {"sessionId": thread_id}})

    # ---- a turn

    # Returns: The prompt's content blocks: the text, and each picture by its bytes.
    def _blocks(self, inputs: list[dict], text: str) -> list[dict]:
        out = [{"type": "text", "text": text}]
        for i in inputs:
            if i.get("type") == "localImage" and i.get("path"):
                p = Path(str(i["path"]))
                with contextlib.suppress(OSError):
                    mime = mimetypes.guess_type(p.name)[0] or "image/png"
                    out.append({"type": "image", "mimeType": mime,
                                "data": base64.b64encode(p.read_bytes()).decode()})
        return out

    # Runs one turn: ``inputs`` (text, and pictures as ``localImage`` paths).
    # Returns: The TurnResult: completed with the answer, or failed with its error (a Haskap stop:
    #   ``haskapRequestBound``, ``haskapTimeout``, ``haskapCancelled``, ``haskapTurnedOff``,
    #   ``haskap_boundary``; or the CLI's: ``antigravity_error``, ``haskapRuntimeExited``).
    # ``on_text``, when given, gets the reply so far.
    def run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                 effort: str | None = None, timeout: float = 5400,
                 cancelled=lambda: False, max_requests: int | None = None,
                 idle_seconds: float | None = None, on_text=None) -> TurnResult:
        from harness.subscription import draft_text

        out = TurnResult(turn_id=f"{thread_id}:{time.time_ns()}", status="inProgress")
        text = "\n\n".join(str(i.get("text") or "") for i in inputs if i.get("type") == "text")
        text += schema_note(output_schema)
        if self._cut:
            out.status, out.error = "failed", {"code": "haskapTurnedOff",
                                               "message": "the connection was turned off"}
            return out
        title = TITLE_REQUESTS if thread_id in self._fresh else 0
        self._fresh.discard(thread_id)
        if title:
            # The conversation's title: a request of the CLI's own, counted with the turn's.
            out.requests += title
            out.request_usage.append({"model": "", "inputTokens": 0, "outputTokens": 0,
                                      "cachedInputTokens": 0, "title": True})
        self._grant = {"max": None if max_requests is None else max(1, int(max_requests)),
                       "requests": out.requests, "held": False}
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                break
        with self._tag:
            self._next += 1
            rid = self._next
        draft = draft_text.Draft(on_text)
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                        "params": {"sessionId": thread_id,
                                   "prompt": self._blocks(inputs, text)}})
        except RuntimeUnavailable as exc:
            out.status, out.error = "failed", {"code": "haskapRuntimeExited", "message": str(exc)}
            self._grant = None
            return out
        try:
            return self._drive(rid, thread_id, out, timeout, cancelled, idle_seconds, draft)
        finally:
            self._grant = None

    # Reads the turn's updates to its answer, stopping it at a broken boundary, the time limit,
    # a cancel or the connection turned off.
    def _drive(self, rid: int, sid: str, out: TurnResult, timeout, cancelled, idle_seconds,
               draft) -> TurnResult:
        deadline = time.monotonic() + float(timeout)
        last = time.monotonic()
        calls: dict[str, dict] = {}
        messages: dict[str, list[str]] = {}
        order: list[str] = []
        before = {"inputTokens": 0, "outputTokens": 0, "cachedInputTokens": 0}
        stop: dict = {}
        answer: dict | None = None
        g = self._grant or {}
        while True:
            if not stop:
                if self._cut:
                    stop = {"code": "haskapTurnedOff", "message": "the connection was turned off"}
                elif cancelled():
                    stop = {"code": "haskapCancelled", "message": "the turn was cancelled"}
                elif time.monotonic() > deadline:
                    stop = {"code": "haskapTimeout",
                            "message": f"the turn did not end within {int(timeout)}s"}
                elif idle_seconds and time.monotonic() - last > float(idle_seconds):
                    stop = {"code": "haskapStreamIdle",
                            "message": f"nothing came for {int(idle_seconds)}s",
                            "idle_seconds": idle_seconds}
                if stop:
                    self.interrupt(sid)
                    stop["at"] = time.monotonic()
            elif time.monotonic() - stop["at"] > 30:
                # The CLI did not answer the cancel: its process is ended.
                self.cut_process()
            draft.tick()
            try:
                ev = self._events.get(timeout=0.25)
            except queue.Empty:
                continue
            last = time.monotonic()
            method = ev.get("method")
            if method == "_exit":
                break
            if method == "_answered":
                msg = ev.get("message") or {}
                if msg.get("id") == rid:
                    answer = msg
                    break
                continue
            if method != "session/update":
                continue
            params = ev.get("params") or {}
            if str(params.get("sessionId") or "") != sid:
                continue
            up = params.get("update") or {}
            kind = up.get("sessionUpdate")
            if kind == "usage_update":
                turn = ((up.get("_meta") or {}).get("antigravity") or {}).get("turnUsage")
                if isinstance(turn, dict):
                    now = {"inputTokens": int(turn.get("inputTokens") or 0),
                           "outputTokens": int(turn.get("outputTokens") or 0),
                           "cachedInputTokens": int(turn.get("cachedReadTokens") or 0)}
                    # (Each report is the turn's total so far: one more model request ended.)
                    out.requests += 1
                    g["requests"] = out.requests
                    out.request_usage.append({"model": self.model, **{
                        k: max(0, now[k] - before[k]) for k in now}})
                    before = now
            elif kind == "agent_message_chunk":
                content = up.get("content") or {}
                mid = str(up.get("messageId") or "")
                if content.get("type") == "text" and not stop:
                    if mid not in messages:
                        messages[mid] = []
                        order.append(mid)
                    messages[mid].append(str(content.get("text") or ""))
                    draft.add(content.get("text"), mid)
            elif kind in ("tool_call", "tool_call_update"):
                cid = str(up.get("toolCallId") or "")
                c = calls.setdefault(cid, {"tool": "", "arguments": {}, "done": False})
                name = str(up.get("name") or c["tool"] or "")
                c["tool"] = name
                if isinstance(up.get("rawInput"), dict):
                    c["arguments"] = {k: v for k, v in up["rawInput"].items()
                                      if k != "toolSummary"}
                status = str(up.get("status") or "")
                ours = name.startswith(TOOL_PREFIX)
                if kind == "tool_call" and ours and self.on_started is not None:
                    self.on_started({"type": "mcpToolCall", "id": cid,
                                     "tool": name[len(TOOL_PREFIX):],
                                     "arguments": c["arguments"], "status": "inProgress"})
                if status not in ("completed", "failed") or c["done"]:
                    continue
                c["done"] = True
                if not ours:
                    if status == "completed" and name not in OWN_ALLOWED and not stop:
                        stop = {"code": "haskap_boundary",
                                "message": f"the Antigravity CLI ran its own tool "
                                           f"{name or '(unnamed)'!r}, which Haskap does not allow"}
                        self.boundary["broken"] = stop["message"]
                        self.interrupt(sid)
                        stop["at"] = time.monotonic()
                    continue
                body = "".join(str((b.get("content") or {}).get("text") or "")
                               for b in up.get("content") or [] if isinstance(b, dict))
                item = {"type": "mcpToolCall", "server": MCP_SERVER, "id": cid,
                        "tool": name[len(TOOL_PREFIX):], "arguments": c["arguments"],
                        "status": "failed" if status == "failed" else "completed",
                        "error": {"message": body[:400]} if status == "failed" else None,
                        "result": {"content": [{"type": "text", "text": body[:4000]}]}}
                out.items.append(item)
                if self.on_item is not None:
                    self.on_item(item)
        texts = ["".join(messages[m]).strip() for m in order]
        texts = [t for t in texts if t]
        said = texts[-1] if texts else ""
        failure = _error_of(said)
        out.text = "" if failure else said
        if out.text and self.on_item is not None:
            self.on_item({"type": "agentMessage", "text": out.text})
        out.usage = {k: sum(int(u.get(k) or 0) for u in out.request_usage)
                     for k in ("inputTokens", "outputTokens", "cachedInputTokens")}
        out.collection = {"source": "antigravity-acp", "answered": bool(out.text),
                          "messages": len(texts)}
        result = (answer or {}).get("result") if isinstance((answer or {}).get("result"),
                                                            dict) else None
        if g.get("held") and not stop:
            stop = {"code": "haskapRequestBound",
                    "message": f"stopped at the request bound of {g.get('max')}"}
        if stop:
            stop.pop("at", None)
            out.status, out.error = "failed", stop
        elif failure is not None:
            out.status, out.error = "failed", failure
        elif result is not None and result.get("stopReason") == "end_turn":
            out.status = "completed"
        elif answer is not None and "error" in answer:
            e = answer.get("error") or {}
            out.status, out.error = "failed", {"code": "antigravity_error",
                                               "message": str(e.get("message") or "")[:400],
                                               "statusCode": None, "status": ""}
        elif result is not None:
            out.status, out.error = "failed", {
                "code": "antigravity_stopped",
                "message": f"the Antigravity CLI ended the turn: {result.get('stopReason')}"}
        else:
            out.status, out.error = "failed", {
                "code": "haskapRuntimeExited",
                "message": "the Antigravity CLI ended before it answered"
                           + (f": {' '.join(self.stderr_tail[-3:])[:300]}"
                              if self.stderr_tail else "")}
        return out

    # Ends the CLI's process at once (a turn it did not let go of).
    def cut_process(self) -> None:
        if self._ident is not None:
            run_control.end_group(self._ident, grace=0, term=False)


# Returns: The kind of failure a turn's result is, for the broker and the connection chain; None
#   for a completed turn.
def failure_of(result: TurnResult) -> classify.Failure | None:
    if result.status == "completed":
        return None
    e = result.error or {}
    code = str(e.get("code") or "")
    msg = str(e.get("message") or "the turn failed")
    if code == "haskapRequestBound":
        return classify.Failure(classify.BOUND, msg, None, code)
    if code in ("haskap_boundary", "haskapTurnedOff"):
        return classify.Failure(classify.REFUSED, msg, None, code)
    if code in ("haskapTimeout", "haskapCancelled"):
        return classify.Failure(classify.ROLE, msg, None, code)
    if code == "haskapStreamIdle":
        return classify.idle_failure(e)
    if code in ("haskapRuntimeExited", "haskapRuntimeUnavailable", "antigravity_stopped"):
        return classify.Failure(classify.AMBIGUOUS, msg, None, code)
    status = e.get("statusCode") if isinstance(e.get("statusCode"), int) else None
    kind = str(e.get("status") or "")
    if status == 401 or kind == "UNAUTHENTICATED":
        return classify.Failure(classify.AUTH, "Google refused the Antigravity sign-in; sign in "
                                "again in Settings, Models.", 401, "antigravity_signin_refused")
    if status == 429 or kind == "RESOURCE_EXHAUSTED":
        return classify.Failure(classify.EXHAUSTED, msg, 429, "antigravity_quota")
    if status == 403 or kind == "PERMISSION_DENIED":
        return classify.Failure(classify.UNSUPPORTED, msg, 403, "antigravity_permission")
    if status is not None and status >= 500:
        return classify.Failure(classify.OUTAGE, msg, status, "antigravity_outage")
    return classify.Failure(classify.AMBIGUOUS, msg, status, code or "antigravity_error")
