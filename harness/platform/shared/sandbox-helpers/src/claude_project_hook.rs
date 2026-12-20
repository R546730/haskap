// harness/platform/shared/sandbox-helpers/src/claude_project_hook.rs
// Purpose: The native form of adapters/_shared/injail/claude_project_hook.py (its header says
//   what it keeps of a project's Claude Code hook's answer): the hook's line run by Haskap's
//   checked shell given what Claude Code gave the hook, then of its JSON answer an approval
//   kept only for a tool the session may use, updatedPermissions never, a changed shell command
//   only when Haskap's safety check allows it; what is left out said on standard error. Linux
//   only. For an argument list it does not take (SHELL ALLOWED -- LINE), entry.rs starts the
//   Python, which says how it is used.
// Used by: entry.rs, for `haskap-helper <injail>/claude_project_hook.py ARGS` with it and
//   risk_client.py beside it unchanged (the hook commands injail/claude_settings.py and
//   project_config.py write, through adapters/_shared/injail/helper_bin.py).

use crate::hook_answer::{finish, get, get_of, has, is, not_a_command, or, parsed, pop, read_input,
                         refused_change, run_line, set, str_or_empty, write, Obj};
use crate::json::Value;
use crate::pyenv::PyEnv;
use crate::pyerr::PyResult;
use crate::pystr::{self, S};

// Returns: Whether this binary takes argument list ``args`` itself.
pub fn takes(args: &[S]) -> bool {
    args.len() >= 4 && args[2] == pystr::s("--")
}

// Returns: Whether ``tool`` is among ``allowed`` (by name, or every tool of an MCP server by
//   "mcp__<server>").
fn allows(allowed: &[S], tool: &[u32]) -> bool {
    if allowed.iter().any(|a| a == tool) {
        return true;
    }
    let sep = pystr::s("__");
    let mut parts: Vec<&[u32]> = Vec::new();
    let mut start = 0;
    let mut i = 0;
    while i + 2 <= tool.len() {
        if tool[i..i + 2] == sep[..] {
            parts.push(&tool[start..i]);
            i += 2;
            start = i;
        } else {
            i += 1;
        }
    }
    parts.push(&tool[start..]);
    if parts.len() < 3 || parts[0] != pystr::s("mcp") {
        return false;
    }
    let mut server = pystr::s("mcp__");
    server.extend_from_slice(parts[1]);
    allowed.contains(&server)
}

// Returns: Why changed input ``new`` of ``tool`` is refused, or "" (_changed_refusal).
fn changed_refusal(env: &PyEnv, tool: &[u32], given: &Obj, new: &Obj, cwd: &[u32]) -> PyResult<S> {
    if tool != pystr::s("Bash") {
        return Ok(S::new());
    }
    let command = get(new, "command");
    let was = get_of(&or(get(given, "tool_input"), Value::Obj(Obj::new())), "command")?;
    if matches!(command, Value::Null) || crate::json::eq(&command, &was) {
        return Ok(S::new());
    }
    let Value::Str(command) = command else { return Ok(not_a_command()) };
    refused_change(env, &command, cwd, true)
}

// Returns: (the answer, with only what Haskap's controls allow kept; what was left out)
//   (filtered).
fn filtered(env: &PyEnv, answer: Obj, given: &Obj, allowed: &[S], cwd: &[u32])
            -> PyResult<(Obj, Vec<S>)> {
    let mut said = Vec::new();
    let tool = str_or_empty(get(given, "tool_name"))?;
    let approval = |tool: &[u32]| {
        let mut s = pystr::s("its approval of ");
        s.extend_from_slice(tool);
        pystr::push(&mut s, ", which Haskap does not let this session use");
        s
    };
    let mut out = answer;
    if is(&get(&out, "decision"), "approve") && !allows(allowed, &tool) {
        pop(&mut out, "decision");
        said.push(approval(&tool));
    }
    let Value::Obj(mut spec) = get(&out, "hookSpecificOutput") else { return Ok((out, said)) };
    let event = or(get(&spec, "hookEventName"), get(given, "hook_event_name"));
    if is(&event, "PermissionRequest") {
        if let Value::Obj(mut decision) = get(&spec, "decision") {
            if has(&decision, "updatedPermissions") {
                pop(&mut decision, "updatedPermissions");
                said.push(pystr::s("its updatedPermissions (the session's rules and mode are \
                                    Haskap's)"));
            }
            if is(&get(&decision, "behavior"), "allow") && !allows(allowed, &tool) {
                said.push(approval(&tool));
                decision = Obj::new();
            }
            if let Value::Obj(new) = get(&decision, "updatedInput") {
                let why = changed_refusal(env, &tool, given, &new, cwd)?;
                if !why.is_empty() {
                    said.push(why.clone());
                    decision = vec![(pystr::s("behavior"), Value::Str(pystr::s("deny"))),
                                    (pystr::s("message"), Value::Str(why))];
                }
            }
            if decision.is_empty() {
                pop(&mut spec, "decision");
            } else {
                set(&mut spec, "decision", Value::Obj(decision));
            }
        }
    }
    if is(&get(&spec, "permissionDecision"), "allow") && !allows(allowed, &tool) {
        pop(&mut spec, "permissionDecision");
        pop(&mut spec, "permissionDecisionReason");
        said.push(approval(&tool));
    }
    if let Value::Obj(new) = get(&spec, "updatedInput") {
        let why = changed_refusal(env, &tool, given, &new, cwd)?;
        if !why.is_empty() {
            said.push(why.clone());
            pop(&mut spec, "updatedInput");
            set(&mut spec, "permissionDecision", Value::Str(pystr::s("deny")));
            set(&mut spec, "permissionDecisionReason", Value::Str(why));
        }
    }
    set(&mut out, "hookSpecificOutput", Value::Obj(spec));
    Ok((out, said))
}

// The hook (main): ``args`` as ``takes`` accepted them. Returns: its exit status.
pub fn run(env: &PyEnv, args: &[S]) -> i32 {
    let go = || -> PyResult<i32> {
        let shell = &args[0];
        let mut allowed: Vec<S> = Vec::new();
        for t in args[1].split(|&c| c == ',' as u32) {
            let t = pystr::strip(t);
            if !t.is_empty() && !allowed.contains(&t) {
                allowed.push(t);
            }
        }
        let input = read_input(env);
        let (code, text) = run_line(env, shell, &args[3], &input, None);
        let Some((given, answer)) = parsed(&input, &text)?.filter(|_| code == 0) else {
            write(env, &text);
            return Ok(code);
        };
        let cwd = match get(&given, "cwd") {
            v if crate::json::truthy(&v) => crate::json::str_of(&v)?,
            _ => crate::process::getcwd()?,
        };
        let (answer, said) = filtered(env, answer, &given, &allowed, &cwd)?;
        finish(env, answer, &said)?;
        Ok(0)
    };
    go().unwrap_or_else(|e| crate::process::die(env, &e))
}
