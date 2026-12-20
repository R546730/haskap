// harness/platform/shared/sandbox-helpers/src/preview_bridge.rs
// Purpose: The native form of adapters/_shared/injail/preview_bridge.py (its header says what it
//   does): in DIR, bridge.sock joining each connection to the loopback port its first line
//   names, and ports.json listing the loopback ports listening in the jail (read from its
//   /proc/net/tcp and tcp6 every second); with --dial, DIALS connections kept open to a socket
//   home doing the same, or sending the ports each second; then the command started in this
//   process's place, the bridge going on in a child, its output on /dev/null, until the
//   command's process is gone. Linux only. For any argument list it does not take exactly as
//   harness.entries.broker writes it (DIR, then --exclude with a port in plain digits or --dial
//   with a socket, each a pair), entry.rs starts the Python instead.
// Used by: entry.rs, for `haskap-helper <injail>/preview_bridge.py ARGS` with that script
//   unchanged (harness.entries.broker, chosen by adapters/_shared/injail/helper_bin.py).

use crate::pyerr::{last_errno, oserror};
use crate::pystr;
use crate::relay::{accept, duplex, listen_on, spawn, tcp_connect, unix_bind, unix_connect, Sock,
                   SMALL_STACK};
use std::sync::Arc;
use std::time::{Duration, Instant};

// The connections kept open to a --dial socket at once, each waiting to be used.
const DIALS: usize = 8;
// How often ports.json is written again while its ports stay the same (seconds).
const SAY_EVERY: f64 = 3.0;

// What the bridge was given: its folder, the ports it neither lists nor joins, its socket home.
struct Given {
    exclude: Vec<i64>,
    dial: Option<Vec<u8>>,
}

// Returns: (DIR, what else was given) of ``head`` when every option is one this binary takes.
fn options(head: &[Vec<u8>]) -> Option<(Vec<u8>, Given)> {
    let (dir, rest) = head.split_first()?;
    if rest.len() % 2 != 0 {
        return None;
    }
    let mut given = Given { exclude: Vec::new(), dial: None };
    for pair in rest.chunks(2) {
        match pair[0].as_slice() {
            b"--exclude" => {
                let p = &pair[1];
                if p.is_empty() || p.len() > 10 || !p.iter().all(u8::is_ascii_digit) {
                    return None;
                }
                given.exclude.push(std::str::from_utf8(p).ok()?.parse().ok()?);
            }
            b"--dial" => given.dial = Some(pair[1].clone()),
            _ => return None,
        }
    }
    Some((dir.clone(), given))
}

// Returns: Whether this binary takes argument list ``args`` itself (see the header).
pub fn takes(args: &[Vec<u8>]) -> bool {
    match args.iter().position(|a| a == b"--") {
        Some(at) => at >= 1 && at + 1 < args.len() && options(&args[..at]).is_some(),
        None => false,
    }
}

// Returns: Whether the command's process ``parent`` is still this process's parent.
fn alive(parent: libc::pid_t) -> bool {
    unsafe { libc::getppid() == parent }
}

// Returns: int(``b``) for bytes as Python reads a number written in base 10 (a sign, digits
//   with single underscores between them), else None.
fn py_int(b: &[u8]) -> Option<i64> {
    let (neg, digits) = match b.first() {
        Some(b'-') => (true, &b[1..]),
        Some(b'+') => (false, &b[1..]),
        _ => (false, b),
    };
    if digits.is_empty() || digits[0] == b'_' || digits[digits.len() - 1] == b'_'
        || digits.windows(2).any(|w| w == b"__")
        || !digits.iter().all(|&c| c.is_ascii_digit() || c == b'_') {
        return None;
    }
    let n: i64 = digits.iter().filter(|&&c| c != b'_')
        .try_fold(0i64, |acc, &c| acc.checked_mul(10)?.checked_add((c - b'0') as i64))?;
    Some(if neg { -n } else { n })
}

