// harness/platform/shared/sandbox-helpers/src/relay.rs
// Purpose: What the native relays share, each as its Python twin does it with the socket module:
//   a socket closed when its last holder drops it (recv, sendall, shutdown, settimeout),
//   loopback and Unix listeners and connections (close-on-exec, SO_REUSEADDR where Python sets
//   it), a thread started as threading.Thread starts one (its failure the RuntimeError Python
//   raises), the last line of a thread's uncaught exception on stderr, and two sockets joined
//   both ways until either ends (_pipe). Linux only, with the relays.
// Used by: netjail_forward.rs, preview_bridge.rs, target_forward.rs, claude_forward.rs,
//   way_out_relay.rs.

use crate::pyerr::{last_errno, PyErr};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

// A connection's threads need little stack.
pub const SMALL_STACK: usize = 64 << 10;
// Whether sys.stderr existed at start (else a thread's traceback goes nowhere).
static STDERR: AtomicBool = AtomicBool::new(false);

// One socket, closed when its last holder drops it.
pub struct Sock(OwnedFd);

impl Sock {
    pub fn fd(&self) -> RawFd {
        self.0.as_raw_fd()
    }

    // Returns: socket.recv into ``buf`` with ``flags`` (retried on EINTR). Errors: the errno.
    pub fn recv(&self, buf: &mut [u8], flags: libc::c_int) -> Result<usize, i32> {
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
    pub fn recv_vec(&self, max: usize) -> Result<Vec<u8>, i32> {
        let mut buf = vec![0u8; max];
        let n = self.recv(&mut buf, 0)?;
        buf.truncate(n);
        Ok(buf)
    }

    // Sends all of ``data`` (socket.sendall). Errors: the errno.
    pub fn sendall(&self, mut data: &[u8]) -> Result<(), i32> {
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

    // Bounds each later receive and send by ``secs`` seconds (0: no bound), as Python's
    // settimeout bounds them.
    pub fn set_timeout(&self, secs: u64) {
        let tv = libc::timeval { tv_sec: secs as _, tv_usec: 0 };
        for opt in [libc::SO_RCVTIMEO, libc::SO_SNDTIMEO] {
            unsafe {
                libc::setsockopt(self.fd(), libc::SOL_SOCKET, opt, (&tv as *const libc::timeval).cast(),
                                 std::mem::size_of::<libc::timeval>() as libc::socklen_t);
            }
        }
    }

    // socket.shutdown(SHUT_RDWR), its failure ignored.
    pub fn shutdown(&self) {
        unsafe {
            libc::shutdown(self.fd(), libc::SHUT_RDWR);
        }
    }
}

// Returns: A new socket of ``domain`` and ``kind`` (close-on-exec, as Python's are).
pub fn socket(domain: libc::c_int, kind: libc::c_int) -> Result<Sock, i32> {
    let fd = unsafe { libc::socket(domain, kind | libc::SOCK_CLOEXEC, 0) };
    if fd < 0 {
        return Err(last_errno());
    }
    // SAFETY: ``fd`` was just made and is owned by nothing else.
    Ok(Sock(unsafe { OwnedFd::from_raw_fd(fd) }))
}

// Calls ``f`` with loopback ``port``'s address (::1 when ``v6``, else 127.0.0.1) and its length.
fn with_loopback<T>(v6: bool, port: u16, f: impl FnOnce(*const libc::sockaddr, libc::socklen_t) -> T) -> T {
    with_address(if v6 { None } else { Some([127, 0, 0, 1]) }, port, f)
}

// Calls ``f`` with the address of IPv4 ``ip``:``port`` (None: [::1]:``port``) and its length.
fn with_address<T>(ip: Option<[u8; 4]>, port: u16,
                   f: impl FnOnce(*const libc::sockaddr, libc::socklen_t) -> T) -> T {
    if let Some(ip) = ip {
        let mut a: libc::sockaddr_in = unsafe { std::mem::zeroed() };
        a.sin_family = libc::AF_INET as libc::sa_family_t;
        a.sin_port = port.to_be();
        a.sin_addr.s_addr = u32::from_be_bytes(ip).to_be();
        f((&a as *const libc::sockaddr_in).cast(), std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t)
    } else {
        let mut a: libc::sockaddr_in6 = unsafe { std::mem::zeroed() };
        a.sin6_family = libc::AF_INET6 as libc::sa_family_t;
        a.sin6_port = port.to_be();
        a.sin6_addr.s6_addr[15] = 1;
        f((&a as *const libc::sockaddr_in6).cast(), std::mem::size_of::<libc::sockaddr_in6>() as libc::socklen_t)
    }
}

// Returns: ``s`` bound to loopback ``port`` (::1 when ``v6``). Errors: the errno.
pub fn bind(s: &Sock, v6: bool, port: u16) -> Result<(), i32> {
    let r = with_loopback(v6, port, |a, len| unsafe { libc::bind(s.fd(), a, len) });
    if r == 0 { Ok(()) } else { Err(last_errno()) }
}

// Returns: The Unix socket address of ``path`` and its length (as Python's: a path longer than
//   sun_path refused).
fn unix_addr(path: &[u8]) -> Result<(libc::sockaddr_un, libc::socklen_t), i32> {
    let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    if path.len() > addr.sun_path.len() {
        return Err(libc::ENAMETOOLONG);
    }
    addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
    for (i, b) in path.iter().enumerate() {
        addr.sun_path[i] = *b as libc::c_char;
    }
    Ok((addr, (std::mem::size_of::<libc::sa_family_t>() + path.len()) as libc::socklen_t))
}

// Returns: A connection to the Unix socket at ``path``. Errors: the errno.
pub fn unix_connect(path: &[u8]) -> Result<Sock, i32> {
    let (addr, len) = unix_addr(path)?;
    let s = socket(libc::AF_UNIX, libc::SOCK_STREAM)?;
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

// Returns: A Unix socket bound at ``path``, not yet listening. Errors: the errno.
pub fn unix_bind(path: &[u8]) -> Result<Sock, i32> {
    let (addr, len) = unix_addr(path)?;
    let s = socket(libc::AF_UNIX, libc::SOCK_STREAM)?;
    if unsafe { libc::bind(s.fd(), (&addr as *const libc::sockaddr_un).cast(), len) } != 0 {
        return Err(last_errno());
    }
    Ok(s)
}

// Makes ``s`` listen, with a backlog of ``backlog``. Errors: the errno.
pub fn listen_on(s: &Sock, backlog: i32) -> Result<(), i32> {
    if unsafe { libc::listen(s.fd(), backlog) } != 0 {
        return Err(last_errno());
    }
    Ok(())
}

// Returns: A connection to loopback ``port`` (::1 when ``v6``) made within ``timeout`` seconds,
//   then blocking (socket.create_connection(..., timeout) then settimeout(None)). Errors: the
//   errno (ETIMEDOUT for a wait that ran out).
pub fn tcp_connect(v6: bool, port: u16, timeout: u64) -> Result<Sock, i32> {
    connect_to(if v6 { None } else { Some([127, 0, 0, 1]) }, port, timeout)
}

// Returns: A connection to IPv4 ``ip``:``port`` (None: [::1]:``port``) made within ``timeout``
//   seconds, then blocking (tcp_connect's, at any address). Errors: the errno.
pub fn connect_to(ip: Option<[u8; 4]>, port: u16, timeout: u64) -> Result<Sock, i32> {
    let s = socket(if ip.is_none() { libc::AF_INET6 } else { libc::AF_INET },
                   libc::SOCK_STREAM | libc::SOCK_NONBLOCK)?;
    let r = with_address(ip, port, |a, len| unsafe { libc::connect(s.fd(), a, len) });
    if r != 0 {
        let e = last_errno();
        if e != libc::EINPROGRESS && e != libc::EINTR {
            return Err(e);
        }
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(timeout);
        loop {
            let left = deadline.saturating_duration_since(std::time::Instant::now());
            let mut p = libc::pollfd { fd: s.fd(), events: libc::POLLOUT, revents: 0 };
            let n = unsafe { libc::poll(&mut p, 1, left.as_millis().min(i32::MAX as u128) as i32) };
            if n < 0 && last_errno() == libc::EINTR {
                continue;
            }
            if n <= 0 {
                return Err(if n == 0 { libc::ETIMEDOUT } else { last_errno() });
            }
            break;
        }
        let mut err: libc::c_int = 0;
        let mut l = std::mem::size_of::<libc::c_int>() as libc::socklen_t;
        unsafe {
            libc::getsockopt(s.fd(), libc::SOL_SOCKET, libc::SO_ERROR, (&mut err as *mut libc::c_int).cast(), &mut l);
        }
        if err != 0 {
            return Err(err);
        }
    }
    unsafe {
        let fl = libc::fcntl(s.fd(), libc::F_GETFL);
        libc::fcntl(s.fd(), libc::F_SETFL, fl & !libc::O_NONBLOCK);
    }
    Ok(s)
}

// Returns: A socket listening on loopback ``port`` (::1 when ``v6``; SO_REUSEADDR, a backlog of
//   ``backlog``). Errors: the errno.
pub fn listen(v6: bool, port: u16, backlog: i32) -> Result<Sock, i32> {
    let s = socket(if v6 { libc::AF_INET6 } else { libc::AF_INET }, libc::SOCK_STREAM)?;
    let one: libc::c_int = 1;
    unsafe {
        libc::setsockopt(s.fd(), libc::SOL_SOCKET, libc::SO_REUSEADDR,
                         (&one as *const libc::c_int).cast(),
                         std::mem::size_of::<libc::c_int>() as libc::socklen_t);
    }
    bind(&s, v6, port)?;
    listen_on(&s, backlog)?;
    Ok(s)
}

// Returns: The next connection to ``srv`` (retried on EINTR). Errors: the errno.
pub fn accept(srv: &Sock) -> Result<Sock, i32> {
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

// Says whether sys.stderr existed at the Python's start (else a thread's traceback goes
// nowhere).
pub fn set_stderr(has: bool) {
    STDERR.store(has, Ordering::Relaxed);
}

// Writes the last line of the traceback a thread of the Python dies with, for ``e``.
pub fn uncaught(e: &PyErr) {
    if STDERR.load(Ordering::Relaxed) {
        crate::pyenv::write_all(2, format!("{}\n", e.traceback_line()).as_bytes());
    }
}

// Returns: Whether ``f`` was started on a thread of ``stack`` bytes; when it could not be, the
//   RuntimeError Python raises is written (and ``f``, with what it holds, dropped).
pub fn spawn(stack: usize, f: impl FnOnce() + Send + 'static) -> bool {
    if std::thread::Builder::new().stack_size(stack).spawn(f).is_ok() {
        return true;
    }
    uncaught(&PyErr::new("RuntimeError", "can't start new thread"));
    false
}

// Returns: Where ``needle`` first is in ``hay``.
pub fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

// Returns: bytes.partition(``sep``)'s first and last parts.
pub fn partition<'a>(data: &'a [u8], sep: &[u8]) -> (&'a [u8], &'a [u8]) {
    match find(data, sep) {
        Some(i) => (&data[..i], &data[i + sep.len()..]),
        None => (data, &[]),
    }
}

// Carries ``a`` to ``b`` until either ends, then shuts both down (_pipe). Its buffer's memory
// is used only as far as data has filled it (an idle connection holds next to none).
pub fn pipe(a: &Sock, b: &Sock) {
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
pub fn duplex(conn: Sock, up: Sock) {
    let (conn, up) = (Arc::new(conn), Arc::new(up));
    let (c, u) = (conn.clone(), up.clone());
    if spawn(SMALL_STACK, move || pipe(&c, &u)) {
        pipe(&up, &conn);
    }
}
