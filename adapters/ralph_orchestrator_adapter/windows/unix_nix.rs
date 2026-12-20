// adapters/ralph_orchestrator_adapter/windows/unix_nix.rs
// Purpose: Haskap's Windows stand-in for the part of the nix crate (0.29) that Ralph
//   Orchestrator's own crates call (crate haskap_unix_nix, given to them as `nix` by
//   unix_rustc.rs: the real nix compiles to nothing on Windows). Each call does on Windows what
//   it does on Unix:
//   * fcntl::Flock: an advisory whole-file lock (flock), as Windows' LockFileEx lock of one byte
//     far past any file's end, so the file itself stays readable and writable to others, as
//     flock leaves it; shared or exclusive, waiting or not (EWOULDBLOCK);
//   * sys::signal::kill / killpg: a signal to a process, or to a process group (a negative pid):
//     the group's processes are its leader's process tree. A process that asked for the signal
//     (unix_tokio.rs signal(), a named event per process and signal) is told; any other is
//     ended, as the signal's default action ends it (SIGKILL always ends it), its exit status
//     carrying the signal (std's ExitStatusExt::signal, unix_std.rs). Signal 0 (None) asks
//     whether it is there (ESRCH when not, EPERM when it may not be touched);
//   * unistd: Pid, getpid, getpgrp, setpgid (this process's group: its own once it leads one,
//     passed on to its children in HASKAP_UNIX_PGID, the way a group is inherited), tcgetpgrp
//     (ENOTTY: a Windows console has no foreground process group);
//   * errno::Errno with Linux's numbers and nix's own text.
// Used by: adapters/ralph_orchestrator_adapter/manifest.yaml (install.builds, windows-x64);
//   unix_rustc.rs; tests/platform/windows/test_ralph_orchestrator_windows.py.

#![allow(clippy::all)]
#![allow(non_camel_case_types, dead_code)]

pub use std::os::raw::c_int;

// nix's Result: Errno as its error.
pub type Result<T> = std::result::Result<T, errno::Errno>;
pub type Error = errno::Errno;

pub mod errno {
    use std::fmt;

    // Unix's error numbers (Linux's), as nix names them.
    #[derive(Clone, Copy, Debug, Eq, PartialEq, Hash)]
    #[repr(i32)]
    pub enum Errno {
        UnknownErrno = 0,
        EPERM = 1,
        ENOENT = 2,
        ESRCH = 3,
        EINTR = 4,
        EIO = 5,
        EBADF = 9,
        ECHILD = 10,
        EAGAIN = 11,
        ENOMEM = 12,
        EACCES = 13,
        EEXIST = 17,
        ENOTDIR = 20,
        EINVAL = 22,
        ENOTTY = 25,
        ETXTBSY = 26,
        ENOSYS = 38,
        ENOTSUP = 95,
    }

    impl Errno {
        // EWOULDBLOCK is EAGAIN, as on Linux.
        pub const EWOULDBLOCK: Errno = Errno::EAGAIN;
        // EOPNOTSUPP is ENOTSUP, as on Linux.
        pub const EOPNOTSUPP: Errno = Errno::ENOTSUP;

        // Returns: The Errno of number ``n`` (UnknownErrno for one not listed).
        pub fn from_raw(n: i32) -> Errno {
            use Errno::*;
            for e in [EPERM, ENOENT, ESRCH, EINTR, EIO, EBADF, ECHILD, EAGAIN, ENOMEM, EACCES,
                      EEXIST, ENOTDIR, EINVAL, ENOTTY, ETXTBSY, ENOSYS, ENOTSUP] {
                if e as i32 == n {
                    return e;
                }
            }
            UnknownErrno
        }

        // Returns: The Errno a Windows error ``e`` stands for.
        pub fn from_io(e: &std::io::Error) -> Errno {
            match e.raw_os_error() {
                Some(5) => Errno::EACCES,
                Some(2) | Some(3) => Errno::ENOENT,
                Some(6) => Errno::EBADF,
                Some(33) | Some(158) => Errno::EAGAIN,
                Some(87) => Errno::EINVAL,
                _ => Errno::EIO,
            }
        }

