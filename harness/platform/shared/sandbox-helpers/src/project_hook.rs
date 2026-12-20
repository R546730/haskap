// harness/platform/shared/sandbox-helpers/src/project_hook.rs
// Purpose: The native form of adapters/_shared/injail/project_hook.py (its header says what it
//   keeps of a working copy's Gemini CLI hook's answer): the hook named by its id in SPEC (a
//   file, or b64:<its JSON>) run by Haskap's checked shell with the hook's own variables (each
//   reference to the environment in them filled in as Gemini CLI fills them), then of a
//   deciding hook's answer a changed shell command kept only when Haskap's safety check allows
//   it, else the call refused, saying why on standard error. Linux only. It acts only for a
//   SPEC shaped as Haskap writes it (injail/project_config.py: the shell and the hook's line as
//   strings, its variables an object of plain values, the deciding events and shell tools
//   lists); for any other, and any it cannot read, it becomes the Python before reading
//   anything, so a broken SPEC is said in the Python's own words.
// Used by: entry.rs, for `haskap-helper <injail>/project_hook.py SPEC ID` with it and
//   risk_client.py beside it unchanged (project_config.hook_command, through
//   adapters/_shared/injail/helper_bin.py).

use crate::hook_answer::{finish, get, get_of, not_a_command, or, parsed, read_input,
                         refused_change, run_line, set, str_or_empty, write, Obj};
use crate::json::{self, Value};
use crate::pyenv::PyEnv;
use crate::pyerr::PyResult;
use crate::pystr::{self, S};

// What the hook's SPEC gives this run of it.
struct Spec {
    shell: S,
    line: S,
    // The hook's own variables (name, value), its values as str() gives them.
    env: Vec<(S, S)>,
    event: Value,
    deciding: Vec<Value>,
    shell_tools: Vec<S>,
}

// Returns: Whether this binary may take argument list ``args`` (it reads SPEC in ``run``).
pub fn takes(args: &[Vec<u8>]) -> bool {
    args.len() == 2
}

// Returns: ``text`` (URL-safe base64, padded, nothing else in it) decoded, else None.
fn urlsafe_b64(text: &[u8]) -> Option<Vec<u8>> {
    if text.len() % 4 != 0 {
        return None;
    }
    let pad = text.iter().rev().take_while(|&&c| c == b'=').count();
    if pad > 2 {
        return None;
    }
    let mut bits: u32 = 0;
    let mut n = 0;
    let mut out = Vec::new();
    for &c in &text[..text.len() - pad] {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'-' => 62,
            b'_' => 63,
            _ => return None,
        };
        bits = (bits << 6) | v as u32;
        n += 6;
        if n >= 8 {
            n -= 8;
            out.push((bits >> n) as u8);
            bits &= (1 << n) - 1;
        }
    }
    // (A lone sixth character, as in "A===", is not base64 at all.)
    if (text.len() - pad) % 4 == 1 {
        return None;
    }
    Some(out)
}

// Returns: Whether ``text`` reaches a program's arguments and environment as it is (no NUL, no
//   surrogate it cannot encode).
fn passable(text: &[u32]) -> bool {
    !text.contains(&0) && pystr::encode_surrogateescape(text).is_ok()
}

