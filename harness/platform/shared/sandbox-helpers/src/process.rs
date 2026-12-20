// harness/platform/shared/sandbox-helpers/src/process.rs
// Purpose: The os functions the exec helpers' originals call, with Python's checks and errors:
//   os.execve (its argument checks first: argv[0] not empty, no empty variable name, then the
//   OSError naming the path), os.execv (the process's own environment, an OSError without the
//   path), os.execvp (os.execv over PATH's folders), subprocess.run with its input and output
//   (run_captured, the project hooks'), os.path.isfile, os.access(X_OK),
//   os.getcwd, isatty, and the traceback's last line an uncaught exception ends the process with
//   (exit 1).
// Used by: tool_shell.rs, checked_shell.rs, hook_check.rs, netjail_forward.rs,
//   preview_bridge.rs, target_forward.rs, and the project hooks (hook_answer.rs).

use crate::pyenv::PyEnv;
use crate::pyerr::{last_errno, oserror, PyErr, PyResult};
use crate::pystr::{self, S};
use std::ffi::CString;
use std::os::unix::ffi::OsStrExt;

// Returns: ``text`` as a C string for a system call (os.fsencode). Errors: ValueError for an
//   embedded NUL, UnicodeEncodeError for a surrogate it cannot encode.
pub fn cstr(text: &[u32]) -> PyResult<CString> {
    let b = pystr::encode_surrogateescape(text)
        .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?;
    CString::new(b).map_err(|_| PyErr::new("ValueError", "embedded null byte"))
}

// Returns: os.path.isfile(``p``).
pub fn isfile(p: &[u32]) -> bool {
    match pystr::encode_surrogateescape(p) {
        Ok(b) if !b.contains(&0) => std::fs::metadata(std::ffi::OsStr::from_bytes(&b))
            .map(|m| m.is_file()).unwrap_or(false),
        _ => false,
    }
}

// Returns: os.access(``p``, os.X_OK).
pub fn executable(p: &[u32]) -> bool {
    match cstr(p) {
        Ok(c) => unsafe { libc::access(c.as_ptr(), libc::X_OK) == 0 },
        Err(_) => false,
    }
}

// Returns: os.getcwd() as a Python str. Errors: the OSError it raises (a deleted folder).
pub fn getcwd() -> PyResult<S> {
    let mut buf = vec![0u8; 4096];
    loop {
        let p = unsafe { libc::getcwd(buf.as_mut_ptr() as *mut libc::c_char, buf.len()) };
        if !p.is_null() {
            let n = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
            return Ok(pystr::decode_surrogateescape(&buf[..n]));
        }
        let e = last_errno();
        if e == libc::ERANGE {
            let len = buf.len() * 2;
            buf.resize(len, 0);
            continue;
        }
        return Err(oserror(e, None));
    }
}

// Returns: Whether descriptor ``fd`` is a terminal.
pub fn isatty(fd: i32) -> bool {
    unsafe { libc::isatty(fd) == 1 }
}

// Returns: The NULL-terminated pointer array of ``items``.
fn ptrs(items: &[CString]) -> Vec<*const libc::c_char> {
    let mut v: Vec<*const libc::c_char> = items.iter().map(|c| c.as_ptr()).collect();
    v.push(std::ptr::null());
    v
}

// Becomes ``path`` with ``argv`` and environment ``env`` (os.execve). Returns: the exception
//   Python raises instead (its checks, or the OSError naming ``path``).
pub fn execve(path: &[u32], argv: &[S], env: &[(S, S)]) -> PyErr {
    match execve_errno(path, argv, env) {
        Ok(errno) => {
            let mut name = S::new();
            pystr::repr(path, &mut name);
            oserror(errno, Some(&String::from_utf8_lossy(
                &pystr::encode_stream(&name, "backslashreplace"))))
        }
        Err(e) => e,
    }
}

