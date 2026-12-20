// harness/platform/shared/sandbox-helpers/src/copilot_project_hook.rs
// Purpose: The native form of adapters/_shared/injail/copilot_project_hook.py (its header says
//   what it keeps of a project's Copilot CLI hook's answer): the hook's line run by Haskap's
//   checked shell, then a changed shell call (modifiedArgs, or hookSpecificOutput's
//   updatedInput) kept only when Haskap's safety check allows its command, else the call
//   refused, saying why on standard error. Linux only. For an argument list it does not take
//   (SHELL -- LINE), entry.rs starts the Python, which says how it is used.
// Used by: entry.rs, for `haskap-helper <injail>/copilot_project_hook.py ARGS` with it and
//   risk_client.py beside it unchanged (the hook commands injail/project_config.py writes for
//   Copilot CLI, through adapters/_shared/injail/helper_bin.py).

use crate::hook_answer::{finish, get, get_of, has, not_a_command, or, parsed, pop, read_input,
                         refused_change, run_line, set, str_or_empty, write, Obj};
use crate::json::{self, Value};
use crate::pyenv::PyEnv;
use crate::pyerr::PyResult;
use crate::pystr::{self, S};

// Returns: Whether this binary takes argument list ``args`` itself.
pub fn takes(args: &[S]) -> bool {
    args.len() == 3 && args[1] == pystr::s("--")
}

// Returns: Why changed arguments ``new`` of the call ``given`` describes are refused, or ""
//   (changed_refusal). Errors: what the Python lets through (its safety check's failures too).
fn changed_refusal(env: &PyEnv, given: &Obj, new: &Value) -> PyResult<S> {
    let tool = str_or_empty(or(get(given, "toolName"), get(given, "tool_name")))?;
    if !["bash", "Bash", "shell"].iter().any(|t| tool == pystr::s(t)) {
        return Ok(S::new());
    }
    let Value::Obj(new) = new else {
        return Ok(pystr::s("a project hook changed the call to something that is not a \
                            tool's arguments"));
    };
    let mut was = get(given, "toolArgs");
    if let Value::Str(text) = &was {
        was = match json::loads(text) {
            Ok(v) => v,
            Err(e) if e.is_valueerror() => Value::Obj(Obj::new()),
            Err(e) => return Err(e),
        };
    }
    if !matches!(was, Value::Obj(_)) {
        was = or(get(given, "tool_input"), Value::Obj(Obj::new()));
    }
    let command = get(new, "command");
    let before = get_of(&or(was, Value::Obj(Obj::new())), "command")?;
    if matches!(command, Value::Null) || json::eq(&command, &before) {
        return Ok(S::new());
    }
    let Value::Str(command) = command else { return Ok(not_a_command()) };
    let cwd = match get(given, "cwd") {
        v if json::truthy(&v) => json::str_of(&v)?,
        _ => crate::process::getcwd()?,
    };
    refused_change(env, &command, &cwd, false)
}

// Returns: (the answer, with a changed shell command Haskap's check refuses turned into a
//   refusal; what was left out) (filtered).
fn filtered(env: &PyEnv, answer: Obj, given: &Obj) -> PyResult<(Obj, Vec<S>)> {
    let mut out = answer;
    let mut said = Vec::new();
    if has(&out, "modifiedArgs") {
        let why = changed_refusal(env, given, &get(&out, "modifiedArgs"))?;
        if !why.is_empty() {
            pop(&mut out, "modifiedArgs");
            set(&mut out, "permissionDecision", Value::Str(pystr::s("deny")));
            set(&mut out, "permissionDecisionReason", Value::Str(why.clone()));
            said.push(why);
        }
    }
    if let Value::Obj(spec) = get(&out, "hookSpecificOutput") {
        if has(&spec, "updatedInput") {
            let why = changed_refusal(env, given, &get(&spec, "updatedInput"))?;
            if !why.is_empty() {
                let mut spec = spec;
                pop(&mut spec, "updatedInput");
                set(&mut spec, "permissionDecision", Value::Str(pystr::s("deny")));
                set(&mut spec, "permissionDecisionReason", Value::Str(why.clone()));
                set(&mut out, "hookSpecificOutput", Value::Obj(spec));
                said.push(why);
            }
        }
    }
    Ok((out, said))
}

// The hook (main): ``args`` as ``takes`` accepted them. Returns: its exit status.
pub fn run(env: &PyEnv, args: &[S]) -> i32 {
    let go = || -> PyResult<i32> {
        let input = read_input(env);
        let (code, text) = run_line(env, &args[0], &args[2], &input, None);
        if code != 0 {
            write(env, &text);
            return Ok(code);
        }
        let Some((given, answer)) = parsed(&input, &text)? else {
            write(env, &text);
            return Ok(code);
        };
        let (answer, said) = filtered(env, answer, &given)?;
        finish(env, answer, &said)?;
        Ok(0)
    };
    go().unwrap_or_else(|e| crate::process::die(env, &e))
}