        // Returns: The last error (none is kept on Windows: UnknownErrno).
        pub fn last() -> Errno {
            Errno::UnknownErrno
        }

        // Returns: Its number.
        pub fn as_raw(self) -> i32 {
            self as i32
        }

        // Returns: What it means, as libc words it.
        pub fn desc(self) -> &'static str {
            use Errno::*;
            match self {
                UnknownErrno => "Unknown errno",
                EPERM => "Operation not permitted",
                ENOENT => "No such file or directory",
                ESRCH => "No such process",
                EINTR => "Interrupted system call",
                EIO => "I/O error",
                EBADF => "Bad file number",
                ECHILD => "No child processes",
                EAGAIN => "Try again",
                ENOMEM => "Out of memory",
                EACCES => "Permission denied",
                EEXIST => "File exists",
                ENOTDIR => "Not a directory",
                EINVAL => "Invalid argument",
                ENOTTY => "Not a typewriter",
                ETXTBSY => "Text file busy",
                ENOSYS => "Function not implemented",
                ENOTSUP => "Operation not supported on transport endpoint",
            }
        }
    }

    impl fmt::Display for Errno {
        // Writes "EPERM: Operation not permitted", as nix does.
        fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            write!(f, "{:?}: {}", self, self.desc())
        }
    }

    impl std::error::Error for Errno {}

    impl From<Errno> for std::io::Error {
        // Returns: An io::Error with its kind and text.
        fn from(e: Errno) -> std::io::Error {
            let kind = match e {
                Errno::EPERM | Errno::EACCES => std::io::ErrorKind::PermissionDenied,
                Errno::ENOENT | Errno::ESRCH => std::io::ErrorKind::NotFound,
                Errno::EAGAIN => std::io::ErrorKind::WouldBlock,
                Errno::EINTR => std::io::ErrorKind::Interrupted,
                Errno::EINVAL => std::io::ErrorKind::InvalidInput,
                Errno::ENOSYS | Errno::ENOTSUP => std::io::ErrorKind::Unsupported,
                _ => std::io::ErrorKind::Other,
            };
            std::io::Error::new(kind, e)
        }
    }
}

pub mod unistd {
    use super::errno::Errno;
    use std::fmt;

    // A process (or, negative, a process group) id.
    #[derive(Clone, Copy, Debug, Eq, PartialEq, Hash, Ord, PartialOrd)]
    pub struct Pid(i32);

    impl Pid {
        // Returns: The Pid of number ``pid``.
        pub const fn from_raw(pid: i32) -> Pid {
            Pid(pid)
        }
        // Returns: Its number.
        pub const fn as_raw(self) -> i32 {
            self.0
        }
        // Returns: This process's Pid.
        pub fn this() -> Pid {
            getpid()
        }
        // Returns: This process's parent's Pid (0 when it is not known).
        pub fn parent() -> Pid {
            getppid()
        }
    }

