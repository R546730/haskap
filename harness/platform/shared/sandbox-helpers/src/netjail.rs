// harness/platform/shared/sandbox-helpers/src/netjail.rs
// Purpose: The native form of harness/platform/linux/netjail.py (its header says what it makes): a
//   user and network namespace of this process's own (this user root only inside it),
//   loopback up and every address routed to it, the redirections of ports 80 and 443 (and 43
//   with --whois, and those --ports names) to the in-jail relay and of DNS to its resolver,
//   each made by ip and nft as the Python runs them (their failures said in its words), then
//   bubblewrap's command started in this process's place. Linux only. For an argument list it
//   does not take exactly as harness.runtime.jail writes it (the ports in plain digits),
//   entry.rs starts the Python instead.
// Used by: entry.rs, for `haskap-helper <dir>/netjail.py ARGS` with that script unchanged
//   (harness.runtime.jail.Forward.launcher with ``helper``).

use crate::pyenv::PyEnv;
use crate::pyerr::{last_errno, oserror, PyErr};
use crate::pystr::{self, S};

const IP: &str = "/usr/sbin/ip";
const NFT: &str = "/usr/sbin/nft";
const TOOLS_PATH: &str = "/usr/sbin:/usr/bin:/sbin:/bin";

// Returns: ``b`` as a number written in plain digits, else None.
fn digits(b: &[u8]) -> Option<u64> {
    if b.is_empty() || b.len() > 18 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(b).ok()?.parse().ok()
}

// What the arguments give: the relay's port, the resolver's, WHOIS too, the other ports, and
//   where bubblewrap's command starts.
struct Given {
    tcp: u64,
    dns: u64,
    whois: bool,
    extra: Vec<u64>,
    command_at: usize,
}

// Returns: What ``args`` give, when written as this binary takes them (see the header).
fn given(args: &[Vec<u8>]) -> Option<Given> {
    let (tcp, dns) = (digits(args.first()?)?, digits(args.get(1)?)?);
    let (mut at, mut whois, mut extra) = (2, false, Vec::new());
    while let Some(a) = args.get(at) {
        match a.as_slice() {
            b"--whois" => {
                whois = true;
                at += 1;
            }
            b"--ports" => {
                extra.clear();
                for p in args.get(at + 1)?.split(|&b| b == b',').filter(|p| !p.is_empty()) {
                    let p = digits(p)?;
                    if !(1..=65535).contains(&p) || p == 53 {
                        return None;
                    }
                    extra.push(p);
                }
                at += 2;
            }
            _ => break,
        }
    }
    (args.get(at).map(Vec::as_slice) == Some(b"--") && args.len() >= at + 2)
        .then_some(Given { tcp, dns, whois, extra, command_at: at + 1 })
}

// Returns: Whether this binary takes argument list ``args`` itself.
pub fn takes(args: &[Vec<u8>]) -> bool {
    given(args).is_some()
}

// Says ``why`` as the Python's _fail does, and ends with 125.
fn fail(env: &PyEnv, why: &str) -> ! {
    env.write_stderr(&pystr::s(&format!("haskap netjail: {why}\n")));
    std::process::exit(125)
}

// Returns: ``bytes`` as text mode reads them (UTF-8, "\r\n" and "\r" read as "\n").
fn text(env: &PyEnv, bytes: &[u8]) -> S {
    let decoded = pystr::decode_strict(bytes).unwrap_or_else(|| {
        crate::process::die(env, &PyErr::new("UnicodeDecodeError", "'utf-8' codec can't decode"))
    });
    let mut out = S::with_capacity(decoded.len());
    let mut i = 0;
    while i < decoded.len() {
        if decoded[i] == '\r' as u32 {
            out.push('\n' as u32);
            i += if decoded.get(i + 1) == Some(&('\n' as u32)) { 2 } else { 1 };
        } else {
            out.push(decoded[i]);
            i += 1;
        }
    }
    out
}

// Runs ``argv`` (given ``stdin``, else this process's own) as the Python's _run does: with PATH
//   its only variable, its output read; one that fails ends this with what it said (_fail).
fn run(env: &PyEnv, argv: &[&str], stdin: Option<&str>) {
    let args: Vec<S> = argv.iter().map(|a| pystr::s(a)).collect();
    let with = [(pystr::s("PATH"), pystr::s(TOOLS_PATH))];
    let (code, out, err) = crate::process::run_child(env, &args, Some(&with),
                                                     stdin.map(str::as_bytes), true)
        .unwrap_or_else(|e| crate::process::die(env, &e));
    if code == 0 {
        return;
    }
    let (out, err) = (text(env, &out), text(env, &err));
    let said = pystr::strip(if err.is_empty() { &out } else { &err });
    let mut why = pystr::s(&format!("{} failed: ", argv[..argv.len().min(3)].join(" ")));
    why.extend_from_slice(&said[..said.len().min(300)]);
    pystr::push(&mut why, "\n");
    let mut line = pystr::s("haskap netjail: ");
    line.extend_from_slice(&why);
    env.write_stderr(&line);
    std::process::exit(125)
}

