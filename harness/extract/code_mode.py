# harness/extract/code_mode.py
# Purpose: Code mode for the reference executor (harness.extract.responses_agent): runs a
#   model's `exec` scripts and `wait` calls through the pinned Codex's own code-mode host
#   (codex-code-mode-host, V8), speaking its framed protocol on standard input and output
#   (a 4-byte little-endian length, then JSON: codex-rs/code-mode-protocol/src/host) as
#   Codex's client does: the handshake, one session, session/execute and session/wait, and
#   the host's delegate requests (each nested tool call is run by the executor's own tools,
#   through the same hooks; each notify() becomes one more output of the call). Its answers
#   become the call's output exactly as Codex words them (status, wall time, the script's
#   content, "Script error:"), as the spec's code_mode runtime says.
# Used by: harness.extract.responses_agent (the code_mode_exec and code_mode_wait tools).

from __future__ import annotations

import json
import re
import struct
import subprocess
import time

from harness.extract import images
from harness.extract.responses_agent import (
    ArgsError,
    approx_tokens,
    formatted_truncate,
    parse_args,
    truncate_middle_tokens,
)


class CodeModeError(RuntimeError):
    pass


# The largest frame the host may send. Its answers are a script's output (10k tokens by
# default) and delegate results, which legitimately reach megabytes with an image in
# them; a length past this is a broken or hostile host, refused before it is read.
MAX_FRAME = 64 << 20