// Returns: The errno of os.execve's failed execve of ``path``; Errors: the exception of one of
//   its checks (os.execve's, in its order).
fn execve_errno(path: &[u32], argv: &[S], env: &[(S, S)]) -> PyResult<i32> {
    let cpath = cstr(path)?;
    if argv.is_empty() {
        return Err(PyErr::new("ValueError", "execve: argv must not be empty"));
    }
    let cargs = argv.iter().map(|a| cstr(a)).collect::<PyResult<Vec<_>>>()?;
    if cargs[0].as_bytes().is_empty() {
        return Err(PyErr::new("ValueError", "execve: argv first element cannot be empty"));
    }
    let mut cenv = Vec::with_capacity(env.len());
    for (k, v) in env {
        let key = cstr(k)?;
        if key.as_bytes().is_empty() || key.as_bytes()[1..].contains(&b'=') {
            return Err(PyErr::new("ValueError", "illegal environment variable name"));
        }
        let val = cstr(v)?;
        let mut entry = key.into_bytes();
        entry.push(b'=');
        entry.extend_from_slice(val.as_bytes());
        cenv.push(CString::new(entry).expect("no NUL in either part"));
    }
    let (a, e) = (ptrs(&cargs), ptrs(&cenv));
    unsafe {
        libc::execve(cpath.as_ptr(), a.as_ptr(), e.as_ptr());
    }
    Ok(last_errno())
}

// Returns: repr() of bytes ``b`` (b'...', its quote as Python chooses it).
#[cfg(target_os = "linux")]
fn bytes_repr(b: &[u8]) -> String {
    let quote = if b.contains(&b'\'') && !b.contains(&b'"') { '"' } else { '\'' };
    let mut out = format!("b{quote}");
    for &c in b {
        match c {
            b'\\' => out.push_str("\\\\"),
            b'\t' => out.push_str("\\t"),
            b'\n' => out.push_str("\\n"),
            b'\r' => out.push_str("\\r"),
            c if c as char == quote => {
                out.push('\\');
                out.push(quote);
            }
            0x20..=0x7e => out.push(c as char),
            c => out.push_str(&format!("\\x{c:02x}")),
        }
    }
    out.push(quote);
    out
}

// Becomes ``file`` with ``argv`` and environment ``env`` as os.execvpe does: the file itself
// when it names a folder (os.execve's error naming it), else each folder of ``env``'s PATH (or
// os.defpath, /bin:/usr/bin) tried in turn, an error there naming the path tried as bytes, as
// Python's own search does. Returns: the exception Python raises instead (the first that is
// not a missing file or folder, else the last; one of os.execve's checks at once). Linux only.
#[cfg(target_os = "linux")]
pub fn execvpe(file: &[u32], argv: &[S], env: &[(S, S)]) -> PyErr {
    if file.contains(&('/' as u32)) {
        return execve(file, argv, env);
    }
    let Ok(name) = pystr::encode_surrogateescape(file) else {
        return PyErr::new("UnicodeEncodeError", "");
    };
    let path = env.iter().find(|(k, _)| *k == pystr::s("PATH")).map(|(_, v)| v.clone())
        .unwrap_or_else(|| pystr::s("/bin:/usr/bin"));
    let (mut saved, mut last): (Option<PyErr>, Option<PyErr>) = (None, None);
    for dir in path.split(|&c| c == ':' as u32) {
        let Ok(mut full) = pystr::encode_surrogateescape(dir) else {
            return PyErr::new("UnicodeEncodeError", "");
        };
        if !full.is_empty() && full.last() != Some(&b'/') {
            full.push(b'/');
        }
        full.extend_from_slice(&name);
        let errno = match execve_errno(&pystr::decode_surrogateescape(&full), argv, env) {
            Ok(errno) => errno,
            Err(e) => return e,
        };
        let e = oserror(errno, Some(&bytes_repr(&full)));
        if saved.is_none() && errno != libc::ENOENT && errno != libc::ENOTDIR {
            saved = Some(e.clone());
        }
        last = Some(e);
    }
    // INFALLIBLE: a PATH split at ":" has at least one folder, so one was tried.
    saved.or(last).unwrap_or_else(|| PyErr::new("FileNotFoundError", ""))
}

