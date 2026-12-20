// harness/platform/shared/sandbox-helpers/src/way_out_relay.rs
// Purpose: The native form of adapters/_shared/injail/way_out_relay.py, the first program of an
//   agent container on Haskap's container daemon (its header says what it does): the
//   container's loopback port the entry's programs reach Haskap's proxy at, each connection
//   joined to the daemon's way out, the relay in a process of its own for the container's life;
//   where the port is already served (a container on the daemon's own network), only the
//   command; the command found on PATH in this process's place. Linux only. For an argument
//   list it does not take exactly as the shim writes it (ports in plain digits, the way out an
//   IPv4 address written plainly), entry.rs starts the Python instead.
// Used by: entry.rs, for `haskap-helper <injail>/way_out_relay.py ARGS` with that script
//   unchanged (adapters/ai_scientist_v3_adapter/shim/haskap_docker.py, given the binary by
//   its runner through adapters/_shared/injail/helper_bin.py).

use crate::pystr::{self, S};
use crate::relay::{accept, connect_to, listen, pipe, spawn, Sock, SMALL_STACK};
use std::sync::Arc;

// Returns: ``b`` as a port written in plain digits, else None.
fn port(b: &[u8]) -> Option<u16> {
    if b.is_empty() || b.len() > 5 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(b).ok()?.parse().ok()
}

// Returns: ``b`` as an IPv4 address written plainly (four numbers 0..255, no leading zeros),
//   else None.
fn address(b: &[u8]) -> Option<[u8; 4]> {
    let text = std::str::from_utf8(b).ok()?;
    let ip: std::net::Ipv4Addr = text.parse().ok()?;
    (ip.to_string() == text).then(|| ip.octets())
}

// Returns: (the container's port, the way out's address and port) of ``args``, when written
//   as this binary takes them.
fn given(args: &[Vec<u8>]) -> Option<(u16, [u8; 4], u16)> {
    if args.len() < 5 || args[3] != b"--" {
        return None;
    }
    Some((port(&args[0])?, address(&args[1])?, port(&args[2])?))
}

// Returns: Whether this binary takes argument list ``args`` itself (see the header).
pub fn takes(args: &[Vec<u8>]) -> bool {
    given(args).is_some()
}

// Joins each connection to ``srv`` to the way out at ``ip``:``way`` (_serve), until one cannot
// be taken.
fn serve(srv: Sock, ip: [u8; 4], way: u16) {
    while let Ok(conn) = accept(&srv) {
        let Ok(up) = connect_to(Some(ip), way, 30) else { continue };
        let (conn, up) = (Arc::new(conn), Arc::new(up));
        let (c, u) = (conn.clone(), up.clone());
        if !spawn(SMALL_STACK, move || pipe(&c, &u)) || !spawn(SMALL_STACK, move || pipe(&up, &conn)) {
            std::process::exit(1);
        }
    }
}

// Starts the relay, then becomes the command (main): ``args`` as ``takes`` accepted them.
pub fn run(args: &[Vec<u8>]) -> ! {
    let env = crate::pyenv::start();
    crate::relay::set_stderr(env.has_stderr);
    let Some((here, ip, way)) = given(args) else { std::process::exit(64) };
    let command: Vec<S> = args[4..].iter().map(|c| pystr::decode_surrogateescape(c)).collect();
    let become_command = || -> ! {
        crate::process::die(&env, &crate::process::execvp(&env, &command[0], &command))
    };
    // (Already served there: a container on the daemon's own network, which serves the way
    // out on this port too.)
    let Ok(srv) = listen(false, here, 64) else { become_command() };
    let pid = unsafe { libc::fork() };
    if pid == 0 {
        unsafe {
            libc::setsid();
        }
        serve(srv, ip, way);
        unsafe { libc::_exit(0) }
    }
    if pid < 0 {
        crate::process::die(&env, &crate::pyerr::oserror(crate::pyerr::last_errno(), None));
    }
    drop(srv);
    become_command()
}