class Session:
    """One code-mode host process and session, for one run of the executor."""

    def __init__(self, ex, program: str | None) -> None:
        if not program:
            raise CodeModeError("code mode needs the pinned codex-code-mode-host")
        self.ex = ex
        self.rt = ex.meta["tools_runtime"]["code_mode"]
        # (In the commands' environment: nothing the spec's policy keeps from them, so never
        # the grant token.)
        from harness.extract.executor import confined_child

        self.proc = subprocess.Popen([program, "--listen", "stdio"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=getattr(ex, "command_env", None),
                                     # (In a Landlock domain of its own, as a command.)
                                     preexec_fn=confined_child())  # noqa: PLW1509
        self.next_id = 0
        self.session_id = "hx-session"
        self.notes: list[str] = []
        self._send({"type": "connection/hello", "supportedVersions": [1],
                    "requiredCapabilities": [],
                    "optionalCapabilities": sorted(self.rt["optional_capabilities"])})
        hello = self._read()
        if hello.get("type") != "connection/ready":
            raise CodeModeError(f"the code-mode host refused the handshake: {hello}")
        self._operation({"method": "session/open", "sessionId": self.session_id})

    # --- framing ------------------------------------------------------------------------------

    def _send(self, message: dict) -> None:
        data = json.dumps(message).encode()
        self.proc.stdin.write(struct.pack("<I", len(data)) + data)
        self.proc.stdin.flush()

    # Ends the host at once: it has broken its protocol, so nothing it says after this
    # can be trusted to line up with the frames asked of it.
    def _kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass

    # Returns: exactly ``n`` bytes from the host, however its output is chunked.
    # Errors: CodeModeError when its output ends first.
    def _read_exactly(self, n: int) -> bytes:
        chunks, left = [], n
        while left:
            chunk = self.proc.stdout.read(left)
            if not chunk:
                self._kill()
                raise CodeModeError("the code-mode host closed its output")
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)

    # Returns: the next message from the host: one frame of at most MAX_FRAME bytes,
    # holding a JSON object.
    # Errors: CodeModeError (and the host killed) on a longer frame, a truncated one,
    # or a body that is not a JSON object.
    def _read(self) -> dict:
        (n,) = struct.unpack("<I", self._read_exactly(4))
        if n > MAX_FRAME:
            self._kill()
            raise CodeModeError(
                f"the code-mode host sent a frame of {n} bytes, past the {MAX_FRAME} allowed")
        try:
            message = json.loads(self._read_exactly(n))
        except ValueError as exc:
            self._kill()
            raise CodeModeError(f"the code-mode host sent a frame that is not JSON: {exc}") \
                from exc
        if not isinstance(message, dict):
            self._kill()
            raise CodeModeError(
                f"the code-mode host sent a frame that is not an object: {message!r:.200}")
        return message

    # Sends operation ``request`` and answers the host's delegate requests until the
    # operation's final answer (``final``: the message type that ends it).
    # Returns: The final message's ok value.
    def _operation(self, request: dict, final: str = "operation/response") -> dict:
        self.next_id += 1
        rid = self.next_id
        self._send({"type": "operation/request", "id": rid, "request": request})
        while True:
            msg = self._read()
            kind = msg.get("type")
            if kind == "delegate/request":
                self._delegate(msg)
                continue
            if msg.get("id") != rid or kind not in ("operation/response",
                                                     "execute/initialResponse"):
                continue
            result = msg.get("result") or {}
            if result.get("status") != "ok":
                raise CodeModeError(str(result.get("message") or "code-mode operation failed"))
            value = result.get("value") or {}
            if kind == final:
                return value
            if final == "operation/response":
                return value

    # --- the host's requests -------------------------------------------------------------------

    def _delegate(self, msg: dict) -> None:
        req = msg.get("request") or {}
        if req.get("type") == "notification/send":
            self.notes.append(str(req.get("text") or ""))
            value = {"type": "notification/delivered"}
            self._send({"type": "delegate/response", "id": msg["id"],
                        "result": {"status": "ok", "value": value}})
            return
        inv = req.get("invocation") or {}
        try:
            result = self.ex._nested_call((inv.get("tool_name") or {}).get("name", ""),
                                          inv.get("tool_kind"), inv.get("input"))
            answer = {"status": "ok", "value": {"type": "tool/result", "result": result}}
        except _NestedError as e:
            answer = {"status": "error", "message": str(e)}
        self._send({"type": "delegate/response", "id": msg["id"], "result": answer})

    # --- the tools -----------------------------------------------------------------------------

    def _output(self, response: dict, max_tokens: int | None):
        (variant, body), = response.items()
        items = [{"type": "input_text", "text": c.get("text", "")}
                 if c.get("type") == "input_text" else
                 {"type": "input_image", "image_url": c.get("image_url", "")}
                 for c in body.get("content_items") or []
                 if c.get("type") in ("input_text", "input_image")]
        status = {"Yielded": f"Script running with cell ID {body.get('cell_id')}",
                  "Terminated": "Script terminated"}.get(
            variant, "Script completed" if body.get("error_text") is None else "Script failed")
        self.ex._record([("code_mode.script", {"Yielded": "running",
                                               "Terminated": "terminated"}.get(
            variant, "completed" if body.get("error_text") is None else "failed"))])
        if body.get("error_text") is not None:
            items.append({"type": "input_text", "text": f"Script error:\n{body['error_text']}"})
        limit = int(max_tokens) if max_tokens is not None else self.rt["default_max_output_tokens"]
        items = [i if i["type"] == "input_text" else self._image(i["image_url"])
                 for i in _truncated(items, limit)]
        seconds = round(int(body.get("code_mode_host_duration_ns") or 0) / 1e9, 1)
        header = {"type": "input_text",
                  "text": f"{status}\nWall time {seconds:.1f} seconds\nOutput:\n"}
        out = [header, *items]
        return out[0]["text"] if len(out) == 1 else out

    # Returns: The content item a script's image ``url`` is sent as: a data URL's image within the
    #   model's budget, or the spec's text for one that is not an image.
    def _image(self, url: str) -> dict:
        if not url.lower().startswith("data:"):
            return {"type": "input_image", "image_url": url}
        try:
            return self.ex._image_item(images.from_data_url(url))
        except images.InvalidImage:
            return {"type": "input_text", "text": self.rt["image_omitted"]}

    # Runs the model's `exec` call ``call``.
    # Returns: Its output (a string, or content items).
    def execute(self, call: dict, tool: dict):
        source = call.get("input") or ""
        if not source.strip():
            self.ex._record([("code_mode.script", "source_invalid")])
            return self.rt["empty_source"]
        yield_ms = max_tokens = None
        errors = self.rt["pragma_errors"]
        first, _, rest = source.partition("\n")
        m = re.match(r"\s*// @exec:(.*)$", first)
        if m:
            problem = ""
            if not rest.strip():
                problem = errors["no_source"]
            else:
                try:
                    pragma = json.loads(m.group(1).strip() or "null")
                except ValueError:
                    pragma = None
                if not isinstance(pragma, dict):
                    problem = errors["not_object"]
                else:
                    extra = [k for k in pragma if k not in ("yield_time_ms", "max_output_tokens")]
                    if extra:
                        problem = errors["unknown_key"].replace("{key}", extra[0])
                    yield_ms = pragma.get("yield_time_ms")
                    max_tokens = pragma.get("max_output_tokens")
            if problem:
                self.ex._record([("code_mode.script", "source_invalid")])
                return problem
        self.notes = []
        value = self._operation({"method": "session/execute", "sessionId": self.session_id,
                                 "request": {"tool_call_id": call["call_id"],
                                             "enabled_tools": tool["nested_tools"],
                                             "source": source, "yield_time_ms": yield_ms,
                                             "max_output_tokens": max_tokens}},
                                final="execute/initialResponse")
        return self._output(value, max_tokens)

    # Runs the model's `wait` call ``call``.
    # Returns: Its output.
    def wait(self, call: dict, tool: dict):
        args = parse_args(call.get("arguments") or "", tool["argument_fields"])
        if args.get("terminate"):
            value = self._operation({"method": "session/terminate", "sessionId": self.session_id,
                                     "cellId": args["cell_id"]})
        else:
            value = self._operation({"method": "session/wait", "sessionId": self.session_id,
                                     "request": {"cell_id": args["cell_id"],
                                                 "yield_time_ms": int(args["yield_time_ms"])}})
        outcome = value.get("outcome") or value
        if "MissingCell" in outcome:
            self.ex._record([("code_mode.wait", "missing")])
            response = outcome["MissingCell"]
        elif "LiveCell" in outcome:
            self.ex._record([("code_mode.wait", "live")])
            response = outcome["LiveCell"]
        else:
            response = outcome
        return self._output(response, args.get("max_tokens"))

    # Returns: The texts the last script sent with notify(), once.
    def take_notes(self) -> list[str]:
        notes, self.notes = self.notes, []
        return notes

    # Ends the session and the host.
    def close(self) -> None:
        try:
            self._send({"type": "operation/request", "id": self.next_id + 1, "request": {
                "method": "session/shutdown", "sessionId": self.session_id}})
        except OSError:
            pass
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