// Returns: A connection's first line (up to 8 bytes), stripped; None when it ends first
//   (_first_line). Errors: the errno.
fn first_line(conn: &Sock) -> Result<Option<Vec<u8>>, i32> {
    let mut line = Vec::new();
    while line.last() != Some(&b'\n') && line.len() < 8 {
        let mut ch = [0u8; 1];
        if conn.recv(&mut ch, 0)? == 0 {
            return Ok(None);
        }
        line.push(ch[0]);
    }
    let space = |c: &u8| matches!(c, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c);
    let start = line.iter().position(|c| !space(c)).unwrap_or(line.len());
    let end = line.iter().rposition(|c| !space(c)).map_or(start, |i| i + 1);
    Ok(Some(line[start..end.max(start)].to_vec()))
}

// Returns: The loopback ports listening in the jail now, but ``exclude``'s and those under 1024,
//   sorted; None where the Python's thread would die (a row it cannot read).
fn listening(exclude: &[i64]) -> Option<Vec<i64>> {
    let mut found = std::collections::BTreeSet::new();
    for (name, loop_addrs) in [("/proc/net/tcp", ["0100007F", "00000000"]),
                               ("/proc/net/tcp6", ["00000000000000000000000001000000",
                                                   "00000000000000000000000000000000"])] {
        let Ok(text) = std::fs::read_to_string(name) else { continue };
        for row in text.lines().skip(1) {
            let cols: Vec<&str> = row.split_whitespace().collect();
            if cols.len() < 4 || cols[3] != "0A" {
                continue;
            }
            let (addr, port) = cols[1].split_once(':').unwrap_or((cols[1], ""));
            let p = i64::from_str_radix(port, 16).ok()?;
            if loop_addrs.contains(&addr) && p >= 1024 && !exclude.contains(&p) {
                found.insert(p);
            }
        }
    }
    Some(found.into_iter().collect())
}

// Returns: json.dumps of ``ports`` as a list.
fn ports_json(ports: &[i64]) -> String {
    let list: Vec<String> = ports.iter().map(i64::to_string).collect();
    format!("[{}]", list.join(", "))
}

// Joins connection ``conn`` to the port its first line names; on a connection home
// (``home``), "ports" sends the ports listening each second instead (_serve).
fn serve(conn: Sock, exclude: &[i64], home: bool) {
    let Ok(Some(line)) = first_line(&conn) else { return };
    if home && line == b"ports" {
        return list(conn, exclude);
    }
    let port = match py_int(&line) {
        Some(p) if (1024..=65535).contains(&p) && !exclude.contains(&p) => p as u16,
        _ => return,
    };
    // On 127.0.0.1, else on ::1 (a server listening on "localhost" that resolved to IPv6 alone).
    let Ok(up) = tcp_connect(false, port, 10).or_else(|_| tcp_connect(true, port, 10)) else {
        return;
    };
    duplex(conn, up);
}

// Sends connection ``conn`` the ports listening now, a line every second, until it closes.
fn list(conn: Sock, exclude: &[i64]) {
    loop {
        let Some(ports) = listening(exclude) else { return };
        if conn.sendall(format!("{{\"ports\": {}}}\n", ports_json(&ports)).as_bytes()).is_err() {
            return;
        }
        std::thread::sleep(Duration::from_secs(1));
    }
}

// Keeps one connection to the Unix socket ``path`` (a tunnel home) open and waiting, served when
// its first byte comes, a new one opened in its place, while ``parent`` lives (_dial).
fn dial(path: Vec<u8>, exclude: Arc<Vec<i64>>, parent: libc::pid_t) {
    while alive(parent) {
        let conn = match unix_connect(&path) {
            Ok(c) => c,
            Err(_) => {
                std::thread::sleep(Duration::from_secs(1));
                continue;
            }
        };
        let mut first = [0u8; 1];
        if !matches!(conn.recv(&mut first, libc::MSG_PEEK), Ok(1)) {
            drop(conn);
            std::thread::sleep(Duration::from_secs(1));
            continue;
        }
        let ex = exclude.clone();
        if !spawn(SMALL_STACK, move || serve(conn, &ex, true)) {
            return;
        }
    }
}

