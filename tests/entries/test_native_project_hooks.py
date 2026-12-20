# tests/entries/test_native_project_hooks.py
# Purpose: haskap-helper's native project hooks (harness/platform/shared/sandbox-helpers/src/project_hook.rs,
#   claude_project_hook.rs, copilot_project_hook.rs) against the Python scripts they stand in
#   for (adapters/_shared/injail/: the reference), byte for byte: each run both ways on the same
#   generated inputs (what the agent gives the hook, the hook's own answer and exit status, the
#   tools the session may use, the risk service's answers; for Gemini CLI's, its SPEC in every
#   shape, broken ones included, and the variable references in a hook's own variables), and
#   its exit status, standard output, standard error (a traceback's last line) and every
#   request it sent the risk service must be the same. Also: each acts only for an unchanged
#   script, and the lookup chooses it on Linux alone.
# Used by: pytest (needs a built haskap-helper: cargo build --release in harness/platform/shared/sandbox-helpers;
#   skipped without one).

from __future__ import annotations

import base64
import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from adapters._shared.injail import helper_bin
from tests.entries.test_native_helpers import (
    ANSWERS,
    Fake,
    all_same,
    broken,
    comparable,
    dumped,
    run,
    value,
)

PYTHON = "/usr/bin/python3"
SHARED = Path(helper_bin.HERE)
BINARY = helper_bin.built() if sys.platform == "linux" else None
SEED = 20261221

pytestmark = pytest.mark.skipif(BINARY is None, reason="no current haskap-helper is built "
                                                       "(cargo build --release in harness/platform/shared/sandbox-helpers)")

BASE_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/home/someone", "X": "x1",
            "\u00e9": "accent", "EMPTY": ""}
COMMANDS = ["ls", "rm -rf /", "echo changed", "\u00e9 \ud800", "", "ls -la", 5, None, ["ls"]]


# Returns: A line for ``sh -c`` that gives the answer in ``path`` (and what else the case asks:
#   reading its input or not, a word on stderr, an exit status, a signal).
def line_for(r: random.Random, path: str) -> str:
    head = r.choice(["", "cat > /dev/null; ", "head -c 10 > /dev/null; ", "echo hook-said >&2; "])
    tail = r.choice(["", "", "", "; exit 0", "; exit 2", "; exit 126", "; kill -9 $$"])
    return f"{head}cat {path}{tail}"


# Returns: Each form's outcome of hook ``name`` run with ``args(folder, answer_path)`` on
#   ``stdin``, the hook's line giving ``answer``, the risk service answering ``risk``.
def both_hooks(name, args, stdin, answer, risk, env=None):
    out = []
    for start in ([PYTHON, "-I"], [BINARY]):
        folder = tempfile.mkdtemp(prefix="nph")
        try:
            path = os.path.join(folder, "answer")
            Path(path).write_bytes(answer)
            fake = Fake(os.path.join(folder, "r.sock"), risk)
            got = run([*start, str(SHARED / name), *args(folder, path)],
                      {**(env or BASE_ENV), "HASKAP_RISK_SOCKET": fake.path}, stdin)
            fake.close()
            mark = folder.encode()
            out.append((got[0], got[1].replace(mark, b"<F>"),
                        # (Python 3.14's RecursionError names the stack it used: by name.)
                        [b"RecursionError" if ln.startswith(b"RecursionError") else
                         ln.replace(mark, b"<F>") for ln in comparable(got[2]).splitlines()],
                        list(fake.got)))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    return out


# ------------------------------------------------------------------------- Claude Code's

def claude_given(r: random.Random) -> bytes:
    g = {}
    for key, pool in (("tool_name", ["Bash", "Edit", "mcp__srv__tool", "mcp__other__t", "mcp__srv",
                                     "mcp____x", "", None, 5, "B\u00e4sh", "Read"]),
                      ("tool_input", [{"command": "ls"}, {"command": 5}, {}, "str", [1], None, 7,
                                      {"command": "ls -la"}]),
                      ("cwd", ["/tmp", "", None, 5, "rel/dir", "/\u00e9"]),
                      ("hook_event_name", ["PreToolUse", "PermissionRequest", None])):
        if r.random() < 0.85:
            g[key] = r.choice(pool)
    if r.random() < 0.1:
        g[r.choice(["x", "\ud800"])] = value(r, 1)
    return broken(r, dumped(r, g)) if r.random() < 0.9 else dumped(r, r.choice([[1], "s", 5]))


