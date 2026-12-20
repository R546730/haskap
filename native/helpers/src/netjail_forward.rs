// native/helpers/src/netjail_forward.rs
// Purpose: The native form of harness/runtime/netjail_forward.py, the in-jail relay of a jail
//   whose network is harness.runtime.netjail's (its header says what each service does): the
//   same plain, transparent and DNS services to the run's gate, byte for byte on every socket,
//   and the same start (the relay forked off into a session of its own, then the command
//   started in this process's place, with the environment from --env-fd when there is one),
//   in about a millisecond and a megabyte where the Python takes tens of milliseconds and
//   about 13 MiB. Linux only, as netjail is. Without --intercept only (its TLS server needs a
//   TLS library this program does not carry): for that, and for any argument list it does not
//   take exactly as harness.runtime.jail writes it (ports and the descriptor in plain digits,
//   the descriptor open), entry.rs starts the Python instead. Where a thread of the Python dies
//   of an uncaught exception, the last line of its traceback is written (not the frames before
//   it); an environment its JSON parser refuses is read by the Python's own _read_env instead,
//   which then starts the command (so its errors are Python's own).
// Used by: entry.rs, for `haskap-helper <dir>/netjail_forward.py ARGS` with that script
//   unchanged (harness.runtime.jail.Forward.helper, chosen by adapters/_shared/injail/helper_bin.py).

use crate::json::{self, Value};
use crate::pyerr::{last_errno, oserror, PyErr};
use crate::pystr::{self, S};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

const SO_ORIGINAL_DST: libc::c_int = 80;
// The ports whose protocol's server speaks first: SMTP (25, 587), POP3 (110), IMAP (143).
const SERVER_FIRST: [u16; 4] = [25, 110, 143, 587];
// A connection's threads need little stack, and a DNS answer's not much more: the gate's JSON
// is read there when it holds at most INLINE_OPENS brackets (its nesting can be no deeper).
// One with more is read on a thread of its own whose stack lets the parser recurse as deep as
// Python's does on its 8 MiB (entry.rs's STACK: address space, not memory, until used), or,
// when no such thread can be made, as deep as SHALLOW_DEPTH on an ordinary one.
const SMALL_STACK: usize = 64 << 10;
const DNS_STACK: usize = 256 << 10;
const INLINE_OPENS: usize = 200;
const DEEP_STACK: usize = 256 << 20;
const SHALLOW_STACK: usize = 8 << 20;
const PYTHON: &str = "/usr/bin/python3";
// Whether sys.stderr existed at start (else a thread's traceback goes nowhere).
static STDERR: AtomicBool = AtomicBool::new(false);

// One socket, closed when its last holder drops it.
struct Sock(OwnedFd);

impl Sock {
    fn fd(&self) -> RawFd {
        self.0.as_raw_fd()
    }

    // Returns: socket.recv into ``buf`` with ``flags`` (retried on EINTR). Errors: the errno.
    fn recv(&self, buf: &mut [u8], flags: libc::c_int) -> Result<usize, i32> {
        loop {
            let n = unsafe { libc::recv(self.fd(), buf.as_mut_ptr().cast(), buf.len(), flags) };
            if n >= 0 {
                return Ok(n as usize);
            }
            let e = last_errno();
            if e != libc::EINTR {
                return Err(e);
            }
        }
    }

    // Returns: socket.recv(``max``) as a new buffer.
    fn recv_vec(&self, max: usize) -> Result<Vec<u8>, i32> {
        let mut buf = vec![0u8; max];
        let n = self.recv(&mut buf, 0)?;
        buf.truncate(n);
        Ok(buf)
    }

    // Sends all of ``data`` (socket.sendall). Errors: the errno.
    fn sendall(&self, mut data: &[u8]) -> Result<(), i32> {
        while !data.is_empty() {
            let n = unsafe { libc::send(self.fd(), data.as_ptr().cast(), data.len(), 0) };
            if n < 0 {
                let e = last_errno();
                if e == libc::EINTR {
                    continue;
                }
                return Err(e);
            }
            data = &data[n as usize..];
        }
        Ok(())
    }

    // socket.shutdown(SHUT_RDWR), its failure ignored.
    fn shutdown(&self) {
        unsafe {
            libc::shutdown(self.fd(), libc::SHUT_RDWR);
        }
    }
}

// Returns: A new socket of ``domain`` and ``kind`` (close-on-exec, as Python's are).
fn socket(domain: libc::c_int, kind: libc::c_int) -> Result<Sock, i32> {
    let fd = unsafe { libc::socket(domain, kind | libc::SOCK_CLOEXEC, 0) };
    if fd < 0 {
        return Err(last_errno());
    }
    // SAFETY: ``fd`` was just made and is owned by nothing else.
    Ok(Sock(unsafe { OwnedFd::from_raw_fd(fd) }))
}

// Returns: 127.0.0.1:``port``.
fn loopback(port: u16) -> libc::sockaddr_in {
    let mut a: libc::sockaddr_in = unsafe { std::mem::zeroed() };
    a.sin_family = libc::AF_INET as libc::sa_family_t;
    a.sin_port = port.to_be();
    a.sin_addr.s_addr = u32::from_be_bytes([127, 0, 0, 1]).to_be();
    a
}