// Returns: The SPEC ``arg`` names, and the hook ``id`` in it, when shaped as this binary takes
//   them (see the header); None for the Python to read.
fn load(arg: &[u8], id: &[u8]) -> Option<Spec> {
    let value = if let Some(b64) = arg.strip_prefix(b"b64:") {
        json::loads_bytes(&urlsafe_b64(b64)?).ok()?
    } else {
        let bytes = std::fs::read(std::ffi::OsStr::new(
            &<std::ffi::OsString as std::os::unix::ffi::OsStringExt>::from_vec(arg.to_vec()))).ok()?;
        json::loads(&pystr::decode_strict(&bytes)?).ok()?
    };
    let Value::Obj(spec) = value else { return None };
    let Value::Obj(hooks) = spec.iter().find(|(k, _)| *k == pystr::s("hooks"))?.1.clone() else {
        return None;
    };
    let id = pystr::decode_surrogateescape(id);
    let Value::Obj(hook) = hooks.iter().find(|(k, _)| *k == id)?.1.clone() else { return None };
    let Value::Str(line) = hook.iter().find(|(k, _)| *k == pystr::s("line"))?.1.clone() else {
        return None;
    };
    let Value::Str(shell) = spec.iter().find(|(k, _)| *k == pystr::s("shell"))?.1.clone() else {
        return None;
    };
    if !passable(&line) || !passable(&shell) {
        return None;
    }
    let mut env = Vec::new();
    match get(&hook, "env") {
        Value::Obj(pairs) => {
            for (k, v) in pairs {
                if k.contains(&('=' as u32)) || !passable(&k) {
                    return None;
                }
                let v = match v {
                    Value::Str(s) if passable(&s) => s,
                    Value::Str(_) | Value::Arr(_) | Value::Obj(_) => return None,
                    scalar => json::str_of(&scalar).ok()?,
                };
                env.push((k, v));
            }
        }
        v if json::truthy(&v) => return None,
        _ => {}
    }
    let deciding = match get(&spec, "deciding") {
        Value::Arr(items) => items,
        v if json::truthy(&v) => return None,
        _ => Vec::new(),
    };
    let shell_tools = match get(&spec, "shell_tools") {
        Value::Arr(items) => {
            let mut out = Vec::new();
            for item in items {
                match item {
                    Value::Str(s) => out.push(s),
                    Value::Arr(_) | Value::Obj(_) => return None,
                    _ => {}
                }
            }
            out
        }
        Value::Str(s) => s.iter().map(|&c| vec![c]).collect(),
        v if json::truthy(&v) => return None,
        _ => Vec::new(),
    };
    Some(Spec { shell, line, env, event: get(&hook, "event"), deciding, shell_tools })
}

// Returns: Whether ``c`` is a word character of Python's re (str.isalnum(), or "_").
fn word(c: u32) -> bool {
    c == '_' as u32 || pystr::isalnum(c)
}

// Returns: ``value`` with each variable reference ($NAME, ${NAME}, ${NAME:-default}) filled in
//   from ``env``, else its default, else left as it is (expand: the Python's regular
//   expression, matched by hand).
fn expand(value: &[u32], env: &[(S, S)]) -> S {
    let look = |name: &[u32]| env.iter().find(|(k, _)| k == name).map(|(_, v)| v.clone());
    let (dollar, open, close, colon, dash) =
        ('$' as u32, '{' as u32, '}' as u32, ':' as u32, '-' as u32);
    let mut out = S::new();
    let mut i = 0;
    while i < value.len() {
        if value[i] != dollar {
            out.push(value[i]);
            i += 1;
            continue;
        }
        // $NAME: the longest run of word characters.
        let run = value[i + 1..].iter().take_while(|&&c| word(c)).count();
        if run > 0 {
            let name = &value[i + 1..i + 1 + run];
            match look(name) {
                Some(v) => out.extend_from_slice(&v),
                None => out.extend_from_slice(&value[i..i + 1 + run]),
            }
            i += 1 + run;
            continue;
        }
        // ${NAME} or ${NAME:-default}: the shortest name (one character at least, no "}")
        // followed by ":-default}" or by "}".
        if value.get(i + 1) == Some(&open) {
            let body = i + 2;
            let mut found = None;
            let mut end = body + 1;
            while end <= value.len() && !value[body..end].contains(&close) {
                if value.get(end) == Some(&colon) && value.get(end + 1) == Some(&dash) {
                    if let Some(k) = value[end + 2..].iter().position(|&c| c == close) {
                        found = Some((end, Some((end + 2, end + 2 + k)), end + 2 + k + 1));
                        break;
                    }
                }
                if value.get(end) == Some(&close) {
                    found = Some((end, None, end + 1));
                    break;
                }
                end += 1;
            }
            if let Some((name_end, default, after)) = found {
                let name = &value[body..name_end];
                match (look(name), default) {
                    (Some(v), _) => out.extend_from_slice(&v),
                    (None, Some((a, b))) => out.extend_from_slice(&value[a..b]),
                    (None, None) => out.extend_from_slice(&value[i..after]),
                }
                i = after;
                continue;
            }
        }
        out.push(dollar);
        i += 1;
    }
    out
}

