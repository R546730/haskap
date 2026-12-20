// harness/platform/shared/sandbox-helpers/src/env_fd.rs
// Purpose: The command's start with its environment from a descriptor, as each Python script
//   that does it (harness.runtime.env_exec's read_env and the forwarders' copies of it): the
//   descriptor read to its end and closed, its JSON an object of strings or the script's own
//   words and exit 1, then os.execve or os.execvpe with exactly that environment (their checks
//   of it in their order). JSON this parser refuses (or nests past the process's own stack) is
//   put back at the same descriptor and read by the script's own function instead, which then
//   starts the command, so its errors are Python's own. Linux only.
// Used by: netjail_forward.rs, claude_forward.rs, env_exec.rs.

use crate::json::{self, Value};
use crate::pyenv::PyEnv;
use crate::pyerr::{last_errno, oserror, PyErr};
use crate::pystr::{self, S};

const PYTHON: &str = "/usr/bin/python3";

// How a script becomes its command with the environment it read.
#[derive(Clone, Copy)]
pub enum Start {
    // os.execve(command[0], command, env).
    Execve,
    // os.execvpe(command[0], command, env): found on that environment's PATH.
    Execvpe,
}

// What a script's reading of the descriptor is: its module's name, its reading function, the
// words it ends with for an environment that is not an object of strings, those for one that
// is not JSON (env_exec says so; the forwarders let the JSON error through), and its start.
pub struct Reading {
    pub module: &'static str,
    pub function: &'static str,
    pub not_strings: &'static str,
    pub not_json: Option<&'static str>,
    pub start: Start,
}

// Returns: The UnicodeEncodeError os.fsencode raises for ``text``[start..end].
fn surrogate_error(text: &[u32], start: usize, end: usize) -> PyErr {
    let message = if end - start == 1 {
        format!("'utf-8' codec can't encode character '\\u{:04x}' in position {start}: \
                 surrogates not allowed", text[start])
    } else {
        format!("'utf-8' codec can't encode characters in position {start}-{}: surrogates not \
                 allowed", end - 1)
    };
    PyErr { name: "UnicodeEncodeError", message }
}

// Becomes the script's own reading of environment ``bytes`` (put back at descriptor ``fd``)
// and its start of ``command``.
fn python_reads(script: &[u8], fd: i32, bytes: &[u8], command: &[Vec<u8>], how: &Reading) -> ! {
    let call = match how.start {
        Start::Execve => "os.execve",
        Start::Execvpe => "os.execvpe",
    };
    let tail = format!("import importlib.util as u, os, sys\n\
                        s = u.spec_from_file_location('{}', sys.argv[1])\n\
                        m = u.module_from_spec(s)\n\
                        s.loader.exec_module(m)\n\
                        {call}(sys.argv[3], sys.argv[3:], m.{}(int(sys.argv[2])))\n",
                       how.module, how.function);
    // (Made inheritable: the lowest free number, which it takes, can be ``fd`` itself.)
    unsafe {
        let m = libc::memfd_create(c"haskap-env".as_ptr(), 0);
        if m >= 0 && m != fd {
            libc::dup2(m, fd);
            libc::close(m);
        }
        if m >= 0 {
            crate::pyenv::write_all(fd, bytes);
            libc::lseek(fd, 0, libc::SEEK_SET);
        }
    }
    let mut argv: Vec<std::ffi::CString> = Vec::new();
    for a in [PYTHON.as_bytes(), b"-I", b"-c", tail.as_bytes(), script, fd.to_string().as_bytes()]
        .into_iter().chain(command.iter().map(Vec::as_slice)) {
        match std::ffi::CString::new(a) {
            Ok(c) => argv.push(c),
            Err(_) => std::process::exit(1),
        }
    }
    let mut ptrs: Vec<*const libc::c_char> = argv.iter().map(|c| c.as_ptr()).collect();
    ptrs.push(std::ptr::null());
    unsafe {
        libc::execv(argv[0].as_ptr(), ptrs.as_ptr());
    }
    std::process::exit(1)
}

// Reads the environment at descriptor ``fd`` and becomes ``command`` with it, as ``how`` says
// (see the header); ``script`` is the Python script this stands in for.
pub fn start(env: &PyEnv, script: &[u8], fd: i32, command: &[Vec<u8>], how: &Reading) -> ! {
    let mut bytes = Vec::new();
    let mut buf = vec![0u8; 65536];
    loop {
        let n = unsafe { libc::read(fd, buf.as_mut_ptr().cast(), buf.len()) };
        if n < 0 {
            let e = last_errno();
            if e == libc::EINTR {
                continue;
            }
            unsafe {
                libc::close(fd);
            }
            crate::process::die(env, &oserror(e, None));
        }
        if n == 0 {
            break;
        }
        bytes.extend_from_slice(&buf[..n as usize]);
    }
    unsafe {
        libc::close(fd);
    }
    // (On this, the process's own stack: as deep as it holds; deeper is the Python's to read.)
    json::shallow();
    let value = match json::loads_bytes(if bytes.is_empty() { b"{}" } else { &bytes }) {
        Ok(v) => v,
        Err(e) if e.is_valueerror() && how.not_json.is_some() => {
            env.stderr(format!("{}\n", how.not_json.unwrap_or_default()).as_bytes());
            std::process::exit(1)
        }
        Err(_) => python_reads(script, fd, &bytes, command, how),
    };
    let mut pairs = Vec::new();
    if let Value::Obj(entries) = &value {
        for (k, v) in entries {
            if let Value::Str(v) = v {
                pairs.push((k.clone(), v.clone()));
            }
        }
    }
    if !matches!(&value, Value::Obj(e) if e.len() == pairs.len()) {
        env.stderr(format!("{}\n", how.not_strings).as_bytes());
        std::process::exit(1);
    }
    let argv: Vec<S> = command.iter().map(|c| pystr::decode_surrogateescape(c)).collect();
    // os.execve's checks of the environment, in its order (after the command's own, which
    // process::execve makes first): each name, then its value, made bytes, then the name.
    if argv.first().is_some_and(|a| !a.is_empty()) {
        for (k, v) in &pairs {
            for text in [k, v] {
                match pystr::encode_surrogateescape(text) {
                    Err((s, e)) => crate::process::die(env, &surrogate_error(text, s, e)),
                    Ok(b) if b.contains(&0) => crate::process::die(
                        env, &PyErr::new("ValueError", "embedded null byte")),
                    Ok(_) => {}
                }
            }
            if k.is_empty() || k[1..].contains(&('=' as u32)) {
                crate::process::die(env, &PyErr::new("ValueError",
                                                     "illegal environment variable name"));
            }
        }
    }
    let failed = match how.start {
        Start::Execve => crate::process::execve(&argv[0], &argv, &pairs),
        Start::Execvpe => crate::process::execvpe(&argv[0], &argv, &pairs),
    };
    crate::process::die(env, &failed)
}