// Returns: ``s`` bound to 127.0.0.1:``port``. Errors: the errno.
fn bind(s: &Sock, port: u16) -> Result<(), i32> {
    let a = loopback(port);
    let r = unsafe { libc::bind(s.fd(), (&a as *const libc::sockaddr_in).cast(),
                                std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t) };
    if r == 0 { Ok(()) } else { Err(last_errno()) }
}

// Returns: A connection to the gate's Unix socket at ``path`` (as Python's connect: a path
//   longer than sun_path refused). Errors: the errno.
fn gate(path: &[u8]) -> Result<Sock, i32> {
    let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    if path.len() > addr.sun_path.len() {
        return Err(libc::ENAMETOOLONG);
    }
    let s = socket(libc::AF_UNIX, libc::SOCK_STREAM)?;
    addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
    for (i, b) in path.iter().enumerate() {
        addr.sun_path[i] = *b as libc::c_char;
    }
    let len = (std::mem::size_of::<libc::sa_family_t>() + path.len()) as libc::socklen_t;
    loop {
        if unsafe { libc::connect(s.fd(), (&addr as *const libc::sockaddr_un).cast(), len) } == 0 {
            return Ok(s);
        }
        let e = last_errno();
        if e != libc::EINTR {
            return Err(e);
        }
    }
}

// Returns: A socket listening on 127.0.0.1:``port`` (SO_REUSEADDR, a backlog of 128).
fn listen(port: u16) -> Result<Sock, i32> {
    let s = socket(libc::AF_INET, libc::SOCK_STREAM)?;
    let one: libc::c_int = 1;
    unsafe {
        libc::setsockopt(s.fd(), libc::SOL_SOCKET, libc::SO_REUSEADDR,
                         (&one as *const libc::c_int).cast(),
                         std::mem::size_of::<libc::c_int>() as libc::socklen_t);
    }
    bind(&s, port)?;
    if unsafe { libc::listen(s.fd(), 128) } != 0 {
        return Err(last_errno());
    }
    Ok(s)
}

// Returns: The next connection to ``srv`` (retried on EINTR). Errors: the errno.
fn accept(srv: &Sock) -> Result<Sock, i32> {
    loop {
        let fd = unsafe { libc::accept4(srv.fd(), std::ptr::null_mut(), std::ptr::null_mut(),
                                        libc::SOCK_CLOEXEC) };
        if fd >= 0 {
            // SAFETY: ``fd`` was just accepted and is owned by nothing else.
            return Ok(Sock(unsafe { OwnedFd::from_raw_fd(fd) }));
        }
        let e = last_errno();
        if e != libc::EINTR {
            return Err(e);
        }
    }
}

// Writes the last line of the traceback a thread of the Python dies with, for ``e``.
fn uncaught(e: &PyErr) {
    if STDERR.load(Ordering::Relaxed) {
        crate::pyenv::write_all(2, format!("{}\n", e.traceback_line()).as_bytes());
    }
}

// Returns: Whether ``f`` was started on a thread of ``stack`` bytes; when it could not be, the
//   RuntimeError Python raises is written (and ``f``, with what it holds, dropped).
fn spawn(stack: usize, f: impl FnOnce() + Send + 'static) -> bool {
    if std::thread::Builder::new().stack_size(stack).spawn(f).is_ok() {
        return true;
    }
    uncaught(&PyErr::new("RuntimeError", "can't start new thread"));
    false
}

// Returns: Where ``needle`` first is in ``hay``.
fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

// Returns: bytes.partition(``sep``)'s first and last parts.
fn partition<'a>(data: &'a [u8], sep: &[u8]) -> (&'a [u8], &'a [u8]) {
    match find(data, sep) {
        Some(i) => (&data[..i], &data[i + sep.len()..]),
        None => (data, &[]),
    }
}

// Carries ``a`` to ``b`` until either ends, then shuts both down (_pipe). Its buffer's memory
// is used only as far as data has filled it (an idle connection holds next to none).
fn pipe(a: &Sock, b: &Sock) {
    let mut buf: Vec<u8> = Vec::with_capacity(65536);
    loop {
        let n = loop {
            let n = unsafe { libc::recv(a.fd(), buf.as_mut_ptr().cast(), buf.capacity(), 0) };
            if n >= 0 || last_errno() != libc::EINTR {
                break n;
            }
        };
        if n <= 0 {
            break;
        }
        // SAFETY: recv wrote the first ``n`` bytes of the buffer's capacity.
        let data = unsafe { std::slice::from_raw_parts(buf.as_ptr(), n as usize) };
        if b.sendall(data).is_err() {
            break;
        }
    }
    a.shutdown();
    b.shutdown();
}

// Carries ``conn`` and ``up`` both ways (one way on a thread of its own, the other here); both
// are closed once both ways have ended.
fn duplex(conn: Sock, up: Sock) {
    let (conn, up) = (Arc::new(conn), Arc::new(up));
    let (c, u) = (conn.clone(), up.clone());
    if spawn(SMALL_STACK, move || pipe(&c, &u)) {
        pipe(&up, &conn);
    }
}

