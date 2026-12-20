// harness/platform/shared/sandbox-helpers/src/env_exec.rs
// Purpose: The native form of harness/runtime/env_exec.py (its header says what it does): a
//   jail's program started with its environment read from a descriptor (as env_fd.rs reads
//   it: not JSON, or not an object of strings, each said in env_exec's words), found on that
//   environment's PATH, with no core dump allowed. Linux only. For an argument list it does
//   not take exactly as harness.runtime.jail writes it (the descriptor in plain digits and
//   open), entry.rs starts the Python instead.
// Used by: entry.rs, for `haskap-helper <dir>/env_exec.py FD -- COMMAND` with that script
//   unchanged (harness.runtime.jail.JailSpec.env_helper, chosen by
//   adapters/_shared/injail/helper_bin.py).

// Returns: The descriptor ``b`` names, written in plain digits and open, else None.
fn descriptor(b: &[u8]) -> Option<i32> {
    if b.is_empty() || b.len() > 10 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let fd: i32 = std::str::from_utf8(b).ok()?.parse().ok()?;
    (unsafe { libc::fcntl(fd, libc::F_GETFD) } >= 0).then_some(fd)
}

// Returns: Whether this binary takes argument list ``args`` itself (see the header).
pub fn takes(args: &[Vec<u8>]) -> bool {
    args.len() >= 3 && args[1] == b"--" && descriptor(&args[0]).is_some()
}

// Becomes the command with the environment read (main): ``args`` as ``takes`` accepted them.
pub fn run(script: &[u8], args: &[Vec<u8>]) -> ! {
    let none = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
    unsafe {
        libc::setrlimit(libc::RLIMIT_CORE, &none);
    }
    let env = crate::pyenv::start();
    let Some(fd) = descriptor(&args[0]) else { std::process::exit(1) };
    crate::env_fd::start(&env, script, fd, &args[2..], &crate::env_fd::Reading {
        module: "env_exec", function: "read_env",
        not_strings: "env_exec: the environment given is not an object of strings",
        not_json: Some("env_exec: the environment given is not JSON"),
        start: crate::env_fd::Start::Execvpe,
    })
}