// Returns: Why changed input ``new`` of ``tool`` is refused, or "" (changed_refusal).
fn changed_refusal(env: &PyEnv, tool: &[u32], given: &Obj, new: &Obj, shell_tools: &[S])
                   -> PyResult<S> {
    if !shell_tools.iter().any(|t| t == tool) {
        return Ok(S::new());
    }
    let command = get(new, "command");
    let was = get_of(&or(get(given, "tool_input"), Value::Obj(Obj::new())), "command")?;
    if matches!(command, Value::Null) || json::eq(&command, &was) {
        return Ok(S::new());
    }
    let Value::Str(command) = command else { return Ok(not_a_command()) };
    let here = |v: Value| -> PyResult<S> {
        if json::truthy(&v) { json::str_of(&v) } else { crate::process::getcwd() }
    };
    let mut cwd = here(or(or(get(new, "dir_path"), get(new, "directory")), get(given, "cwd")))?;
    if cwd.first() != Some(&('/' as u32)) {
        let mut base = here(get(given, "cwd"))?;
        if !base.is_empty() && base.last() != Some(&('/' as u32)) {
            base.push('/' as u32);
        }
        base.extend_from_slice(&cwd);
        cwd = base;
    }
    refused_change(env, &command, &cwd, true)
}

// Returns: (the answer, with a changed shell command Haskap's check refuses turned into a
//   refusal; what was left out) (filtered).
fn filtered(env: &PyEnv, answer: Obj, given: &Obj, shell_tools: &[S]) -> PyResult<(Obj, Vec<S>)> {
    let mut out = answer;
    let Value::Obj(mut spec) = get(&out, "hookSpecificOutput") else { return Ok((out, vec![])) };
    let Value::Obj(new) = get(&spec, "tool_input") else { return Ok((out, vec![])) };
    let tool = str_or_empty(get(given, "tool_name"))?;
    let why = changed_refusal(env, &tool, given, &new, shell_tools)?;
    if why.is_empty() {
        return Ok((out, vec![]));
    }
    crate::hook_answer::pop(&mut spec, "tool_input");
    set(&mut out, "hookSpecificOutput", Value::Obj(spec));
    set(&mut out, "decision", Value::Str(pystr::s("deny")));
    set(&mut out, "reason", Value::Str(why.clone()));
    Ok((out, vec![why]))
}

// The hook (main): ``args`` as ``takes`` accepted them; becomes the Python (``script``) for a
//   SPEC it does not take. Returns: its exit status.
pub fn run(env: &PyEnv, script: &[u8], args: &[Vec<u8>]) -> i32 {
    let Some(spec) = load(&args[0], &args[1]) else { crate::entry::become_python(script, args) };
    let go = || -> PyResult<i32> {
        let input = read_input(env);
        // (This process's environment, then the hook's own variables, each filled in from it.)
        let mut with: Vec<(S, S)> = env.environ.iter()
            .map(|(k, v)| (pystr::decode_surrogateescape(k), pystr::decode_surrogateescape(v)))
            .collect();
        let base = with.clone();
        for (k, v) in &spec.env {
            let v = expand(v, &base);
            match with.iter_mut().find(|(n, _)| n == k) {
                Some(slot) => slot.1 = v,
                None => with.push((k.clone(), v)),
            }
        }
        let (code, text) = run_line(env, &spec.shell, &spec.line, &input, Some(&with));
        if !spec.deciding.iter().any(|d| json::eq(d, &spec.event)) || code != 0 {
            write(env, &text);
            return Ok(code);
        }
        let Some((given, answer)) = parsed(&input, &text)? else {
            write(env, &text);
            return Ok(code);
        };
        let (answer, said) = filtered(env, answer, &given, &spec.shell_tools)?;
        finish(env, answer, &said)?;
        Ok(0)
    };
    go().unwrap_or_else(|e| crate::process::die(env, &e))
}