// Returns: The server name of a TLS ClientHello in ``d``, else "" (_sni).
fn sni(d: &[u8]) -> S {
    let byte = |i: usize| d.get(i).map(|&b| b as usize);
    let short = |i: usize| (i + 2 <= d.len()).then(|| u16::from_be_bytes([d[i], d[i + 1]]) as usize);
    let found = || -> Option<S> {
        if d.len() < 43 || d[0] != 0x16 || d[5] != 0x01 {
            return Some(S::new());
        }
        let mut i = 43;
        i += 1 + byte(i)?;
        i += 2 + short(i)?;
        i += 1 + byte(i)?;
        let end = i + 2 + short(i)?;
        i += 2;
        while i + 4 <= end {
            let (kind, size) = (short(i)?, short(i + 2)?);
            if kind == 0 {
                let n = short(i + 7)?;
                let at = (i + 9).min(d.len());
                return Some(d[at..(i + 9 + n).min(d.len())].iter()
                    .map(|&b| if b < 0x80 { b as u32 } else { 0xFFFD }).collect());
            }
            i += 4 + size;
        }
        Some(S::new())
    };
    found().unwrap_or_default()
}

// Returns: ``text`` split at each ``sep`` (str.split(sep)).
fn split(text: &[u32], sep: &[u32]) -> Vec<S> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut i = 0;
    while i + sep.len() <= text.len() {
        if &text[i..i + sep.len()] == sep {
            out.push(text[start..i].to_vec());
            i += sep.len();
            start = i;
        } else {
            i += 1;
        }
    }
    out.push(text[start..].to_vec());
    out
}

// Returns: The Host header of a plain HTTP request's start in ``d``, else "" (_host).
fn host(d: &[u8]) -> S {
    let head: S = d[..find(d, b"\r\n\r\n").unwrap_or(d.len())].iter().map(|&b| b as u32).collect();
    for line in split(&head, &pystr::s("\r\n")).into_iter().skip(1) {
        let colon = line.iter().position(|&c| c == ':' as u32);
        let (name, value) = match colon {
            Some(i) => (&line[..i], &line[i + 1..]),
            None => (&line[..], &[][..]),
        };
        let name = pystr::strip(name);
        if name.len() == 4 && name.iter().zip("host".bytes())
            .all(|(&c, h)| c < 0x80 && (c as u8).to_ascii_lowercase() == h) {
            let value = pystr::strip(value);
            if value.first() == Some(&('[' as u32)) {
                return value;
            }
            return match value.iter().rposition(|&c| c == ':' as u32) {
                Some(i) => value[..i].to_vec(),
                None => value,
            };
        }
    }
    S::new()
}

// Returns: The UnicodeEncodeError ``codec`` raises for ``text``[start..end] (``reason``).
fn encode_error(codec: &str, text: &[u32], start: usize, end: usize, reason: &str) -> PyErr {
    let message = if end - start == 1 {
        let c = text[start];
        let shown = if c < 0x100 {
            format!("\\x{c:02x}")
        } else if c < 0x10000 {
            format!("\\u{c:04x}")
        } else {
            format!("\\U{c:08x}")
        };
        format!("'{codec}' codec can't encode character '{shown}' in position {start}: {reason}")
    } else {
        format!("'{codec}' codec can't encode characters in position {start}-{}: {reason}", end - 1)
    };
    PyErr { name: "UnicodeEncodeError", message }
}

// Returns: ``text``.encode("ascii"). Errors: its UnicodeEncodeError.
fn ascii(text: &[u32]) -> Result<Vec<u8>, PyErr> {
    match text.iter().position(|&c| c >= 0x80) {
        None => Ok(text.iter().map(|&c| c as u8).collect()),
        Some(start) => {
            let end = text[start..].iter().position(|&c| c < 0x80).map_or(text.len(), |n| start + n);
            Err(encode_error("ascii", text, start, end, "ordinal not in range(128)"))
        }
    }
}