def claude_answer(r: random.Random) -> bytes:
    if r.random() < 0.1:
        return r.choice([b"", b"  ", b"not json", b"[1]", b"\xff\xfe", b'{"a":', b"null",
                         b"[" * 70000, b"{}"])
    out = {}
    if r.random() < 0.4:
        out["decision"] = r.choice(["approve", "block", "allow", 5, None])
    if r.random() < 0.2:
        out[r.choice(["reason", "continue", "\u00e9"])] = value(r, 1)
    if r.random() < 0.85:
        spec = {}
        if r.random() < 0.6:
            spec["hookEventName"] = r.choice(["PreToolUse", "PermissionRequest", "", None, 5])
        if r.random() < 0.5:
            spec["permissionDecision"] = r.choice(["allow", "deny", "ask", None])
        if r.random() < 0.3:
            spec["permissionDecisionReason"] = value(r, 0)
        if r.random() < 0.4:
            spec["updatedInput"] = r.choice([{"command": r.choice(COMMANDS)}, {}, "x", [1]])
        if r.random() < 0.4:
            spec["decision"] = r.choice([
                {"behavior": "allow"}, {"behavior": "deny", "message": "m"}, {}, "x",
                {"behavior": "allow", "updatedPermissions": [1],
                 "updatedInput": {"command": r.choice(COMMANDS)}},
                {"updatedPermissions": {}, "behavior": "ask"},
                {"behavior": "deny", "updatedInput": {"command": r.choice(COMMANDS)}}])
        keys = list(spec)
        r.shuffle(keys)
        out["hookSpecificOutput"] = ({k: spec[k] for k in keys} if r.random() < 0.92
                                     else r.choice(["x", [], 5]))
    return dumped(r, out)


def test_claudes_project_hook_is_the_same_on_generated_answers():
    r = random.Random(SEED)
    cases = []
    for _ in range(500):
        given, answer = claude_given(r), claude_answer(r)
        allowed = r.choice(["Bash,Edit", " mcp__srv , x", "", "Bash", "Read,,Edit ,",
                            "mcp__other,\u00e9"])
        risk = r.choice(ANSWERS)
        seed = r.random()

        def case(given=given, answer=answer, allowed=allowed, risk=risk, seed=seed):
            line = line_for(random.Random(seed), "{answer}")
            return both_hooks("claude_project_hook.py",
                              lambda f, p: ["/bin/sh", allowed, "--", line.format(answer=p)],
                              given, answer, risk)
        cases.append(case)
    all_same(cases, "claude_project_hook")


def test_claudes_project_hook_starts_the_same_with_odd_arguments():
    cases = []
    for args in (["/bin/sh"], ["/bin/sh", "Bash", "x", "true"], ["/nonexistent/sh", "", "--", "true"],
                 ["sh", "", "--", "cat {p}"], ["/bin/sh", "", "--", "cat {p}", "extra"]):
        def case(args=args):
            return both_hooks("claude_project_hook.py",
                              lambda f, p: [a.format(p=p) for a in args],
                              b'{"tool_name": "Bash"}', b'{"decision": "approve"}',
                              b'{"allowed": true}\n')
        cases.append(case)
    all_same(cases, "claude_project_hook arguments")


# ------------------------------------------------------------------------- Copilot CLI's

def copilot_given(r: random.Random) -> bytes:
    g = {}
    for key, pool in (("toolName", ["bash", "Bash", "shell", "edit", "", None, 5]),
                      ("tool_name", ["bash", "Bash", "view", None]),
                      ("toolArgs", ['{"command": "ls"}', "not json", '["x"]', {"command": "ls"},
                                    [1], 5, "", '{"command": ' + "[" * 70000 + "}"]),
                      ("tool_input", [{"command": "ls"}, "str", [1], None, {}]),
                      ("cwd", ["/tmp", "", None, 5, "/\u00e9"])):
        if r.random() < 0.7:
            g[key] = r.choice(pool)
    return broken(r, dumped(r, g)) if r.random() < 0.9 else dumped(r, r.choice([[1], "s"]))