// Writes ports.json in ``where`` (joined as the Python joins it, after its chdir) whenever its
// ports change, and every SAY_EVERY seconds, while ``parent`` lives (_watch).
fn watch(where_: Vec<u8>, exclude: Arc<Vec<i64>>, parent: libc::pid_t) {
    let mut path = where_;
    if !path.is_empty() && path.last() != Some(&b'/') {
        path.push(b'/');
    }
    path.extend_from_slice(b"ports.json");
    let mut tmp = path.clone();
    tmp.extend_from_slice(b".tmp");
    let (path, tmp) = (os(path), os(tmp));
    let (mut last, mut said): (Option<Vec<i64>>, Option<Instant>) = (None, None);
    while alive(parent) {
        let Some(ports) = listening(&exclude) else { return };
        if last.as_ref() != Some(&ports) || said.is_none_or(|t| t.elapsed().as_secs_f64() >= SAY_EVERY) {
            let at = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos() as f64 / 1e9).unwrap_or(0.0);
            let text = format!("{{\"ports\": {}, \"at\": {}}}", ports_json(&ports),
                               crate::pyfloat::repr(at));
            if std::fs::write(&tmp, text).is_err() || std::fs::rename(&tmp, &path).is_err() {
                return;
            }
            last = Some(ports);
            said = Some(Instant::now());
        }
        std::thread::sleep(Duration::from_secs(1));
    }
}

// Returns: ``b`` as a path.
fn os(b: Vec<u8>) -> std::path::PathBuf {
    std::path::PathBuf::from(<std::ffi::OsString as std::os::unix::ffi::OsStringExt>::from_vec(b))
}

// The bridge (bridge): its dials, bridge.sock in ``where``, its watch; returns when it ends.
fn bridge(where_: Vec<u8>, given: Given, parent: libc::pid_t) {
    let exclude = Arc::new(given.exclude);
    if let Some(path) = &given.dial {
        for _ in 0..DIALS {
            let (p, ex) = (path.clone(), exclude.clone());
            if !spawn(SMALL_STACK, move || dial(p, ex, parent)) {
                return;
            }
        }
    }
    // Bound by its name in the folder (a run's folder can be longer than a socket's address).
    if std::env::set_current_dir(os(where_.clone())).is_err() {
        return;
    }
    let _ = std::fs::remove_file("bridge.sock");
    let Ok(srv) = unix_bind(b"bridge.sock") else { return };
    {
        use std::os::unix::fs::PermissionsExt;
        if std::fs::set_permissions("bridge.sock", std::fs::Permissions::from_mode(0o600)).is_err() {
            return;
        }
    }
    if listen_on(&srv, 32).is_err() {
        return;
    }
    let ex = exclude.clone();
    if !spawn(SMALL_STACK, move || watch(where_, ex, parent)) {
        return;
    }
    while alive(parent) {
        let mut p = libc::pollfd { fd: srv.fd(), events: libc::POLLIN, revents: 0 };
        let n = unsafe { libc::poll(&mut p, 1, 1000) };
        if n == 0 || (n < 0 && last_errno() == libc::EINTR) {
            continue;
        }
        let conn = match accept(&srv) {
            Ok(c) => c,
            Err(e) if e == libc::EAGAIN => continue,
            Err(_) => return,
        };
        let ex = exclude.clone();
        if !spawn(SMALL_STACK, move || serve(conn, &ex, false)) {
            return;
        }
    }
}

// Starts the bridge, then becomes the command (main): ``args`` as ``takes`` accepted them.
pub fn run(args: &[Vec<u8>]) -> ! {
    let env = crate::pyenv::start();
    crate::relay::set_stderr(env.has_stderr);
    let at = args.iter().position(|a| a == b"--").unwrap_or(args.len());
    let Some((where_, given)) = options(&args[..at]) else { std::process::exit(2) };
    let command: Vec<pystr::S> = args[at + 1..].iter().map(|c| pystr::decode_surrogateescape(c)).collect();
    let parent = unsafe { libc::getpid() };
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        crate::process::die(&env, &oserror(last_errno(), None));
    }
    if pid == 0 {
        // The command's output is its own: the bridge holds none of it open.
        let null = unsafe { libc::open(c"/dev/null".as_ptr(), libc::O_RDWR | libc::O_CLOEXEC) };
        if null < 0 {
            crate::process::die(&env, &oserror(last_errno(), Some("'/dev/null'")));
        }
        for fd in 0..3 {
            unsafe {
                libc::dup2(null, fd);
            }
        }
        crate::relay::set_stderr(false);
        bridge(where_, given, parent);
        unsafe { libc::_exit(0) }
    }
    crate::process::die(&env, &crate::process::execvp(&env, &command[0], &command))
}