    impl fmt::Display for Pid {
        // Writes its number.
        fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            fmt::Display::fmt(&self.0, f)
        }
    }

    impl From<Pid> for i32 {
        // Returns: Its number.
        fn from(p: Pid) -> i32 {
            p.0
        }
    }

    // The variable a process group's id is passed on to its children in.
    pub const PGID_VAR: &str = "HASKAP_UNIX_PGID";

    // Returns: This process's id.
    pub fn getpid() -> Pid {
        Pid(haskap_unix_std::__haskap::this_pid() as i32)
    }

    // Returns: This process's parent's id, 0 when it is not known.
    pub fn getppid() -> Pid {
        let me = haskap_unix_std::__haskap::this_pid();
        haskap_unix_std::__haskap::processes()
            .into_iter()
            .find(|&(pid, _)| pid == me)
            .map_or(Pid(0), |(_, ppid)| Pid(ppid as i32))
    }

    // Returns: This process's group: the one it leads or was started in (HASKAP_UNIX_PGID,
    //   when that group's leader is still running), else its own (a process started from
    //   outside any group leads its own, as a shell's job does).
    pub fn getpgrp() -> Pid {
        if let Some(pgid) = std::env::var(PGID_VAR).ok().and_then(|v| v.parse::<i32>().ok()) {
            if pgid > 0
                && (pgid as u32 == haskap_unix_std::__haskap::this_pid()
                    || haskap_unix_std::__haskap::alive(pgid as u32).is_ok())
            {
                return Pid(pgid);
            }
        }
        getpid()
    }

    // Makes process ``pid`` (0: this one) a member of group ``pgid`` (0: its own): only this
    //   process's own group can be set here, which its children then start in.
    // Errors: EPERM for another process.
    pub fn setpgid(pid: Pid, pgid: Pid) -> super::Result<()> {
        let me = getpid();
        if pid.0 != 0 && pid != me {
            return Err(Errno::EPERM);
        }
        let group = if pgid.0 == 0 { me } else { pgid };
        // (Ralph's crates are built with the 2024 edition's rules, this one with 2021's: the
        // variable is set before its tokio runtime starts other threads, as Ralph's main does.)
        unsafe { std::env::set_var(PGID_VAR, group.0.to_string()) };
        Ok(())
    }

    // Returns: The terminal's foreground process group.
    // Errors: ENOTTY: a Windows console has no foreground process group.
    pub fn tcgetpgrp<F>(_fd: F) -> super::Result<Pid> {
        Err(Errno::ENOTTY)
    }
}

pub mod sys {
    pub mod signal {
        use crate::errno::Errno;
        use crate::unistd::Pid;
        use haskap_unix_std::__haskap as w;
        use std::fmt;

        // Unix's signals, with Linux's numbers.
        #[derive(Clone, Copy, Debug, Eq, PartialEq, Hash, Ord, PartialOrd)]
        #[repr(i32)]
        pub enum Signal {
            SIGHUP = 1,
            SIGINT = 2,
            SIGQUIT = 3,
            SIGILL = 4,
            SIGTRAP = 5,
            SIGABRT = 6,
            SIGBUS = 7,
            SIGFPE = 8,
            SIGKILL = 9,
            SIGUSR1 = 10,
            SIGSEGV = 11,
            SIGUSR2 = 12,
            SIGPIPE = 13,
            SIGALRM = 14,
            SIGTERM = 15,
            SIGSTKFLT = 16,
            SIGCHLD = 17,
            SIGCONT = 18,
            SIGSTOP = 19,
            SIGTSTP = 20,
            SIGTTIN = 21,
            SIGTTOU = 22,
            SIGURG = 23,
            SIGXCPU = 24,
            SIGXFSZ = 25,
            SIGVTALRM = 26,
            SIGPROF = 27,
            SIGWINCH = 28,
            SIGIO = 29,
            SIGPWR = 30,
            SIGSYS = 31,
        }

        pub use Signal::*;

        // Every signal, in number order.
        const ALL: [Signal; 31] = [
            SIGHUP, SIGINT, SIGQUIT, SIGILL, SIGTRAP, SIGABRT, SIGBUS, SIGFPE, SIGKILL, SIGUSR1,
            SIGSEGV, SIGUSR2, SIGPIPE, SIGALRM, SIGTERM, SIGSTKFLT, SIGCHLD, SIGCONT, SIGSTOP,
            SIGTSTP, SIGTTIN, SIGTTOU, SIGURG, SIGXCPU, SIGXFSZ, SIGVTALRM, SIGPROF, SIGWINCH,
            SIGIO, SIGPWR, SIGSYS,
        ];