// Asks the gate for a connection to where ``conn`` was made to (_transparent).
fn transparent(conn: Sock, path: &[u8]) {
    let mut dst: libc::sockaddr_in = unsafe { std::mem::zeroed() };
    let mut len = std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t;
    if unsafe { libc::getsockopt(conn.fd(), libc::SOL_IP, SO_ORIGINAL_DST,
                                 (&mut dst as *mut libc::sockaddr_in).cast(), &mut len) } != 0 {
        return;
    }
    let port = u16::from_be(dst.sin_port);
    let o = u32::from_be(dst.sin_addr.s_addr).to_be_bytes();
    let ip = format!("{}.{}.{}.{}", o[0], o[1], o[2], o[3]);
    // A protocol whose server speaks first sends no first bytes to peek at; else what came
    // within 5 seconds, read without consuming it.
    let mut first = Vec::new();
    if !SERVER_FIRST.contains(&port) {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let left = deadline.saturating_duration_since(std::time::Instant::now());
            let mut p = libc::pollfd { fd: conn.fd(), events: libc::POLLIN, revents: 0 };
            let ms = left.as_nanos().div_ceil(1_000_000).min(i32::MAX as u128) as i32;
            let n = unsafe { libc::poll(&mut p, 1, ms) };
            if n < 0 && last_errno() == libc::EINTR {
                continue;
            }
            if n <= 0 {
                break;
            }
            let mut buf = [0u8; 4096];
            match conn.recv(&mut buf, libc::MSG_PEEK | libc::MSG_DONTWAIT) {
                Ok(k) => {
                    first = buf[..k].to_vec();
                    break;
                }
                Err(e) if e == libc::EAGAIN => continue,
                Err(_) => break,
            }
        }
    }
    let mut name = sni(&first);
    if name.is_empty() && port == 80 {
        name = host(&first);
    }
    let Ok(up) = gate(path) else { return };
    let mut head = pystr::s(&format!("CONNECT {ip}:{port} HTTP/1.1\r\nHost: {ip}:{port}\r\n"));
    if !name.is_empty() && name.iter().all(|&c| pystr::isalnum(c) || c == '.' as u32 || c == '-' as u32) {
        pystr::push(&mut head, "X-Haskap-Name: ");
        head.extend_from_slice(&name);
        pystr::push(&mut head, "\r\n");
    }
    pystr::push(&mut head, "\r\n");
    let bytes = match ascii(&head) {
        Ok(b) => b,
        Err(e) => return uncaught(&e),
    };
    if up.sendall(&bytes).is_err() {
        return;
    }
    let mut answer = Vec::new();
    while find(&answer, b"\r\n\r\n").is_none() {
        match up.recv_vec(4096) {
            Ok(chunk) if chunk.is_empty() => break,
            Ok(chunk) => answer.extend_from_slice(&chunk),
            Err(_) => return,
        }
    }
    if !answer.starts_with(b"HTTP/1.1 200") {
        return;
    }
    // What came after the gate's answer is the server's (a server that speaks first).
    let early = partition(&answer, b"\r\n\r\n").1;
    if !early.is_empty() && conn.sendall(early).is_err() {
        return;
    }
    duplex(conn, up);
}

// Returns: The gate's whole answer to ``request`` on a connection of its own. Errors: the errno.
fn ask(path: &[u8], request: &[u8]) -> Result<Vec<u8>, i32> {
    let up = gate(path)?;
    up.sendall(request)?;
    let mut got = Vec::new();
    loop {
        let chunk = up.recv_vec(4096)?;
        if chunk.is_empty() {
            return Ok(got);
        }
        got.extend_from_slice(&chunk);
    }
}

// Returns: The items iterating ``v`` gives (a list's items, a dict's keys, a str's
//   characters). Errors: TypeError for a value that is not iterable.
fn items(v: &Value) -> Result<Vec<Value>, PyErr> {
    match v {
        Value::Arr(x) => Ok(x.clone()),
        Value::Obj(x) => Ok(x.iter().map(|(k, _)| Value::Str(k.clone())).collect()),
        Value::Str(s) => Ok(s.iter().map(|&c| Value::Str(vec![c])).collect()),
        other => Err(PyErr { name: "TypeError",
                             message: format!("'{}' object is not iterable", json::type_name(other)) }),
    }
}

// Returns: json.loads(``bytes``): here when it is shallow enough for this thread, else on a
//   thread deep enough for it (see DEEP_STACK).
fn loads(bytes: &[u8]) -> Result<Value, PyErr> {
    if bytes.iter().filter(|&&b| b == b'[' || b == b'{').count() <= INLINE_OPENS {
        return json::loads_bytes(bytes);
    }
    for stack in [DEEP_STACK, SHALLOW_STACK] {
        if stack == SHALLOW_STACK {
            json::shallow();
        }
        let owned = bytes.to_vec();
        if let Ok(reader) = std::thread::Builder::new().stack_size(stack)
            .spawn(move || json::loads_bytes(&owned)) {
            // (A panic aborts the whole process: a join that fails never returns here.)
            return reader.join().unwrap_or_else(|_| Err(PyErr::new("RecursionError", "")));
        }
    }
    Err(PyErr::new("RuntimeError", "can't start new thread"))
}

// Returns: json.loads(``body`` or b"[]"), None for a ValueError's.
fn body_json(body: &[u8]) -> Result<Option<Value>, PyErr> {
    match loads(if body.is_empty() { b"[]" } else { body }) {
        Ok(v) => Ok(Some(v)),
        Err(e) if e.is_valueerror() => Ok(None),
        Err(e) => Err(e),
    }
}

// Returns: The gate's addresses for ``name``, or None when refused (_resolve). Errors: what
//   the Python does not catch there (a body that is not iterable, nesting past its limit).
fn resolve(path: &[u8], name: &[u8]) -> Result<Option<Vec<S>>, PyErr> {
    let Ok(got) = ask(path, &[b"RESOLVE ", name, b" HTTP/1.1\r\n\r\n"].concat()) else {
        return Ok(None);
    };
    let (head, body) = partition(&got, b"\r\n\r\n");
    if !head.starts_with(b"HTTP/1.1 200") {
        return Ok(None);
    }
    let Some(v) = body_json(body)? else { return Ok(None) };
    Ok(Some(items(&v)?.into_iter()
        .filter_map(|a| if let Value::Str(s) = a { Some(s) } else { None }).collect()))
}