// Becomes ``path`` with ``argv`` and the process's own environment as Python left it
// (os.execv: Python's coerced C environment, duplicates and all). Returns: the exception
// Python raises instead (an OSError without the path).
pub fn execv(env: &PyEnv, path: &[u32], argv: &[S]) -> PyErr {
    let run = || -> PyResult<PyErr> {
        let cpath = cstr(path)?;
        let cargs = argv.iter().map(|a| cstr(a)).collect::<PyResult<Vec<_>>>()?;
        if cargs.is_empty() || cargs[0].as_bytes().is_empty() {
            return Err(PyErr::new("ValueError", "execv() arg 2 first element cannot be empty"));
        }
        let cenv: Vec<CString> = env.raw.iter()
            .map(|e| CString::new(e.clone()).expect("an environment entry has no NUL"))
            .collect();
        let (a, e) = (ptrs(&cargs), ptrs(&cenv));
        unsafe {
            libc::execve(cpath.as_ptr(), a.as_ptr(), e.as_ptr());
        }
        Ok(oserror(last_errno(), None))
    };
    match run() {
        Ok(e) | Err(e) => e,
    }
}

// Becomes ``file`` with ``argv`` as os.execvp does: the file itself when it names a folder,
// else each folder of os.environ's PATH (or os.defpath, /bin:/usr/bin) tried in turn. Returns:
// the exception Python raises instead (the first that is not a missing file or folder, else the
// last; a ValueError at once). Linux only, with the relays that call it.
#[cfg(target_os = "linux")]
pub fn execvp(env: &PyEnv, file: &[u32], argv: &[S]) -> PyErr {
    if file.contains(&('/' as u32)) {
        return execv(env, file, argv);
    }
    let path = env.get_s("PATH").unwrap_or_else(|| pystr::s("/bin:/usr/bin"));
    let (mut saved, mut last): (Option<PyErr>, Option<PyErr>) = (None, None);
    for dir in path.split(|&c| c == ':' as u32) {
        let mut full = dir.to_vec();
        if !full.is_empty() && full.last() != Some(&('/' as u32)) {
            full.push('/' as u32);
        }
        full.extend_from_slice(file);
        let e = execv(env, &full, argv);
        if !e.is_oserror() {
            return e;
        }
        if saved.is_none() && e.name != "FileNotFoundError" && e.name != "NotADirectoryError" {
            saved = Some(e.clone());
        }
        last = Some(e);
    }
    // INFALLIBLE: a PATH split at ":" has at least one folder, so one was tried.
    saved.or(last).unwrap_or_else(|| PyErr::new("FileNotFoundError", ""))
}

// Returns: os.get_exec_path(``env``): the folders of its PATH (``env``'s when given, else
//   os.environ's), or os.defpath's.
#[cfg(target_os = "linux")]
fn exec_path(pyenv: &PyEnv, env: Option<&[(S, S)]>) -> Vec<S> {
    let path = match env {
        Some(pairs) => pairs.iter().find(|(k, _)| *k == pystr::s("PATH")).map(|(_, v)| v.clone()),
        None => pyenv.get_s("PATH"),
    }.unwrap_or_else(|| pystr::s("/bin:/usr/bin"));
    path.split(|&c| c == ':' as u32).map(|d| d.to_vec()).collect()
}

// Returns: (exit status, standard output) of subprocess.run(``args``, input=``input``,
//   stdout=PIPE, env=``env``) (None: this process's own environment, as Python left it):
//   ``args[0]`` found as subprocess finds it (on the environment's PATH unless it names a
//   folder), started with every descriptor past standard error closed and SIGPIPE and SIGXFSZ
//   back to their defaults, given ``input`` while its output is read; a status of -N for a
//   program ended by signal N. Errors: the OSError naming ``args[0]`` when it cannot be
//   started (the first error that is not a missing file or folder, else the last), and
//   Python's checks of the arguments and environment.
#[cfg(target_os = "linux")]
pub fn run_captured(pyenv: &PyEnv, args: &[S], env: Option<&[(S, S)]>, input: &[u8])
                    -> PyResult<(i32, Vec<u8>)> {
    run_child(pyenv, args, env, Some(input), false).map(|(code, out, _err)| (code, out))
}

