// harness/platform/shared/sandbox-helpers/src/claude_forward.rs
// Purpose: The native form of harness/subscription/claude_forward.py, the way out of a jail
//   with a network of its own (its header says what it does): 127.0.0.1:PORT joined to the
//   jail's one bound Unix socket, each connection both ways, the forwarder forked off into a
//   session of its own and listening before the command starts in this process's place
//   (found on PATH, with the environment from --env-fd when there is one, as env_fd.rs reads
//   it). Linux only. For any argument list it does not take exactly as harness.runtime.jail
//   writes it (the port and the descriptor in plain digits, the descriptor open), entry.rs
//   starts the Python instead.
// Used by: entry.rs, for `haskap-helper <dir>/claude_forward.py ARGS` with that script
//   unchanged (harness.runtime.jail.Forward.helper, chosen by
//   adapters/_shared/injail/helper_bin.py).

use crate::pyerr::{last_errno, oserror};
use crate::pystr::{self, S};
use crate::relay::{accept, listen, pipe, spawn, uncaught, unix_connect, SMALL_STACK};
use std::sync::Arc;

// Returns: ``b`` as a number of at most ``max`` written in plain digits, else None.
fn digits(b: &[u8], max: u64) -> Option<u64> {
    if b.is_empty() || b.len() > 10 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(b).ok()?.parse().ok().filter(|&n| n <= max)
}

// Returns: (the environment's descriptor, the arguments after it) of ``args``.
fn split(args: &[Vec<u8>]) -> Option<(Option<i32>, &[Vec<u8>])> {
    if args.first().map(Vec::as_slice) == Some(b"--env-fd") {
        let fd = digits(args.get(1)?, i32::MAX as u64)? as i32;
        return Some((Some(fd), &args[2..]));
    }
    Some((None, args))
}

// Returns: Whether this binary takes argument list ``args`` itself (see the header).
pub fn takes(args: &[Vec<u8>]) -> bool {
    let Some((fd, a)) = split(args) else { return false };
    if fd.is_some_and(|fd| unsafe { libc::fcntl(fd, libc::F_GETFD) } < 0) {
        return false;
    }
    a.len() >= 4 && a[2] == b"--" && digits(&a[0], 65535).is_some()
}

// Serves 127.0.0.1:``port``, saying so on ``ready`` once it listens (_serve).
fn serve(port: u16, path: Vec<u8>, ready: i32) -> ! {
    let srv = listen(false, port, 64).unwrap_or_else(|e| {
        uncaught(&oserror(e, None));
        std::process::exit(1)
    });
    unsafe {
        libc::write(ready, b"1".as_ptr().cast(), 1);
        libc::close(ready);
    }
    loop {
        let conn = match accept(&srv) {
            Ok(c) => c,
            Err(e) => {
                uncaught(&oserror(e, None));
                std::process::exit(1)
            }
        };
        let Ok(up) = unix_connect(&path) else { continue };
        let (conn, up) = (Arc::new(conn), Arc::new(up));
        let (c, u) = (conn.clone(), up.clone());
        if !spawn(SMALL_STACK, move || pipe(&c, &u)) || !spawn(SMALL_STACK, move || pipe(&up, &conn)) {
            std::process::exit(1);
        }
    }
}

// Starts the forwarder, then becomes the command (main): ``args`` as ``takes`` accepted them.
pub fn run(script: &[u8], args: &[Vec<u8>]) -> ! {
    let none = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
    unsafe {
        libc::setrlimit(libc::RLIMIT_CORE, &none);
    }
    let env = crate::pyenv::start();
    crate::relay::set_stderr(env.has_stderr);
    let Some((env_fd, a)) = split(args) else { std::process::exit(1) };
    let port = digits(&a[0], 65535).unwrap_or(0) as u16;
    let (path, command) = (a[1].clone(), &a[3..]);
    let mut fds = [0 as libc::c_int; 2];
    if unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC) } != 0 {
        crate::process::die(&env, &oserror(last_errno(), None));
    }
    let (r, w) = (fds[0], fds[1]);
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        crate::process::die(&env, &oserror(last_errno(), None));
    }
    if pid == 0 {
        unsafe {
            libc::close(r);
            if let Some(fd) = env_fd {
                libc::close(fd);
            }
            libc::setsid();
        }
        serve(port, path, w);
    }
    let mut one = [0u8; 1];
    unsafe {
        libc::close(w);
        while libc::read(r, one.as_mut_ptr().cast(), 1) < 0 && last_errno() == libc::EINTR {}
        libc::close(r);
    }
    let Some(fd) = env_fd else {
        let argv: Vec<S> = command.iter().map(|c| pystr::decode_surrogateescape(c)).collect();
        crate::process::die(&env, &crate::process::execvp(&env, &argv[0], &argv));
    };
    crate::env_fd::start(&env, script, fd, command, &crate::env_fd::Reading {
        module: "claude_forward", function: "_read_env",
        not_strings: "claude_forward: the environment given is not an object of strings",
        not_json: None, start: crate::env_fd::Start::Execvpe,
    })
}