        impl Signal {
            // Returns: Its name ("SIGTERM").
            pub const fn as_str(self) -> &'static str {
                match self {
                    SIGHUP => "SIGHUP", SIGINT => "SIGINT", SIGQUIT => "SIGQUIT",
                    SIGILL => "SIGILL", SIGTRAP => "SIGTRAP", SIGABRT => "SIGABRT",
                    SIGBUS => "SIGBUS", SIGFPE => "SIGFPE", SIGKILL => "SIGKILL",
                    SIGUSR1 => "SIGUSR1", SIGSEGV => "SIGSEGV", SIGUSR2 => "SIGUSR2",
                    SIGPIPE => "SIGPIPE", SIGALRM => "SIGALRM", SIGTERM => "SIGTERM",
                    SIGSTKFLT => "SIGSTKFLT", SIGCHLD => "SIGCHLD", SIGCONT => "SIGCONT",
                    SIGSTOP => "SIGSTOP", SIGTSTP => "SIGTSTP", SIGTTIN => "SIGTTIN",
                    SIGTTOU => "SIGTTOU", SIGURG => "SIGURG", SIGXCPU => "SIGXCPU",
                    SIGXFSZ => "SIGXFSZ", SIGVTALRM => "SIGVTALRM", SIGPROF => "SIGPROF",
                    SIGWINCH => "SIGWINCH", SIGIO => "SIGIO", SIGPWR => "SIGPWR",
                    SIGSYS => "SIGSYS",
                }
            }

            // Returns: Every signal.
            pub fn iterator() -> impl Iterator<Item = Signal> {
                ALL.into_iter()
            }

            // Returns: Whether its default action leaves the process running (Unix's ignored
            //   and stop/continue signals: a Windows process cannot be stopped from outside
            //   here, so a stop is not done either).
            fn harmless(self) -> bool {
                matches!(self, SIGCHLD | SIGCONT | SIGURG | SIGWINCH | SIGSTOP | SIGTSTP
                               | SIGTTIN | SIGTTOU)
            }
        }

        impl fmt::Display for Signal {
            // Writes its name.
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(self.as_str())
            }
        }

        impl TryFrom<i32> for Signal {
            type Error = Errno;
            // Returns: The signal of number ``n``.
            // Errors: EINVAL for none.
            fn try_from(n: i32) -> Result<Signal, Errno> {
                ALL.into_iter().find(|s| *s as i32 == n).ok_or(Errno::EINVAL)
            }
        }

        impl std::str::FromStr for Signal {
            type Err = Errno;
            // Returns: The signal named ``s`` ("SIGTERM").
            // Errors: EINVAL for none.
            fn from_str(s: &str) -> Result<Signal, Errno> {
                ALL.into_iter().find(|x| x.as_str() == s).ok_or(Errno::EINVAL)
            }
        }

        impl From<Signal> for i32 {
            // Returns: Its number.
            fn from(s: Signal) -> i32 {
                s as i32
            }
        }

        // Sends ``signal`` to one process: tells it when it asked for the signal, else does
        //   the signal's default action (ends it, unless the signal is a harmless one).
        // Errors: ESRCH when it is not there, EPERM when it may not be touched.
        fn signal_one(pid: u32, signal: Signal) -> crate::Result<()> {
            if signal != SIGKILL && w::deliver(pid, signal as i32) {
                return Ok(());
            }
            if signal.harmless() {
                return w::alive(pid).map_err(Errno::from_raw);
            }
            match w::open(pid, 0x1) {
                w::Opened::Open(p) => {
                    if !p.running() {
                        return Err(Errno::ESRCH);
                    }
                    p.terminate(signal as i32).map_err(|_| Errno::EPERM)
                }
                w::Opened::Denied => Err(Errno::EPERM),
                w::Opened::Gone => Err(Errno::ESRCH),
            }
        }

        // Sends ``signal`` (None: only asks whether it is there) to process ``pid``, or, for
        //   a negative pid, to every process of group -pid (its leader's tree; this program's
        //   own group for -0 is refused as Unix's -1 "every process" is: EINVAL).
        // Errors: ESRCH when nothing was there, EPERM when nothing could be signalled.
        pub fn kill<T: Into<Option<Signal>>>(pid: Pid, signal: T) -> crate::Result<()> {
            let signal = signal.into();
            let raw = pid.as_raw();
            if raw < -1 {
                return killpg(Pid::from_raw(-raw), signal);
            }
            if raw <= 0 {
                return if raw == 0 {
                    killpg(crate::unistd::getpgrp(), signal)
                } else {
                    Err(Errno::EINVAL)
                };
            }
            match signal {
                None => w::alive(raw as u32).map_err(Errno::from_raw),
                Some(s) => signal_one(raw as u32, s),
            }
        }

        // Sends ``signal`` to every process of group ``pgrp``: its leader's process tree,
        //   the leader last (so that a leader that asked for the signal, this program among
        //   them, learns of it once its group has been told). SIGKILL is repeated until no
        //   process is left of the tree, so a process started meanwhile is ended too.
        // Errors: ESRCH when the group has no process, EPERM when none could be signalled.
        pub fn killpg<T: Into<Option<Signal>>>(pgrp: Pid, signal: T) -> crate::Result<()> {
            let signal = signal.into();
            let root = pgrp.as_raw();
            if root <= 0 {
                return Err(Errno::EINVAL);
            }
            let root = root as u32;
            let me = w::this_pid();
            let mut tree = w::tree(root);
            if tree.len() == 1 && w::alive(root) == Err(3) {
                return Err(Errno::ESRCH);
            }
            let Some(signal) = signal else {
                return w::alive(root).map_err(Errno::from_raw);
            };
            let mut any = false;
            for _round in 0..20 {
                tree.retain(|&p| p != root);
                // This process last of all: ending it ends the sending too.
                tree.sort_by_key(|&p| p == me);
                for &p in &tree {
                    any |= signal_one(p, signal).is_ok();
                }
                if signal != SIGKILL {
                    break;
                }
                tree = w::tree(root);
                tree.retain(|&p| p != root && w::alive(p).is_ok());
                if tree.is_empty() {
                    break;
                }
            }
            any |= signal_one(root, signal).is_ok();
            if any { Ok(()) } else { Err(Errno::EPERM) }
        }

        // Sends ``signal`` to this process.
        // Errors: As kill.
        pub fn raise(signal: Signal) -> crate::Result<()> {
            signal_one(w::this_pid(), signal)
        }
    }
}