def copilot_answer(r: random.Random) -> bytes:
    if r.random() < 0.1:
        return r.choice([b"", b"  ", b"not json", b"[1]", b"\xff", b"null", b"{}"])
    out = {}
    if r.random() < 0.5:
        out["modifiedArgs"] = r.choice([{"command": r.choice(COMMANDS)}, {}, "x", [1], None])
    if r.random() < 0.3:
        out["permissionDecision"] = r.choice(["allow", "deny"])
    if r.random() < 0.5:
        spec = {"hookEventName": "PreToolUse"} if r.random() < 0.5 else {}
        if r.random() < 0.7:
            spec["updatedInput"] = r.choice([{"command": r.choice(COMMANDS)}, "x", None, {}])
        if r.random() < 0.3:
            spec["permissionDecision"] = "allow"
        out["hookSpecificOutput"] = spec if r.random() < 0.9 else "x"
    return dumped(r, out)


def test_copilots_project_hook_is_the_same_on_generated_answers():
    r = random.Random(SEED + 1)
    cases = []
    for _ in range(400):
        given, answer, risk, seed = copilot_given(r), copilot_answer(r), r.choice(ANSWERS), r.random()

        def case(given=given, answer=answer, risk=risk, seed=seed):
            line = line_for(random.Random(seed), "{answer}")
            return both_hooks("copilot_project_hook.py",
                              lambda f, p: ["/bin/sh", "--", line.format(answer=p)],
                              given, answer, risk)
        cases.append(case)
    all_same(cases, "copilot_project_hook")


# ------------------------------------------------------------------------- Gemini CLI's

ENV_VALUES = ["plain", "$X", "${X}", "${NOPE:-dflt}", "${X:-dflt}", "$NOPE", "${:-x}",
              "${A:B:-c}", "$\u00e9!", "${\u00e9}", "a$", "${unclosed", "$$X", "${X}${HOME}/y",
              "${NOPE:-a:-b}", "${}", "pre${EMPTY:-e}post", 5, 1.5, True, None]


# Returns: A SPEC for hook "h" (as Haskap writes one, or broken one of several ways), and how it
#   is given (a file, or b64:).
def gemini_spec(r: random.Random, line: str):
    hook = {"line": line, "event": r.choice(["BeforeTool", "AfterTool", "BeforeTool", 5])}
    if r.random() < 0.6:
        hook["env"] = {r.choice(["V", "X", "HOME", "\u00e9", "W"]): r.choice(ENV_VALUES)
                       for _ in range(r.randint(0, 4))}
    spec = {"shell": "/bin/sh", "hooks": {"h": hook},
            "deciding": ["BeforeTool"], "shell_tools": ["run_shell_command"]}
    odd = r.random()
    if odd < 0.04:
        spec["shell_tools"] = r.choice(["run_shell_command", 5, [["x"]], {"run_shell_command": 1},
                                        [], None, ["run_shell_command", 7]])
    elif odd < 0.08:
        spec["deciding"] = r.choice(["BeforeTool", 5, {"BeforeTool": 1}, None, []])
    elif odd < 0.11:
        hook["env"] = r.choice([["V"], "x", 5, {"A=B": "x"}, {"V": [1]}, {"V": "a\u0000b"}, {}])
    elif odd < 0.13:
        hook["line"] = r.choice([5, None, ["x"]])
    elif odd < 0.15:
        spec = r.choice([[spec], {"hooks": {}}, {"hooks": {"h": "x"}}, {"shell": "/bin/sh"},
                         {"shell": 5, "hooks": {"h": hook}}])
    return spec


HOWS = ["b64"] * 8 + ["file"] * 8 + ["b64-unpadded", "b64-standard", "b64-junk", "b64-not-json",
                                      "b64-non-ascii", "file-bom", "file-broken", "file-not-utf8",
                                      "file-crlf"]