// Writes ``text`` to ``path`` as open(path, "w") and its close do. Errors: ends as the Python
//   does on its OSError.
fn write_file(env: &PyEnv, path: &str, text: &str) {
    let c = std::ffi::CString::new(path).unwrap_or_default();
    let fd = unsafe {
        libc::open(c.as_ptr(), libc::O_WRONLY | libc::O_CREAT | libc::O_TRUNC | libc::O_CLOEXEC, 0o666)
    };
    if fd < 0 {
        crate::process::die(env, &oserror(last_errno(), Some(&format!("'{path}'"))));
    }
    let n = unsafe { libc::write(fd, text.as_ptr().cast(), text.len()) };
    let e = last_errno();
    unsafe {
        libc::close(fd);
    }
    if n < 0 {
        crate::process::die(env, &oserror(e, None));
    }
}

// Makes the namespace and its redirections, then becomes bubblewrap's command (main):
//   ``args`` as ``takes`` accepted them.
pub fn run_netjail(args: &[Vec<u8>]) -> ! {
    let env = crate::pyenv::start();
    let Some(g) = given(args) else { std::process::exit(125) };
    for tool in [IP, NFT] {
        let c = std::ffi::CString::new(tool).unwrap_or_default();
        if unsafe { libc::access(c.as_ptr(), libc::X_OK) } != 0 {
            fail(&env, &format!("{tool} is not installed here"));
        }
    }
    let (uid, gid) = unsafe { (libc::getuid(), libc::getgid()) };
    if unsafe { libc::unshare(libc::CLONE_NEWUSER | libc::CLONE_NEWNET) } != 0 {
        let e = oserror(last_errno(), None);
        fail(&env, &format!("a user and network namespace of its own could not be made ({})",
                            e.message));
    }
    write_file(&env, "/proc/self/setgroups", "deny");
    write_file(&env, "/proc/self/uid_map", &format!("0 {uid} 1"));
    write_file(&env, "/proc/self/gid_map", &format!("0 {gid} 1"));
    run(&env, &[IP, "link", "set", "lo", "up"], None);
    run(&env, &[IP, "route", "add", "default", "dev", "lo", "src", "127.0.0.1"], None);
    let mut ports: Vec<u64> = vec![80, 443];
    if g.whois {
        ports.push(43);
    }
    ports.extend(&g.extra);
    ports.sort_unstable();
    ports.dedup();
    let ports: Vec<String> = ports.iter().map(u64::to_string).collect();
    let rules = format!(
        "table ip haskap {{\n chain out {{\n  type nat hook output priority -100;\n  ip daddr != \
         127.0.0.0/8 tcp dport {{ {} }} redirect to :{tcp};\n  udp dport 53 redirect to :{dns};\n  \
         tcp dport 53 redirect to :{dns};\n }}\n chain refuse {{\n  type filter hook output \
         priority 0;\n  ip daddr != 127.0.0.0/8 meta l4proto tcp reject with tcp reset;\n  ip \
         daddr != 127.0.0.0/8 reject;\n }}\n}}\n", ports.join(", "), tcp = g.tcp, dns = g.dns);
    run(&env, &[NFT, "-f", "-"], Some(&rules));
    let command: Vec<S> = args[g.command_at..].iter().map(|c| pystr::decode_surrogateescape(c)).collect();
    crate::process::die(&env, &crate::process::execv(&env, &command[0], &command))
}

#[cfg(test)]
mod tests {
    use super::given;

    // The arguments taken, and those left to the Python.
    #[test]
    fn takes_what_the_jail_writes() {
        let a = |s: &[&str]| s.iter().map(|x| x.as_bytes().to_vec()).collect::<Vec<_>>();
        assert!(given(&a(&["18443", "18053", "--", "bwrap"])).is_some());
        assert!(given(&a(&["18443", "18053", "--whois", "--ports", "25,587", "--", "b"])).is_some());
        assert!(given(&a(&["18443", "18053", "--ports", "53", "--", "b"])).is_none());
        assert!(given(&a(&["+1", "18053", "--", "b"])).is_none());
        assert!(given(&a(&["18443", "18053", "--"])).is_none());
        assert!(given(&a(&["18443", "18053", "--ports"])).is_none());
    }
}