pub mod fcntl {
    use crate::errno::Errno;
    use std::ffi::c_void;
    use std::fs::File;
    use std::ops::{Deref, DerefMut};
    use std::os::windows::io::{AsHandle, AsRawHandle, BorrowedHandle, OwnedHandle};

    // What a Flock asks for: shared or exclusive, waiting or not, or to let go.
    #[derive(Clone, Copy, Debug, Eq, PartialEq, Hash)]
    pub enum FlockArg {
        LockShared,
        LockExclusive,
        Unlock,
        LockSharedNonblock,
        LockExclusiveNonblock,
        UnlockNonblock,
    }

    // Something a Flock can lock: anything with a file handle.
    pub trait Flockable: AsHandle {}
    impl Flockable for File {}
    impl Flockable for OwnedHandle {}

    #[repr(C)]
    struct OVERLAPPED {
        internal: usize,
        internal_high: usize,
        offset: u32,
        offset_high: u32,
        event: *mut c_void,
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn LockFileEx(h: *mut c_void, flags: u32, reserved: u32, low: u32, high: u32,
                      ov: *mut OVERLAPPED) -> i32;
        fn UnlockFileEx(h: *mut c_void, reserved: u32, low: u32, high: u32,
                        ov: *mut OVERLAPPED) -> i32;
    }

    const LOCKFILE_FAIL_IMMEDIATELY: u32 = 0x1;
    const LOCKFILE_EXCLUSIVE_LOCK: u32 = 0x2;
    // Where the lock is: one byte at 2^62, far past the end of any file, so the lock holds
    //   nothing of the file itself from other handles (flock is advisory).
    const LOCK_OFFSET_HIGH: u32 = 0x4000_0000;

    // Returns: An OVERLAPPED naming the lock's byte.
    fn at_lock() -> OVERLAPPED {
        OVERLAPPED { internal: 0, internal_high: 0, offset: 0, offset_high: LOCK_OFFSET_HIGH,
                     event: std::ptr::null_mut() }
    }