// Returns: (exit status, standard output, standard error) of subprocess.run as run_captured
//   describes it, its standard input this process's own when ``input`` is None, its standard
//   error read too when ``capture_err`` (capture_output: both read side by side, so a program
//   that fills one is never left waiting), else this process's own (empty here). Errors: as
//   run_captured's.
#[cfg(target_os = "linux")]
pub fn run_child(pyenv: &PyEnv, args: &[S], env: Option<&[(S, S)]>, input: Option<&[u8]>,
                 capture_err: bool) -> PyResult<(i32, Vec<u8>, Vec<u8>)> {
    let envp: Vec<CString> = match env {
        Some(pairs) => {
            let mut out = Vec::with_capacity(pairs.len());
            for (k, v) in pairs {
                let key = pystr::encode_surrogateescape(k)
                    .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?;
                if key.contains(&b'=') {
                    return Err(PyErr::new("ValueError", "illegal environment variable name"));
                }
                let mut entry = key;
                entry.push(b'=');
                entry.extend(pystr::encode_surrogateescape(v)
                    .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?);
                out.push(CString::new(entry)
                    .map_err(|_| PyErr::new("ValueError", "embedded null byte"))?);
            }
            out
        }
        None => pyenv.raw.iter().filter_map(|e| CString::new(e.clone()).ok()).collect(),
    };
    let file = args.first().cloned().unwrap_or_default();
    let tries: Vec<CString> = if file.contains(&('/' as u32)) {
        vec![cstr(&file)?]
    } else {
        exec_path(pyenv, env).into_iter().map(|mut dir| {
            if !dir.is_empty() && dir.last() != Some(&('/' as u32)) {
                dir.push('/' as u32);
            }
            dir.extend_from_slice(&file);
            cstr(&dir)
        }).collect::<PyResult<_>>()?
    };
    let cargs = args.iter().map(|a| cstr(a)).collect::<PyResult<Vec<_>>>()?;
    let (argv, envv) = (ptrs(&cargs), ptrs(&envp));
    let pipe = || -> PyResult<(i32, i32)> {
        let mut fds = [0 as libc::c_int; 2];
        if unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC) } != 0 {
            return Err(oserror(last_errno(), None));
        }
        Ok((fds[0], fds[1]))
    };
    let (in_r, in_w) = if input.is_some() { pipe()? } else { (-1, -1) };
    let (out_r, out_w) = pipe()?;
    let (cap_r, cap_w) = if capture_err { pipe()? } else { (-1, -1) };
    let (err_r, err_w) = pipe()?;
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        return Err(oserror(last_errno(), None));
    }
    if pid == 0 {
        // The child: only system calls from here to the program (no allocation).
        unsafe {
            if in_r >= 0 {
                libc::dup2(in_r, 0);
            }
            libc::dup2(out_w, 1);
            if cap_w >= 0 {
                libc::dup2(cap_w, 2);
            }
            // close_fds: every descriptor past standard error closed at the program's start
            // (CLOSE_RANGE_CLOEXEC, 4), the error pipe's included.
            if libc::syscall(libc::SYS_close_range, 3u32, u32::MAX, 4u32) != 0 {
                for fd in 3..65536 {
                    libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC);
                }
            }
            libc::signal(libc::SIGPIPE, libc::SIG_DFL);
            libc::signal(libc::SIGXFSZ, libc::SIG_DFL);
            let mut saved = 0;
            let mut last = 0;
            for path in &tries {
                libc::execve(path.as_ptr(), argv.as_ptr(), envv.as_ptr());
                last = *libc::__errno_location();
                if last != libc::ENOENT && last != libc::ENOTDIR && saved == 0 {
                    saved = last;
                }
            }
            let errno = if saved != 0 { saved } else { last }.to_ne_bytes();
            libc::write(err_w, errno.as_ptr().cast(), 4);
            libc::_exit(255);
        }
    }
    unsafe {
        for fd in [in_r, out_w, cap_w, err_w] {
            if fd >= 0 {
                libc::close(fd);
            }
        }
    }
    let mut errno = [0u8; 4];
    let got = loop {
        let n = unsafe { libc::read(err_r, errno.as_mut_ptr().cast(), 4) };
        if n >= 0 || last_errno() != libc::EINTR {
            break n;
        }
    };
    unsafe {
        libc::close(err_r);
    }
    let wait = || -> i32 {
        let mut status = 0;
        while unsafe { libc::waitpid(pid, &mut status, 0) } < 0 && last_errno() == libc::EINTR {}
        if libc::WIFSIGNALED(status) { -libc::WTERMSIG(status) } else { libc::WEXITSTATUS(status) }
    };
    if got == 4 {
        unsafe {
            for fd in [in_w, out_r, cap_r] {
                if fd >= 0 {
                    libc::close(fd);
                }
            }
        }
        wait();
        let mut name = S::new();
        pystr::repr(&file, &mut name);
        return Err(oserror(i32::from_ne_bytes(errno), Some(&String::from_utf8_lossy(
            &pystr::encode_stream(&name, "backslashreplace")))));
    }
    // communicate(): the input written beside the output read (a program that stops reading
    // leaves the rest unwritten, as a broken pipe there is ignored).
    let writer = input.map(|data| {
        let data = data.to_vec();
        std::thread::Builder::new().stack_size(64 << 10).spawn(move || {
            let mut rest: &[u8] = &data;
            while !rest.is_empty() {
                let n = unsafe { libc::write(in_w, rest.as_ptr().cast(), rest.len()) };
                if n < 0 {
                    if last_errno() == libc::EINTR {
                        continue;
                    }
                    break;
                }
                rest = &rest[n as usize..];
            }
            unsafe {
                libc::close(in_w);
            }
        })
    });
    if matches!(writer, Some(Err(_))) {
        unsafe {
            libc::close(in_w);
        }
    }
    // Its output and error read as they come, whichever is ready.
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let mut open = vec![(out_r, 0usize)];
    if cap_r >= 0 {
        open.push((cap_r, 1));
    }
    let mut buf = vec![0u8; 65536];
    while !open.is_empty() {
        let mut fds: Vec<libc::pollfd> = open.iter()
            .map(|&(fd, _)| libc::pollfd { fd, events: libc::POLLIN, revents: 0 }).collect();
        if unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, -1) } < 0 {
            if last_errno() == libc::EINTR {
                continue;
            }
            break;
        }
        let mut still = Vec::new();
        for (p, &(fd, which)) in fds.iter().zip(open.iter()) {
            if p.revents == 0 {
                still.push((fd, which));
                continue;
            }
            let n = unsafe { libc::read(fd, buf.as_mut_ptr().cast(), buf.len()) };
            if n > 0 {
                if which == 0 { &mut out } else { &mut err }.extend_from_slice(&buf[..n as usize]);
                still.push((fd, which));
            } else if n < 0 && last_errno() == libc::EINTR {
                still.push((fd, which));
            } else {
                unsafe {
                    libc::close(fd);
                }
            }
        }
        open = still;
    }
    if let Some(Ok(w)) = writer {
        let _ = w.join();
    }
    Ok((wait(), out, err))
}

// Ends the process as Python does on uncaught exception ``e``: the traceback's last line on
// stderr (where there is one; the frames before it are not reproduced), exit status 1.
pub fn die(env: &PyEnv, e: &PyErr) -> ! {
    let mut line = pystr::s(&e.traceback_line());
    line.push(0x0A);
    env.stderr_s(&line);
    std::process::exit(1)
}