// Returns: ``v`` as int(``v``) when isinstance(v, int) and 0 <= v <= 65535.
fn preference(v: &Value) -> Option<u16> {
    match v {
        Value::Bool(b) => Some(*b as u16),
        Value::Int(d) => {
            let digits = d.strip_prefix('-').unwrap_or(d);
            if digits.len() > 6 {
                return None;
            }
            let n: i64 = digits.parse().ok()?;
            let n = if d.starts_with('-') { -n } else { n };
            u16::try_from(n).ok()
        }
        _ => None,
    }
}

// Returns: The gate's mail servers for domain ``name``: [] when it refuses, None when it could
//   not look them up (_mx). Errors: what the Python does not catch there.
fn mx(path: &[u8], name: &[u8]) -> Result<Option<Vec<(u16, Vec<u8>)>>, PyErr> {
    let Ok(got) = ask(path, &[b"MX ", name, b" HTTP/1.1\r\n\r\n"].concat()) else {
        return Ok(None);
    };
    let (head, body) = partition(&got, b"\r\n\r\n");
    if head.starts_with(b"HTTP/1.1 502") {
        return Ok(None);
    }
    if !head.starts_with(b"HTTP/1.1 200") {
        return Ok(Some(Vec::new()));
    }
    let Some(v) = body_json(body)? else { return Ok(None) };
    let Ok(all) = items(&v) else { return Ok(None) };
    let mut out = Vec::new();
    for item in all {
        let pair = match items(&item) {
            Ok(p) if p.len() == 2 => p,
            _ => return Ok(None),
        };
        let (Some(p), Value::Str(h)) = (preference(&pair[0]), &pair[1]) else { continue };
        if h.iter().all(|&c| c < 0x80)
            && split(h, &pystr::s(".")).iter().all(|lb| !lb.is_empty() && lb.len() <= 63) {
            out.push((p, h.iter().map(|&c| c as u8).collect()));
        }
    }
    Ok(Some(out))
}

// Returns: Host name ``name`` in DNS's wire form.
fn wire(name: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    for lb in name.split(|&b| b == b'.') {
        out.push(lb.len() as u8);
        out.extend_from_slice(lb);
    }
    out.push(0);
    out
}

// Returns: strtoul(``s`` from ``at``, base 0) as glibc reads a number starting with a digit:
//   its value and where it ends; None past an unsigned long.
fn strtoul(s: &[u8], at: usize) -> Option<(u64, usize)> {
    let (radix, mut i) = match (s[at], s.get(at + 1)) {
        (b'0', Some(b'x' | b'X')) if s.get(at + 2).is_some_and(u8::is_ascii_hexdigit) => (16, at + 2),
        // ("0x" with no hex digit after it is the number 0, ending at the x.)
        (b'0', Some(b'x' | b'X')) => return Some((0, at + 1)),
        (b'0', _) => (8, at),
        _ => (10, at),
    };
    let mut value: u64 = 0;
    while let Some(d) = s.get(i).and_then(|&c| (c as char).to_digit(radix)) {
        value = value.checked_mul(radix as u64)?.checked_add(d as u64)?;
        i += 1;
    }
    Some((value, i))
}

// Returns: inet_aton(3) of ``s`` as glibc, the C library Python uses, reads it: up to four
//   numbers split by "." (each decimal, octal with a leading 0, or hex with 0x), the last one
//   filling what the others leave, and anything after it only from a space on (so the same
//   answer from every build of this program, whatever its own C library).
fn glibc_aton(s: &[u8]) -> Option<[u8; 4]> {
    let mut parts: Vec<u8> = Vec::new();
    let mut i = 0;
    let last = loop {
        if !s.get(i).is_some_and(u8::is_ascii_digit) {
            return None;
        }
        let (value, end) = strtoul(s, i)?;
        if value > 0xffff_ffff {
            return None;
        }
        i = end;
        if s.get(i) != Some(&b'.') {
            break value;
        }
        if parts.len() > 2 || value > 0xff {
            return None;
        }
        parts.push(value as u8);
        i += 1;
    };
    if !matches!(s.get(i), None | Some(b' ' | b'\t' | b'\n' | 0x0b | 0x0c | b'\r')) {
        return None;
    }
    if last > [0xffff_ffff, 0xff_ffff, 0xffff, 0xff][parts.len()] {
        return None;
    }
    let mut out = (last as u32).to_be_bytes();
    for (k, p) in parts.iter().enumerate() {
        out[k] |= p;
    }
    Some(out)
}

