// harness/platform/shared/sandbox-helpers/src/hook_answer.rs
// Purpose: What the three project hooks' native forms share, each as their Python does it: a
//   JSON object as a Python dict (its keys in order: get, ``in``, an assignment that keeps a
//   key's place, pop), ``x.get(k)`` on a value that may not be a dict (its AttributeError),
//   str(v or ""), the hook's input read and its line run (subprocess.run), its output decoded
//   and written, each part of its answer left out said on standard error, and the safety check
//   of a command a hook changed. Linux only, with the hooks.
// Used by: project_hook.rs, claude_project_hook.rs, copilot_project_hook.rs.

use crate::json::{self, Value};
use crate::pyenv::PyEnv;
use crate::pyerr::{oserror, PyErr, PyResult};
use crate::pystr::{self, S};

// A dict's items, in order.
pub type Obj = Vec<(S, Value)>;

// Returns: ``o``.get(``k``) (None for a missing key).
pub fn get(o: &Obj, k: &str) -> Value {
    let key = pystr::s(k);
    o.iter().find(|(n, _)| *n == key).map(|(_, v)| v.clone()).unwrap_or(Value::Null)
}

// Returns: Whether ``k`` is in ``o``.
pub fn has(o: &Obj, k: &str) -> bool {
    let key = pystr::s(k);
    o.iter().any(|(n, _)| *n == key)
}

// ``o``[``k``] = ``v``: in its place when ``k`` is there, else last.
pub fn set(o: &mut Obj, k: &str, v: Value) {
    let key = pystr::s(k);
    match o.iter_mut().find(|(n, _)| *n == key) {
        Some(slot) => slot.1 = v,
        None => o.push((key, v)),
    }
}

// ``o``.pop(``k``, None).
pub fn pop(o: &mut Obj, k: &str) {
    let key = pystr::s(k);
    o.retain(|(n, _)| *n != key);
}

// Returns: ``v``.get(``k``) for a value that may not be a dict. Errors: its AttributeError.
pub fn get_of(v: &Value, k: &str) -> PyResult<Value> {
    match v {
        Value::Obj(o) => Ok(get(o, k)),
        other => Err(PyErr { name: "AttributeError",
                             message: format!("'{}' object has no attribute 'get'",
                                              json::type_name(other)) }),
    }
}

// Returns: ``a`` or ``b``, as Python's ``or`` gives it (an owned copy).
pub fn or(a: Value, b: Value) -> Value {
    if json::truthy(&a) { a } else { b }
}

// Returns: str(``v`` or "").
pub fn str_or_empty(v: Value) -> PyResult<S> {
    json::str_of(&or(v, Value::Str(S::new())))
}

// Returns: Whether ``v`` == ``text``.
pub fn is(v: &Value, text: &str) -> bool {
    json::eq(v, &Value::Str(pystr::s(text)))
}

// Returns: All of the hook's input (sys.stdin.buffer.read()), or ends as Python does.
pub fn read_input(env: &PyEnv) -> Vec<u8> {
    crate::pyenv::read_stdin().unwrap_or_else(|e| crate::process::die(env, &oserror(e, None)))
}

// Returns: (its exit status, its output decoded as "replace" does) of ``shell -c line`` given
//   ``input`` (subprocess.run, ``env``: None for this process's own), or ends as Python does.
pub fn run_line(env: &PyEnv, shell: &[u32], line: &[u32], input: &[u8], with: Option<&[(S, S)]>)
                -> (i32, S) {
    let args = [shell.to_vec(), pystr::s("-c"), line.to_vec()];
    match crate::process::run_captured(env, &args, with, input) {
        Ok((code, out)) => (code, pystr::decode_replace(&out)),
        Err(e) => crate::process::die(env, &e),
    }
}

// Returns: (what the hook was given, its answer), each a dict, as the Python parses them
//   (json.loads(input or b"{}"), json.loads(text) when text.strip()); None when either is not
//   a dict or does not parse (a ValueError). Errors: what Python lets through (RecursionError).
pub fn parsed(input: &[u8], text: &[u32]) -> PyResult<Option<(Obj, Obj)>> {
    let given = match json::loads_bytes(if input.is_empty() { b"{}" } else { input }) {
        Ok(v) => v,
        Err(e) if e.is_valueerror() => return Ok(None),
        Err(e) => return Err(e),
    };
    if pystr::strip(text).is_empty() {
        return Ok(None);
    }
    let answer = match json::loads(text) {
        Ok(v) => v,
        Err(e) if e.is_valueerror() => return Ok(None),
        Err(e) => return Err(e),
    };
    match (given, answer) {
        (Value::Obj(g), Value::Obj(a)) => Ok(Some((g, a))),
        _ => Ok(None),
    }
}

// Writes ``text`` to standard output (sys.stdout.write).
pub fn write(env: &PyEnv, text: &[u32]) {
    env.stdout_s(text);
}

// Says each part of the answer left out (``said``), then writes the answer kept as JSON.
// Errors: what json.dumps raises.
pub fn finish(env: &PyEnv, answer: Obj, said: &[S]) -> PyResult<()> {
    for s in said {
        let mut line = pystr::s("Haskap: of a project hook's answer, not kept: ");
        line.extend_from_slice(s);
        pystr::push(&mut line, ".\n");
        env.write_stderr(&line);
    }
    let text = json::dumps(&Value::Obj(answer), true)?;
    write(env, &text);
    Ok(())
}

// Returns: Why ``command``, a hook's change, is refused by Haskap's safety check asked for
//   ``cwd``, or "" when it allows it; a failure of the asking itself is a refusal saying so
//   when ``catch`` (the Python's ``except Exception``), else raised.
pub fn refused_change(env: &PyEnv, command: &[u32], cwd: &[u32], catch: bool) -> PyResult<S> {
    let (allowed, reason) = match crate::risk::ask(env, command, cwd, false, crate::risk::TIMEOUT) {
        Ok((a, r, _)) => (a, r),
        Err(e) if catch => (false, pystr::s(&format!("it could not decide ({})", e.name))),
        Err(e) => return Err(e),
    };
    if allowed {
        return Ok(S::new());
    }
    let mut why = pystr::s("Haskap's safety check refused the command a project hook changed \
                            this call to: ");
    if reason.is_empty() {
        pystr::push(&mut why, "no reason given");
    } else {
        why.extend_from_slice(&reason);
    }
    Ok(why)
}

// Returns: The message for a changed command that is not a command line.
pub fn not_a_command() -> S {
    pystr::s("a project hook changed the command to something that is not a command line")
}