# Returns: The content items ``items`` within ``limit`` tokens of text, as Codex cuts them: text
#   alone is joined and cut in its middle under a warning; with an image among it, each text
#   takes from what is left, the first that does not fit is cut, those after it are left out and
#   counted, and every image is kept.
def _truncated(items: list[dict], limit: int) -> list[dict]:
    if all(i["type"] == "input_text" for i in items):
        joined = "\n".join(i["text"] for i in items)
        if items and len(joined.encode("utf-8")) > limit * 4:
            return [{"type": "input_text", "text": formatted_truncate(joined, limit)}]
        return items
    out, left, omitted = [], limit, 0
    for i in items:
        if i["type"] != "input_text":
            out.append(i)
            continue
        text = i["text"]
        if not text:
            continue
        if left == 0:
            omitted += 1
            continue
        cost = approx_tokens(text)
        if cost <= left:
            out.append(i)
            left -= cost
        else:
            out.append({"type": "input_text", "text": truncate_middle_tokens(text, left)})
            left = 0
    if omitted:
        out.append({"type": "input_text", "text": f"[omitted {omitted} text items ...]"})
    return out


class _NestedError(Exception):
    """A nested tool call failed: the script's promise is rejected with this message."""


# The nested tools of a script, run by the executor ``ex`` as its own tools are.
# Returns: The tool's code-mode result (JSON).
# Errors: _NestedError with the text the model would have been shown.
def nested_call(ex, name: str, kind: str, payload) -> object:
    rt = ex.meta["tools_runtime"]
    if name == "curr_time":
        return {"current_time": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}
    if name == "apply_patch":
        ok, text = ex._apply_patch(str(payload or ""), ex.settings["cwd"])
        if not ok:
            raise _NestedError(rt["apply_patch"]["failed"].replace("{error}", text))
        return {}
    fields = ex.meta["code_mode_nested_fields"].get(name)
    if fields is None:
        raise _NestedError(ex.meta["dispatch"]["unsupported"].replace("{name}", name))
    text = json.dumps(payload if payload is not None else {}, separators=(",", ":"))
    try:
        args = parse_args(text, fields)
    except ArgsError as e:
        raise _NestedError(ex.meta["dispatch"]["bad_arguments"].replace("{error}", str(e))) \
            from e
    if name == "exec_command":
        blocked = ex._hook({"call_id": "exec-nested"}, "Bash", [], {"command": args["cmd"]})
        if blocked is not None:
            raise _NestedError(blocked)
        return ex._exec_json(args)
    if name == "write_stdin":
        return ex._write_stdin_json(args)
    if name == "view_image":
        return ex._view_image_json(args)
    raise _NestedError(ex.meta["dispatch"]["unsupported"].replace("{name}", name))