// Returns: socket.inet_aton(``a``). Errors: Python's for a str it cannot take.
fn aton(a: &[u32]) -> Result<[u8; 4], PyErr> {
    let b = pystr::encode_strict(a)
        .map_err(|(s, e)| encode_error("utf-8", a, s, e, "surrogates not allowed"))?;
    if b.contains(&0) {
        return Err(PyErr::new("ValueError", "embedded null character"));
    }
    glibc_aton(&b).ok_or_else(|| PyErr::new("OSError", "illegal IP address string passed to inet_aton"))
}

// Returns: struct.pack("!H", ``n``). Errors: struct.error past 65535.
fn short(n: usize) -> Result<[u8; 2], PyErr> {
    u16::try_from(n).map(u16::to_be_bytes)
        .map_err(|_| PyErr::new("struct.error", "'H' format requires 0 <= number <= 65535"))
}

// Returns: A DNS header: ``qid``, ``flags``, one question and ``answers`` answers.
fn header(qid: &[u8], flags: u16, questions: u16, answers: usize) -> Result<Vec<u8>, PyErr> {
    let mut out = qid.to_vec();
    out.extend_from_slice(&flags.to_be_bytes());
    out.extend_from_slice(&questions.to_be_bytes());
    out.extend_from_slice(&short(answers)?);
    out.extend_from_slice(&[0, 0, 0, 0]);
    Ok(out)
}

// Returns: The DNS answer to ``q`` (a DNS message), asking the gate for an A or MX query
//   (_answer). Errors: what the Python raises out of it.
fn answer(path: &[u8], q: &[u8]) -> Result<Vec<u8>, PyErr> {
    if q.len() < 12 {
        return Ok(Vec::new());
    }
    let qid = &q[..2];
    let qd = u16::from_be_bytes([q[4], q[5]]);
    let (mut i, mut labels) = (12usize, Vec::new());
    let format_error = header(qid, 0x8181, 0, 0);
    loop {
        let Some(&n) = q.get(i) else { return format_error };
        if n == 0 {
            break;
        }
        let label = &q[(i + 1).min(q.len())..(i + 1 + n as usize).min(q.len())];
        if label.iter().any(|&b| b >= 0x80) {
            return format_error;
        }
        labels.push(label);
        i += 1 + n as usize;
    }
    if i + 5 > q.len() {
        return format_error;
    }
    let qtype = u16::from_be_bytes([q[i + 1], q[i + 2]]);
    let question = &q[12..i + 5];
    let mut name = labels.join(&b'.');
    while name.last() == Some(&b'.') {
        name.pop();
    }
    name.make_ascii_lowercase();
    if qd == 1 && qtype == 15 && !name.is_empty() {
        let servers = mx(path, &name)?;
        let mut rrs = Vec::new();
        for (p, h) in servers.iter().flatten() {
            let w = wire(h);
            let mut rr = vec![0xc0, 0x0c, 0, 15, 0, 1, 0, 0, 0, 60];
            rr.extend_from_slice(&short(2 + w.len())?);
            rr.extend_from_slice(&p.to_be_bytes());
            rr.extend_from_slice(&w);
            rrs.push(rr);
        }
        let mut out = header(qid, 0x8180 | if servers.is_none() { 2 } else { 0 }, 1, rrs.len())?;
        out.extend_from_slice(question);
        out.extend(rrs.concat());
        return Ok(out);
    }
    let (mut addresses, mut rcode) = (Vec::new(), 0);
    if qd == 1 && qtype == 1 && !name.is_empty() {
        match resolve(path, &name)? {
            None => rcode = 5,
            Some(got) => addresses = got,
        }
    }
    let mut answers = Vec::new();
    for a in &addresses {
        answers.extend_from_slice(&[0xc0, 0x0c, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4]);
        answers.extend_from_slice(&aton(a)?);
    }
    let mut out = header(qid, 0x8180 | rcode, 1, addresses.len())?;
    out.extend_from_slice(question);
    out.extend(answers);
    Ok(out)
}

// Answers each DNS query to UDP port ``port`` on a thread of its own (_dns_udp).
fn dns_udp(port: u16, path: Arc<Vec<u8>>) {
    let s = match socket(libc::AF_INET, libc::SOCK_DGRAM).and_then(|s| bind(&s, port).map(|_| s)) {
        Ok(s) => Arc::new(s),
        Err(e) => return uncaught(&oserror(e, None)),
    };
    loop {
        let mut buf = vec![0u8; 4096];
        let mut peer: libc::sockaddr_in = unsafe { std::mem::zeroed() };
        let mut plen = std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t;
        let n = unsafe { libc::recvfrom(s.fd(), buf.as_mut_ptr().cast(), buf.len(), 0,
                                        (&mut peer as *mut libc::sockaddr_in).cast(), &mut plen) };
        if n < 0 {
            let e = last_errno();
            if e == libc::EINTR {
                continue;
            }
            return uncaught(&oserror(e, None));
        }
        buf.truncate(n as usize);
        let (s, path) = (s.clone(), path.clone());
        let started = spawn(DNS_STACK, move || match answer(&path, &buf) {
            Ok(out) => loop {
                let r = unsafe { libc::sendto(s.fd(), out.as_ptr().cast(), out.len(), 0,
                                              (&peer as *const libc::sockaddr_in).cast(), plen) };
                if r >= 0 {
                    break;
                }
                let e = last_errno();
                if e != libc::EINTR {
                    break uncaught(&oserror(e, None));
                }
            },
            Err(e) => uncaught(&e),
        });
        if !started {
            return;
        }
    }
}

