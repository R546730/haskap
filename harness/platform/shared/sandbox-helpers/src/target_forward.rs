// harness/platform/shared/sandbox-helpers/src/target_forward.rs
// Purpose: The native form of adapters/_shared/injail/target_forward.py (its header says what it
//   does): a listener in the jail's loopback on each confirmed target app's port, each
//   connection carried to the run's way out as a CONNECT to exactly that host:port and piped;
//   every listener bound before the command starts (one that cannot be, its port taken, stops
//   the run saying which), then the command started in this process's place, the forwarder going
//   on in a child until the command's process is gone. Linux only. For any argument list it does
//   not take exactly as harness.entries.broker writes it (each option a pair, ports in plain
//   digits, hosts plain ASCII), entry.rs starts the Python instead.
// Used by: entry.rs, for `haskap-helper <injail>/target_forward.py ARGS` with that script
//   unchanged (harness.entries.broker, chosen by adapters/_shared/injail/helper_bin.py).

use crate::pyerr::{last_errno, oserror};
use crate::pystr;
use crate::relay::{accept, duplex, find, listen, partition, spawn, tcp_connect, uncaught, Sock,
                   SMALL_STACK};

// The longest the way out may take to answer a CONNECT (seconds).
const CONNECT_TIMEOUT: u64 = 30;

// Returns: ``b`` as a port written in plain digits, else None.
fn port(b: &[u8]) -> Option<u16> {
    if b.is_empty() || b.len() > 5 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(b).ok()?.parse().ok()
}

// Returns: The way out's port and each target (host, port) of ``opts`` as the Python reads
//   them, when every option is one this binary takes (see the header).
fn options(opts: &[Vec<u8>]) -> Option<(u16, Vec<(Vec<u8>, u16)>)> {
    let (mut way_out, mut targets) = (0, Vec::new());
    if opts.len() % 2 != 0 {
        return None;
    }
    for pair in opts.chunks(2) {
        match pair[0].as_slice() {
            b"--way-out" => way_out = port(&pair[1])?,
            b"--target" => {
                let at = pair[1].iter().rposition(|&b| b == b':')?;
                let host = &pair[1][..at];
                let start = host.iter().position(|&b| b != b'[' && b != b']').unwrap_or(host.len());
                let end = host.iter().rposition(|&b| b != b'[' && b != b']').map_or(start, |i| i + 1);
                let host = host[start..end.max(start)].to_vec();
                if !host.iter().all(|&b| (0x21..0x7f).contains(&b)) {
                    return None;
                }
                targets.push((host, port(&pair[1][at + 1..])?));
            }
            _ => return None,
        }
    }
    (way_out != 0 && !targets.is_empty()).then_some((way_out, targets))
}

// Returns: Whether this binary takes argument list ``args`` itself (see the header).
pub fn takes(args: &[Vec<u8>]) -> bool {
    match args.iter().position(|a| a == b"--") {
        Some(at) => at + 1 < args.len() && options(&args[..at]).is_some(),
        None => false,
    }
}

// Returns: A connection to the target through the way out on loopback ``way_out``, its CONNECT
//   answered with 200, and what the way out sent after its answer; None otherwise (_through).
fn through(way_out: u16, host: &[u8], port: u16) -> Option<(Sock, Vec<u8>)> {
    let up = tcp_connect(false, way_out, CONNECT_TIMEOUT).ok()?;
    up.set_timeout(CONNECT_TIMEOUT);
    let target = [host, b":", port.to_string().as_bytes()].concat();
    up.sendall(&[b"CONNECT ", &target[..], b" HTTP/1.1\r\nHost: ", &target[..], b"\r\n\r\n"].concat())
        .ok()?;
    let mut buf = Vec::new();
    while find(&buf, b"\r\n\r\n").is_none() {
        let chunk = up.recv_vec(4096).ok()?;
        if chunk.is_empty() || buf.len() > 65536 {
            return None;
        }
        buf.extend_from_slice(&chunk);
    }
    let (head, rest) = partition(&buf, b"\r\n\r\n");
    let line = match find(head, b"\r\n") {
        Some(i) => &head[..i],
        None => head,
    };
    if find(&[line, b" "].concat(), b" 200 ").is_none() {
        return None;
    }
    up.set_timeout(0);
    Some((up, rest.to_vec()))
}

// Carries connection ``conn`` to the target through the way out (_serve).
fn serve(conn: Sock, way_out: u16, host: &[u8], port: u16) {
    let Some((up, rest)) = through(way_out, host, port) else { return };
    if !rest.is_empty() && conn.sendall(&rest).is_err() {
        return;
    }
    duplex(conn, up);
}

// Hands each connection to ``srv`` to serve on a thread of its own (_accept).
fn accepting(srv: Sock, way_out: u16, host: Vec<u8>, port: u16) {
    let host = std::sync::Arc::new(host);
    loop {
        let conn = match accept(&srv) {
            Ok(c) => c,
            Err(e) => return uncaught(&oserror(e, None)),
        };
        let h = host.clone();
        if !spawn(SMALL_STACK, move || serve(conn, way_out, &h, port)) {
            return;
        }
    }
}

// Starts the forwarder, then becomes the command (main): ``args`` as ``takes`` accepted them.
pub fn run(args: &[Vec<u8>]) -> ! {
    let env = crate::pyenv::start();
    crate::relay::set_stderr(env.has_stderr);
    let at = args.iter().position(|a| a == b"--").unwrap_or(args.len());
    let Some((way_out, targets)) = options(&args[..at]) else { std::process::exit(64) };
    let command: Vec<pystr::S> = args[at + 1..].iter().map(|c| pystr::decode_surrogateescape(c)).collect();
    let parent = unsafe { libc::getpid() };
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
        }
        let mut bound = Vec::new();
        for (host, port) in &targets {
            match listen(host.as_slice() == b"::1", *port, 64) {
                Ok(srv) => bound.push((srv, host.clone(), *port)),
                Err(e) => {
                    let said = format!("0{}", oserror(e, None).message);
                    let said = &said.as_bytes()[..said.len().min(500)];
                    unsafe {
                        libc::write(w, said.as_ptr().cast(), said.len());
                        libc::_exit(1);
                    }
                }
            }
        }
        for (srv, host, port) in bound {
            if !spawn(SMALL_STACK, move || accepting(srv, way_out, host, port)) {
                std::process::exit(1);
            }
        }
        unsafe {
            libc::write(w, b"1".as_ptr().cast(), 1);
            libc::close(w);
        }
        while unsafe { libc::getppid() } == parent {
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
        unsafe { libc::_exit(0) }
    }
    let mut got = [0u8; 512];
    let n = unsafe {
        libc::close(w);
        let n = loop {
            let n = libc::read(r, got.as_mut_ptr().cast(), got.len());
            if n >= 0 || last_errno() != libc::EINTR {
                break n;
            }
        };
        libc::close(r);
        n.max(0) as usize
    };
    if got[..n].first() != Some(&b'1') {
        let why = String::from_utf8_lossy(&got[1.min(n)..n]);
        env.print_err(&pystr::s(&format!("Haskap could not listen for the target app here: {why}\n")));
        std::process::exit(70);
    }
    crate::process::die(&env, &crate::process::execvp(&env, &command[0], &command))
}