# Returns: The SPEC argument giving ``text`` (a SPEC's JSON) as ``how`` says (b64:, or a file
#   in ``folder``; well formed, or broken one of several ways).
def spec_arg(how: str, text: bytes, folder: str) -> str:
    good = base64.urlsafe_b64encode(text).decode()
    if how.startswith("b64"):
        return "b64:" + {"b64": good, "b64-unpadded": good.rstrip("="),
                         "b64-standard": base64.b64encode(text).decode(), "b64-junk": "!!!!",
                         "b64-not-json": base64.urlsafe_b64encode(b"\xff").decode(),
                         "b64-non-ascii": "\u00e9"}[how]
    data = {"file": text, "file-bom": b"\xef\xbb\xbf" + text, "file-broken": text[:-1],
            "file-not-utf8": text + b"\xff", "file-crlf": text + b"\r\n"}[how]
    Path(folder, "spec.json").write_bytes(data)
    return os.path.join(folder, "spec.json")


def gemini_answer(r: random.Random) -> bytes:
    if r.random() < 0.1:
        return r.choice([b"", b"  ", b"not json", b"[1]", b"\xff", b"{}"])
    out = {"decision": "allow"} if r.random() < 0.3 else {}
    if r.random() < 0.8:
        ti = {"command": r.choice(COMMANDS)}
        for k in ("dir_path", "directory"):
            if r.random() < 0.3:
                ti[k] = r.choice(["/abs", "rel", "", None, 5])
        out["hookSpecificOutput"] = ({"tool_input": ti} if r.random() < 0.85
                                     else r.choice([{"tool_input": "x"}, "x", {}]))
    return dumped(r, out)


def gemini_given(r: random.Random) -> bytes:
    g = {"tool_name": r.choice(["run_shell_command", "read_file", None, 5, "r"]),
         "tool_input": r.choice([{"command": "ls"}, {}, "str", None]),
         "cwd": r.choice(["/tmp", "", None, "rel", 5])}
    return broken(r, dumped(r, {k: v for k, v in g.items() if r.random() < 0.85}))


def test_geminis_project_hook_is_the_same_on_generated_specs_and_answers():
    r = random.Random(SEED + 2)
    cases = []
    for _ in range(400):
        line = "env" if r.random() < 0.2 else line_for(r, "{answer}")
        spec, how = gemini_spec(r, line), r.choice(HOWS)
        given, answer, risk = gemini_given(r), gemini_answer(r), r.choice(ANSWERS)

        def case(spec=spec, how=how, given=given, answer=answer, risk=risk):
            def args(f, p):
                text = json.dumps(spec, separators=(",", ":")).replace("{answer}", p).encode()
                return [spec_arg(how, text, f), "h"]
            return both_hooks("project_hook.py", args, given, answer, risk)
        cases.append(case)
    all_same(cases, "project_hook")


# ------------------------------------------------------------------------- choosing the binary

def test_the_lookup_chooses_the_binary_for_these_hooks_on_linux_alone(tmp_path, monkeypatch):
    monkeypatch.delenv(helper_bin.ENV, raising=False)
    for name in ("project_hook.py", "claude_project_hook.py", "copilot_project_hook.py"):
        assert helper_bin.argv(SHARED / name, "x")[:2] == [BINARY, str(SHARED / name)]
    from adapters._shared.injail import claude_settings, project_config

    assert project_config.hook_command({"hooks": {}}, "h").startswith(BINARY + " ")
    assert claude_settings.HOOK_FILTER == str(SHARED / "claude_project_hook.py")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert helper_bin.binary(SHARED / "project_hook.py") is None


def test_an_edited_hook_or_module_it_imports_is_run_by_python(tmp_path):
    # (risk_client.py, and unix_client.py, which risk_client imports from beside itself.)
    for name in ("claude_project_hook.py", "copilot_project_hook.py"):
        for edited in ("risk_client.py", "unix_client.py"):
            folder = tmp_path / name / edited
            folder.mkdir(parents=True)
            for f in (name, "risk_client.py", "unix_client.py"):
                shutil.copy(SHARED / f, folder / f)
            with open(folder / edited, "a") as f:
                f.write("\nimport sys; sys.stderr.write('edited module\\n')\n")
            args = (["/bin/sh", "", "--", "echo {}"] if name.startswith("claude")
                    else ["/bin/sh", "--", "echo {}"])
            got = run([BINARY, str(folder / name), *args], BASE_ENV, b"{}")
            assert b"edited module" in got[2], (name, edited, got)