// Answers the one DNS query on TCP connection ``conn`` (_dns_tcp_one).
fn dns_tcp_one(conn: Sock, path: &[u8]) {
    let mut two = [0u8; 2];
    if conn.recv(&mut two, 0) != Ok(2) {
        return;
    }
    let want = u16::from_be_bytes(two) as usize;
    let mut q = Vec::new();
    while q.len() < want {
        match conn.recv_vec(want - q.len()) {
            Ok(chunk) if chunk.is_empty() => break,
            Ok(chunk) => q.extend_from_slice(&chunk),
            Err(_) => return,
        }
    }
    match answer(path, &q) {
        Ok(out) => {
            if let Ok(n) = short(out.len()) {
                let _ = conn.sendall(&[&n[..], &out].concat());
            }
        }
        // (OSError and struct.error are caught there; anything else is not.)
        Err(e) if e.is_oserror() || e.name == "struct.error" => {}
        Err(e) => uncaught(&e),
    }
}

// Hands each connection to ``srv`` to ``handle`` on a thread of its own (of ``stack`` bytes),
// until a connection cannot be taken or a thread not started (_accepting).
fn accepting(srv: Sock, stack: usize, handle: impl Fn(Sock) + Send + Sync + 'static) {
    let handle = Arc::new(handle);
    loop {
        let conn = match accept(&srv) {
            Ok(c) => c,
            Err(e) => return uncaught(&oserror(e, None)),
        };
        let h = handle.clone();
        let work = move || h(conn);
        if !spawn(stack, work) {
            return;
        }
    }
}

// Ends this process as the Python does on uncaught exception ``e``.
fn die(e: &PyErr) -> ! {
    uncaught(e);
    std::process::exit(1)
}

// Serves the relay's ports, saying so on descriptor ``ready`` once they listen (_serve).
fn serve(port: u16, tcp: u16, dns: u16, path: Vec<u8>, ready: RawFd) -> ! {
    let listening = |p| listen(p).unwrap_or_else(|e| die(&oserror(e, None)));
    let (plain, trans, dns_tcp) = (listening(port), listening(tcp), listening(dns));
    let path = Arc::new(path);
    let p = path.clone();
    if !spawn(SMALL_STACK, move || dns_udp(dns, p)) {
        std::process::exit(1);
    }
    let p = path.clone();
    if !spawn(SMALL_STACK, move || accepting(trans, SMALL_STACK, move |c| transparent(c, &p))) {
        std::process::exit(1);
    }
    let p = path.clone();
    if !spawn(SMALL_STACK, move || accepting(dns_tcp, DNS_STACK, move |c| dns_tcp_one(c, &p))) {
        std::process::exit(1);
    }
    unsafe {
        libc::write(ready, b"1".as_ptr().cast(), 1);
        libc::close(ready);
    }
    accepting(plain, SMALL_STACK, move |conn| {
        if let Ok(up) = gate(&path) {
            duplex(conn, up);
        }
    });
    std::process::exit(1)
}

// Returns: ``b`` as a number of at most ``max`` written in plain digits, else None.
fn digits(b: &[u8], max: u64) -> Option<u64> {
    if b.is_empty() || b.len() > 10 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(b).ok()?.parse().ok().filter(|&n| n <= max)
}

// Returns: Whether this binary takes argument list ``args`` itself (see the header).
pub fn takes(args: &[Vec<u8>]) -> bool {
    let mut a = args;
    if a.first().map(Vec::as_slice) == Some(b"--env-fd") {
        let Some(fd) = a.get(1).and_then(|f| digits(f, i32::MAX as u64)) else { return false };
        if unsafe { libc::fcntl(fd as i32, libc::F_GETFD) } < 0 {
            return false;
        }
        a = &a[2..];
    }
    a.len() >= 6 && a[4] == b"--" && a[..3].iter().all(|p| digits(p, 65535).is_some())
}

// The Python that reads the environment and starts the command, in place of main()'s end.
const READ_ENV: &str = "import importlib.util as u, os, sys\n\
s = u.spec_from_file_location('netjail_forward', sys.argv[1])\n\
m = u.module_from_spec(s)\n\
s.loader.exec_module(m)\n\
os.execve(sys.argv[3], sys.argv[3:], m._read_env(int(sys.argv[2])))\n";

// Becomes the Python's own reading of environment ``bytes`` (put back at descriptor ``fd``)
// and its start of ``command`` (see the header).
fn python_reads_env(script: &[u8], fd: i32, bytes: &[u8], command: &[Vec<u8>]) -> ! {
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
    for a in [PYTHON.as_bytes(), b"-I", b"-c", READ_ENV.as_bytes(), script, fd.to_string().as_bytes()]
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
    die(&oserror(last_errno(), None))
}