    // Locks ``h`` as ``arg`` asks (Unlock and UnlockNonblock let go).
    // Errors: EWOULDBLOCK when a lock that does not wait is held elsewhere; another Errno for
    //   Windows' other errors.
    fn apply(h: BorrowedHandle<'_>, arg: FlockArg) -> crate::Result<()> {
        let raw = h.as_raw_handle() as *mut c_void;
        let mut ov = at_lock();
        let flags = match arg {
            FlockArg::LockShared => 0,
            FlockArg::LockExclusive => LOCKFILE_EXCLUSIVE_LOCK,
            FlockArg::LockSharedNonblock => LOCKFILE_FAIL_IMMEDIATELY,
            FlockArg::LockExclusiveNonblock => LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY,
            FlockArg::Unlock | FlockArg::UnlockNonblock => {
                if unsafe { UnlockFileEx(raw, 0, 1, 0, &mut ov) } == 0 {
                    return Err(Errno::from_io(&std::io::Error::last_os_error()));
                }
                return Ok(());
            }
        };
        if unsafe { LockFileEx(raw, flags, 0, 1, 0, &mut ov) } == 0 {
            let e = std::io::Error::last_os_error();
            // ERROR_LOCK_VIOLATION (33) or ERROR_IO_PENDING (997): held elsewhere.
            return Err(match e.raw_os_error() {
                Some(33) | Some(997) => Errno::EWOULDBLOCK,
                _ => Errno::from_io(&e),
            });
        }
        Ok(())
    }

    // A file locked as flock locks it, let go when it is dropped.
    #[derive(Debug)]
    pub struct Flock<T: Flockable>(Option<T>);

    impl<T: Flockable> Flock<T> {
        // Returns: ``t`` locked as ``args`` asks.
        // Errors: (``t``, why) when it could not be locked.
        pub fn lock(t: T, args: FlockArg) -> Result<Flock<T>, (T, Errno)> {
            if matches!(args, FlockArg::Unlock | FlockArg::UnlockNonblock) {
                return Err((t, Errno::EINVAL));
            }
            match apply(t.as_handle(), args) {
                Ok(()) => Ok(Flock(Some(t))),
                Err(e) => Err((t, e)),
            }
        }

        // Returns: The file, let go.
        // Errors: (this Flock, why) when it could not be let go.
        pub fn unlock(mut self) -> Result<T, (Flock<T>, Errno)> {
            let t = self.0.take().expect("a Flock holds its file");
            match apply(t.as_handle(), FlockArg::Unlock) {
                Ok(()) => Ok(t),
                Err(e) => Err((Flock(Some(t)), e)),
            }
        }

        // Changes the lock to ``arg`` (shared to exclusive or back), as flock does: let go
        //   first, then taken again.
        // Errors: As lock.
        pub fn relock(&self, arg: FlockArg) -> crate::Result<()> {
            let h = self.as_handle();
            apply(h, FlockArg::Unlock)?;
            apply(h, arg)
        }
    }

    impl<T: Flockable> Drop for Flock<T> {
        // Lets the lock go.
        fn drop(&mut self) {
            if let Some(t) = self.0.as_ref() {
                let _ = apply(t.as_handle(), FlockArg::Unlock);
            }
        }
    }

    impl<T: Flockable> Deref for Flock<T> {
        type Target = T;
        // Returns: The locked file.
        fn deref(&self) -> &T {
            self.0.as_ref().expect("a Flock holds its file")
        }
    }

    impl<T: Flockable> DerefMut for Flock<T> {
        // Returns: The locked file.
        fn deref_mut(&mut self) -> &mut T {
            self.0.as_mut().expect("a Flock holds its file")
        }
    }

    impl<T: Flockable> AsHandle for Flock<T> {
        // Returns: The locked file's handle (std::os::fd::AsFd through unix_std.rs).
        fn as_handle(&self) -> BorrowedHandle<'_> {
            self.0.as_ref().expect("a Flock holds its file").as_handle()
        }
    }
}