// Starts the relay, then becomes the command (main): ``args`` as ``takes`` accepted them.
pub fn run(script: &[u8], args: &[Vec<u8>]) -> ! {
    // No core dump from the relay or the command it becomes, soft and hard.
    let none = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
    unsafe {
        libc::setrlimit(libc::RLIMIT_CORE, &none);
    }
    let env = crate::pyenv::start();
    STDERR.store(env.has_stderr, Ordering::Relaxed);
    let (env_fd, a) = if args[0] == b"--env-fd" {
        (digits(&args[1], i32::MAX as u64).map(|n| n as i32), &args[2..])
    } else {
        (None, args)
    };
    let port = |i: usize| digits(&a[i], 65535).unwrap_or(0) as u16;
    let (plain, tcp, dns, path, command) = (port(0), port(1), port(2), a[3].clone(), &a[5..]);
    let mut fds = [0 as libc::c_int; 2];
    if unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC) } != 0 {
        die(&oserror(last_errno(), None));
    }
    let (r, w) = (fds[0], fds[1]);
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        die(&oserror(last_errno(), None));
    }
    if pid == 0 {
        unsafe {
            libc::close(r);
            if let Some(fd) = env_fd {
                libc::close(fd);
            }
            libc::setsid();
        }
        serve(plain, tcp, dns, path, w);
    }
    let mut one = [0u8; 1];
    unsafe {
        libc::close(w);
        while libc::read(r, one.as_mut_ptr().cast(), 1) < 0 && last_errno() == libc::EINTR {}
        libc::close(r);
    }
    let argv: Vec<S> = command.iter().map(|c| pystr::decode_surrogateescape(c)).collect();
    let Some(fd) = env_fd else {
        crate::process::die(&env, &crate::process::execv(&env, &argv[0], &argv));
    };
    // The environment, read to its end (_read_env).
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
            die(&oserror(e, None));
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
    let parsed = json::loads_bytes(if bytes.is_empty() { b"{}" } else { &bytes });
    let Ok(value) = parsed else { python_reads_env(script, fd, &bytes, command) };
    let mut pairs = Vec::new();
    if let Value::Obj(entries) = &value {
        for (k, v) in entries {
            if let Value::Str(v) = v {
                pairs.push((k.clone(), v.clone()));
            }
        }
    }
    if !matches!(&value, Value::Obj(e) if e.len() == pairs.len()) {
        env.stderr(b"netjail_forward: the environment given is not an object of strings\n");
        std::process::exit(1);
    }
    // os.execve's checks of the environment, in its order (after the command's own, which
    // process::execve makes first): each name, then its value, made bytes, then the name.
    if argv.first().is_some_and(|a| !a.is_empty()) {
        for (k, v) in &pairs {
            for text in [k, v] {
                let b = pystr::encode_surrogateescape(text).map_err(|(s, e)| {
                    encode_error("utf-8", text, s, e, "surrogates not allowed")
                });
                match b {
                    Err(e) => crate::process::die(&env, &e),
                    Ok(b) if b.contains(&0) => crate::process::die(
                        &env, &PyErr::new("ValueError", "embedded null byte")),
                    Ok(_) => {}
                }
            }
            if k.is_empty() || k[1..].contains(&('=' as u32)) {
                crate::process::die(&env, &PyErr::new("ValueError",
                                                      "illegal environment variable name"));
            }
        }
    }
    crate::process::die(&env, &crate::process::execve(&argv[0], &argv, &pairs))
}

#[cfg(test)]
mod tests {
    use super::glibc_aton;

    // glibc's answers, as Python's socket.inet_aton gave them on this machine.
    #[test]
    fn reads_addresses_as_glibc_does() {
        let cases: [(&str, Option<u32>); 31] = [
            ("0b1", None), ("1.2.3.4 junk", Some(0x01020304)), ("0x", None), ("0x.1", None),
            ("1.", None), (".1", None), ("4294967295", Some(0xffffffff)), ("4294967296", None),
            ("0xffffffff", Some(0xffffffff)), ("0x100000000", None), ("1.16777215", Some(0x01ffffff)),
            ("1.16777216", None), ("1.2.65535", Some(0x0102ffff)), ("1.2.65536", None),
            ("1.2.3.256", None), ("00000000000000000000001", Some(1)), ("1.2.3.4\n", Some(0x01020304)),
            ("1.2.3.4\x0b", Some(0x01020304)), ("1 2", Some(1)), ("+1", None), ("1.2.3.4.5", None),
            ("08", None), ("010", Some(8)), ("0X1A", Some(0x1a)), ("1..2", None),
            ("0x1.0x2.0x3.0x4", Some(0x01020304)), ("99999999999999999999", None),
            ("0xg", None), ("1.2.3.04", Some(0x01020304)), ("1.2.3.0x", None), ("", None),
        ];
        for (s, want) in cases {
            assert_eq!(glibc_aton(s.as_bytes()), want.map(u32::to_be_bytes), "{s:?}");
        }
        assert_eq!(glibc_aton(b"1.2.3.4\x85"), None);
    }
}
