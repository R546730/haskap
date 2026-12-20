// adapters/ralph_orchestrator_adapter/windows/unix_std.rs
// Purpose: Haskap's Windows stand-in for the Unix parts of Rust's standard library that Ralph
//   Orchestrator's own crates call (crate haskap_unix_std). Ralph's source is built unchanged for
//   Windows with its Unix code compiled in (`--cfg unix`, unix_rustc.rs), and this crate is given
//   to its crates as `std`: everything of the real standard library, re-exported as it is, plus
//   the `std::os::unix` and `std::os::fd` items Ralph names, done with Windows' own calls:
//   * os::unix::fs: PermissionsExt (a read-only file is 0o555, any other 0o755: Windows runs a
//     file by its name, not a mode bit), OpenOptionsExt::mode (read-only when no write bit),
//     symlink (a symbolic link where Windows allows one, else a junction for a folder or a hard
//     link for a file, so a worktree loop shares the main loop's memories, specs and tasks);
//   * os::unix::process: CommandExt::process_group (a new console process group; the group's
//     processes are its leader's process tree, as unix_nix.rs signals them) and
//     ExitStatusExt::signal (the signal a process was ended by, when unix_nix.rs ended it);
//   * os::unix::net::UnixStream::pair: a pipe, as Ralph's API uses its pair (a child's standard
//     error, read until it is shut down: shutting the read end down cancels a read waiting on
//     it, then reads end);
//   * os::fd / os::unix::io: OwnedFd and BorrowedFd are Windows' owned and borrowed handles,
//     AsFd anything that has a handle.
//   And `__haskap`, the Windows calls unix_nix.rs and unix_tokio.rs share: a process and its
//   tree, signals delivered to a process that asked for them (a named event per process and
//   signal), and the exit status a signal leaves.
// Used by: adapters/ralph_orchestrator_adapter/manifest.yaml (install.builds, windows-x64: built
//   first with the pinned rustc, then given to Ralph's crates by unix_rustc.rs);
//   tests/platform/windows/test_ralph_orchestrator_windows.py.

#![allow(clippy::all)]
#![allow(non_camel_case_types, non_snake_case, dead_code)]

pub use std::*;

// The preludes Ralph's crates start from: the real ones, with CommandExt in scope as on Unix
// (Ralph calls process_group on Tokio's Command without naming a trait, as Tokio has it there).
pub mod prelude {
    pub use std::prelude::*;
    // The 2015 edition's prelude, with CommandExt.
    pub mod v1 {
        pub use crate::os::unix::process::CommandExt as _;
        pub use std::prelude::v1::*;
    }
    // The 2015 edition's prelude, with CommandExt.
    pub mod rust_2015 {
        pub use crate::os::unix::process::CommandExt as _;
        pub use std::prelude::rust_2015::*;
    }
    // The 2018 edition's prelude, with CommandExt.
    pub mod rust_2018 {
        pub use crate::os::unix::process::CommandExt as _;
        pub use std::prelude::rust_2018::*;
    }
    // The 2021 edition's prelude, with CommandExt.
    pub mod rust_2021 {
        pub use crate::os::unix::process::CommandExt as _;
        pub use std::prelude::rust_2021::*;
    }
    // The 2024 edition's prelude, with CommandExt.
    pub mod rust_2024 {
        pub use crate::os::unix::process::CommandExt as _;
        pub use std::prelude::rust_2024::*;
    }
}

pub mod os {
    pub use std::os::*;

    // Unix's file descriptors, as Windows' handles.
    pub mod fd {
        pub use std::os::windows::io::{
            AsRawHandle as AsRawFd, BorrowedHandle as BorrowedFd, OwnedHandle as OwnedFd,
            RawHandle as RawFd,
        };

        // Anything that has a handle, as Unix's AsFd.
        pub trait AsFd {
            // Returns: Its handle, borrowed.
            fn as_fd(&self) -> BorrowedFd<'_>;
        }

        impl<T: std::os::windows::io::AsHandle + ?Sized> AsFd for T {
            // Returns: Its handle, borrowed.
            fn as_fd(&self) -> BorrowedFd<'_> {
                self.as_handle()
            }
        }
    }

    pub mod unix {
        // Unix's io names: the same as os::fd.
        pub mod io {
            pub use crate::os::fd::*;
        }

        pub mod fs {
            use std::path::Path;

            // A file's Unix mode as Windows has it: 0o555 read-only, else 0o755 (Windows runs a
            // file by its name, so every file is taken to be runnable, as Ralph's own Windows
            // code takes it).
            pub trait PermissionsExt {
                // Returns: The mode.
                fn mode(&self) -> u32;
                // Makes the file read-only when ``mode`` has no write bit, writable otherwise.
                fn set_mode(&mut self, mode: u32);
                // Returns: Permissions read-only when ``mode`` has no write bit.
                fn from_mode(mode: u32) -> Self;
            }

            impl PermissionsExt for std::fs::Permissions {
                // Returns: The mode.
                fn mode(&self) -> u32 {
                    if self.readonly() { 0o555 } else { 0o755 }
                }

                // Makes the file read-only when ``mode`` has no write bit, writable otherwise.
                fn set_mode(&mut self, mode: u32) {
                    self.set_readonly(mode & 0o222 == 0);
                }

                // Returns: Permissions read-only when ``mode`` has no write bit (Windows has no
                //   way to make Permissions from nothing: this program's own, changed).
                fn from_mode(mode: u32) -> Self {
                    let mut p = std::env::current_exe()
                        .and_then(std::fs::metadata)
                        .map(|m| m.permissions())
                        .expect("this program's own permissions");
                    p.set_readonly(mode & 0o222 == 0);
                    p
                }
            }

            // Unix's open options: a mode for a file it makes.
            pub trait OpenOptionsExt {
                // Sets the mode a new file gets: read-only when it has no write bit.
                fn mode(&mut self, mode: u32) -> &mut Self;
                // Sets open flags (Unix's O_ flags have no Windows meaning: kept for the call).
                fn custom_flags(&mut self, flags: i32) -> &mut Self;
            }

            impl OpenOptionsExt for std::fs::OpenOptions {
                // Sets the mode a new file gets: read-only when it has no write bit.
                fn mode(&mut self, mode: u32) -> &mut Self {
                    use std::os::windows::fs::OpenOptionsExt as _;
                    if mode & 0o222 == 0 {
                        self.attributes(crate::__haskap::FILE_ATTRIBUTE_READONLY);
                    }
                    self
                }

                // Sets open flags (none has a Windows meaning).
                fn custom_flags(&mut self, _flags: i32) -> &mut Self {
                    self
                }
            }

            // Makes ``link`` lead to ``original``: a symbolic link where Windows allows this
            // program one (Developer Mode or the privilege), else a junction when ``original`` is
            // a folder, else a hard link when it is a file (made empty first when it is not
            // there yet, as writing through a Unix link to a missing file makes it).
            // Errors: The last way's error when none works.
            pub fn symlink<P: AsRef<Path>, Q: AsRef<Path>>(
                original: P,
                link: Q,
            ) -> std::io::Result<()> {
                crate::__haskap::symlink(original.as_ref(), link.as_ref())
            }
        }

        pub mod process {
            // Unix's Command extension: process_group.
            pub trait CommandExt {
                // Puts the command's process in a process group of its own (pgroup 0) when it
                //   starts: on Windows a new console process group, so a console's Ctrl+C does
                //   not reach it; its group is its process tree (unix_nix.rs killpg).
                fn process_group(&mut self, pgroup: i32) -> &mut Self;
            }

            impl<T: 'static> CommandExt for T {
                // Puts a std Command's process in a new console process group (Tokio's Command
                //   is left as it is: its tree is its group all the same).
                fn process_group(&mut self, pgroup: i32) -> &mut Self {
                    use std::any::Any;
                    if pgroup == 0 {
                        if let Some(c) =
                            (self as &mut dyn Any).downcast_mut::<std::process::Command>()
                        {
                            use std::os::windows::process::CommandExt as _;
                            c.creation_flags(crate::__haskap::CREATE_NEW_PROCESS_GROUP);
                        }
                    }
                    self
                }
            }

            // Unix's exit status extension: the signal that ended a process.
            pub trait ExitStatusExt {
                // Returns: The signal unix_nix.rs ended it with, if it did.
                fn signal(&self) -> Option<i32>;
                // Returns: Whether it dumped core (never on Windows).
                fn core_dumped(&self) -> bool;
                // Returns: The signal that stopped it (none on Windows).
                fn stopped_signal(&self) -> Option<i32>;
                // Returns: Whether it was continued (never on Windows).
                fn continued(&self) -> bool;
            }

            impl ExitStatusExt for std::process::ExitStatus {
                // Returns: The signal unix_nix.rs ended it with, if it did.
                fn signal(&self) -> Option<i32> {
                    self.code().and_then(crate::__haskap::signal_of_exit)
                }
                // Returns: false.
                fn core_dumped(&self) -> bool {
                    false
                }
                // Returns: None.
                fn stopped_signal(&self) -> Option<i32> {
                    None
                }
                // Returns: false.
                fn continued(&self) -> bool {
                    false
                }
            }
        }

        pub mod net {
            use std::io::{self, Read, Write};
            use std::os::windows::io::{AsHandle, AsRawHandle, BorrowedHandle, OwnedHandle};
            use std::sync::Arc;
            use std::sync::atomic::{AtomicBool, Ordering};

            // One end of a pair (UnixStream::pair): a pipe's read or write end. Shutting it down
            // for reading cancels a read waiting on it (from any of its clones) and ends every
            // later read.
            #[derive(Debug)]
            pub struct UnixStream {
                handle: OwnedHandle,
                shut: Arc<AtomicBool>,
            }

            impl UnixStream {
                // Returns: (the read end, the write end) of a new pipe, neither inherited.
                pub fn pair() -> io::Result<(UnixStream, UnixStream)> {
                    let (r, w) = crate::__haskap::pipe()?;
                    Ok((
                        UnixStream { handle: r, shut: Arc::new(AtomicBool::new(false)) },
                        UnixStream { handle: w, shut: Arc::new(AtomicBool::new(false)) },
                    ))
                }

                // Returns: Another handle to the same end, sharing its shut-down state.
                pub fn try_clone(&self) -> io::Result<UnixStream> {
                    Ok(UnixStream { handle: self.handle.try_clone()?, shut: self.shut.clone() })
                }

                // Shuts the end down: reading (or both) cancels a waiting read and ends later
                //   ones; writing closes nothing (its handle is closed when it is dropped).
                pub fn shutdown(&self, how: std::net::Shutdown) -> io::Result<()> {
                    if matches!(how, std::net::Shutdown::Read | std::net::Shutdown::Both) {
                        self.shut.store(true, Ordering::SeqCst);
                        crate::__haskap::cancel_io(self.handle.as_raw_handle());
                    }
                    Ok(())
                }
            }

            impl Read for UnixStream {
                // Reads from the pipe; 0 (its end) once it is shut down or its writers closed.
                fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
                    if self.shut.load(Ordering::SeqCst) {
                        return Ok(0);
                    }
                    match crate::__haskap::read(self.handle.as_raw_handle(), buf) {
                        Ok(n) => Ok(n),
                        Err(_) if self.shut.load(Ordering::SeqCst) => Ok(0),
                        Err(e) if e.raw_os_error() == Some(109) => Ok(0), // ERROR_BROKEN_PIPE
                        Err(e) => Err(e),
                    }
                }
            }

            impl Write for UnixStream {
                // Writes to the pipe.
                fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
                    crate::__haskap::write(self.handle.as_raw_handle(), buf)
                }
                // Nothing is buffered.
                fn flush(&mut self) -> io::Result<()> {
                    Ok(())
                }
            }

            impl AsHandle for UnixStream {
                // Returns: Its handle, borrowed.
                fn as_handle(&self) -> BorrowedHandle<'_> {
                    self.handle.as_handle()
                }
            }

            impl From<UnixStream> for OwnedHandle {
                // Returns: Its handle (a child's standard stream).
                fn from(s: UnixStream) -> OwnedHandle {
                    s.handle
                }
            }
        }
    }
}

// The Windows calls the Unix stand-ins share (unix_nix.rs, unix_tokio.rs use them too).
#[doc(hidden)]
pub mod __haskap {
    use std::ffi::c_void;
    use std::io;
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::{FromRawHandle, OwnedHandle, RawHandle};
    use std::path::Path;

    pub type HANDLE = *mut c_void;
    pub type BOOL = i32;
    pub const FILE_ATTRIBUTE_READONLY: u32 = 0x1;
    pub const CREATE_NEW_PROCESS_GROUP: u32 = 0x200;
    const INVALID_HANDLE_VALUE: HANDLE = -1isize as HANDLE;
    const TH32CS_SNAPPROCESS: u32 = 0x2;
    const PROCESS_TERMINATE: u32 = 0x1;
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    const SYNCHRONIZE: u32 = 0x0010_0000;
    const EVENT_MODIFY_STATE: u32 = 0x2;
    const STILL_ACTIVE: u32 = 259;
    const ERROR_ACCESS_DENIED: i32 = 5;
    const ERROR_INVALID_PARAMETER: i32 = 87;
    const SYMBOLIC_LINK_FLAG_DIRECTORY: u32 = 0x1;
    const SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE: u32 = 0x2;
    const GENERIC_WRITE: u32 = 0x4000_0000;
    const OPEN_EXISTING: u32 = 3;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    const FSCTL_SET_REPARSE_POINT: u32 = 0x0009_00A4;
    const IO_REPARSE_TAG_MOUNT_POINT: u32 = 0xA000_0003;
    const WAIT_OBJECT_0: u32 = 0;
    const INFINITE: u32 = 0xFFFF_FFFF;
    // The exit status a process ended by a signal is given: this mark with the signal's number
    //   in its low byte (ExitStatusExt::signal reads it back).
    pub const SIGNAL_EXIT: u32 = 0x4853_5300;

    #[repr(C)]
    struct PROCESSENTRY32W {
        dwSize: u32,
        cntUsage: u32,
        th32ProcessID: u32,
        th32DefaultHeapID: usize,
        th32ModuleID: u32,
        cntThreads: u32,
        th32ParentProcessID: u32,
        pcPriClassBase: i32,
        dwFlags: u32,
        szExeFile: [u16; 260],
    }

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    struct FILETIME {
        low: u32,
        high: u32,
    }

    #[repr(C)]
    struct SECURITY_ATTRIBUTES {
        nLength: u32,
        lpSecurityDescriptor: *mut c_void,
        bInheritHandle: BOOL,
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> HANDLE;
        fn Process32FirstW(snap: HANDLE, entry: *mut PROCESSENTRY32W) -> BOOL;
        fn Process32NextW(snap: HANDLE, entry: *mut PROCESSENTRY32W) -> BOOL;
        fn CloseHandle(h: HANDLE) -> BOOL;
        fn OpenProcess(access: u32, inherit: BOOL, pid: u32) -> HANDLE;
        fn TerminateProcess(h: HANDLE, code: u32) -> BOOL;
        fn GetExitCodeProcess(h: HANDLE, code: *mut u32) -> BOOL;
        fn GetProcessTimes(
            h: HANDLE,
            creation: *mut FILETIME,
            exit: *mut FILETIME,
            kernel: *mut FILETIME,
            user: *mut FILETIME,
        ) -> BOOL;
        fn GetCurrentProcessId() -> u32;
        fn CreateEventW(sa: *mut c_void, manual: BOOL, initial: BOOL, name: *const u16) -> HANDLE;
        fn OpenEventW(access: u32, inherit: BOOL, name: *const u16) -> HANDLE;
        fn SetEvent(h: HANDLE) -> BOOL;
        fn WaitForMultipleObjects(n: u32, handles: *const HANDLE, all: BOOL, ms: u32) -> u32;
        fn CreatePipe(r: *mut HANDLE, w: *mut HANDLE, sa: *mut SECURITY_ATTRIBUTES, size: u32)
            -> BOOL;
        fn ReadFile(h: HANDLE, buf: *mut u8, n: u32, read: *mut u32, ov: *mut c_void) -> BOOL;
        fn WriteFile(h: HANDLE, buf: *const u8, n: u32, written: *mut u32, ov: *mut c_void)
            -> BOOL;
        fn CancelIoEx(h: HANDLE, ov: *mut c_void) -> BOOL;
        fn CreateSymbolicLinkW(link: *const u16, target: *const u16, flags: u32) -> u8;
        fn CreateHardLinkW(link: *const u16, existing: *const u16, sa: *mut c_void) -> BOOL;
        fn CreateFileW(
            name: *const u16,
            access: u32,
            share: u32,
            sa: *mut c_void,
            disposition: u32,
            flags: u32,
            template: HANDLE,
        ) -> HANDLE;
        fn DeviceIoControl(
            h: HANDLE,
            code: u32,
            inbuf: *const c_void,
            inlen: u32,
            outbuf: *mut c_void,
            outlen: u32,
            returned: *mut u32,
            ov: *mut c_void,
        ) -> BOOL;
    }

    // Returns: ``s`` as a NUL-ended UTF-16 string.
    pub fn wide(s: &std::ffi::OsStr) -> Vec<u16> {
        s.encode_wide().chain(Some(0)).collect()
    }

    // Returns: This process's id.
    pub fn this_pid() -> u32 {
        unsafe { GetCurrentProcessId() }
    }

    // Returns: The signal number an exit status ``code`` carries, when a signal ended it here.
    pub fn signal_of_exit(code: i32) -> Option<i32> {
        let c = code as u32;
        (c & 0xFFFF_FF00 == SIGNAL_EXIT).then_some((c & 0xFF) as i32)
    }

    // A process handle, closed when it is dropped.
    pub struct Process(HANDLE);

    impl Drop for Process {
        // Closes the handle.
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }

    // What opening a process found.
    pub enum Opened {
        // Open, with the access asked for.
        Open(Process),
        // It is there, but this program may not touch it.
        Denied,
        // No such process.
        Gone,
    }

    // Returns: Process ``pid`` opened with ``access`` (and SYNCHRONIZE and query).
    pub fn open(pid: u32, access: u32) -> Opened {
        let h = unsafe {
            OpenProcess(access | SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        };
        if !h.is_null() {
            return Opened::Open(Process(h));
        }
        match io::Error::last_os_error().raw_os_error() {
            Some(ERROR_ACCESS_DENIED) => Opened::Denied,
            Some(ERROR_INVALID_PARAMETER) => Opened::Gone,
            _ => Opened::Gone,
        }
    }

    impl Process {
        // Returns: Whether it is still running.
        pub fn running(&self) -> bool {
            let mut code = 0u32;
            let ok = unsafe { GetExitCodeProcess(self.0, &mut code) };
            ok != 0 && code == STILL_ACTIVE
        }

        // Returns: When it started (100 ns since 1601), 0 if unknown.
        pub fn started(&self) -> u64 {
            let (mut c, mut e, mut k, mut u) =
                (FILETIME::default(), FILETIME::default(), FILETIME::default(), FILETIME::default());
            if unsafe { GetProcessTimes(self.0, &mut c, &mut e, &mut k, &mut u) } == 0 {
                return 0;
            }
            ((c.high as u64) << 32) | c.low as u64
        }

        // Ends it, its exit status carrying ``signal``.
        // Errors: Windows' error when it may not be ended.
        pub fn terminate(&self, signal: i32) -> io::Result<()> {
            if unsafe { TerminateProcess(self.0, SIGNAL_EXIT | (signal as u32 & 0xFF)) } == 0 {
                if !self.running() {
                    return Ok(());
                }
                return Err(io::Error::last_os_error());
            }
            Ok(())
        }
    }

    // Returns: Whether process ``pid`` is running (true when it is there but may not be
    //   opened, as Unix's kill(pid, 0) answers EPERM for a process that is there).
    pub fn alive(pid: u32) -> Result<(), i32> {
        match open(pid, 0) {
            Opened::Open(p) if p.running() => Ok(()),
            Opened::Open(_) | Opened::Gone => Err(3),  // ESRCH
            Opened::Denied => Err(1),                   // EPERM
        }
    }

    // Returns: Every running process's (id, parent id).
    pub fn processes() -> Vec<(u32, u32)> {
        let snap = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
        if snap == INVALID_HANDLE_VALUE {
            return Vec::new();
        }
        let mut out = Vec::new();
        let mut e: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
        e.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut ok = unsafe { Process32FirstW(snap, &mut e) };
        while ok != 0 {
            out.push((e.th32ProcessID, e.th32ParentProcessID));
            ok = unsafe { Process32NextW(snap, &mut e) };
        }
        unsafe { CloseHandle(snap) };
        out
    }

    // Returns: The processes of ``root``'s tree, ``root`` first, then each process whose parent
    //   is in it and which started after that parent (so a process whose parent id was reused
    //   is not taken for its child).
    pub fn tree(root: u32) -> Vec<u32> {
        let all = processes();
        let started = |pid: u32| match open(pid, 0) {
            Opened::Open(p) => p.started(),
            _ => 0,
        };
        let mut out = vec![root];
        let mut times = vec![started(root)];
        let mut i = 0;
        while i < out.len() {
            let parent = out[i];
            let born = times[i];
            for &(pid, ppid) in &all {
                if ppid == parent && pid != parent && !out.contains(&pid) {
                    let t = started(pid);
                    if born == 0 || t == 0 || t >= born {
                        out.push(pid);
                        times.push(t);
                    }
                }
            }
            i += 1;
        }
        out
    }

    // Returns: The name of the event process ``pid`` waits on for signal ``signal``, in this
    //   session's (or this sandbox's) own namespace.
    pub fn signal_event_name(pid: u32, signal: i32) -> Vec<u16> {
        wide(std::ffi::OsStr::new(&format!("Local\\haskap-unix-signal-{pid}-{signal}")))
    }

    // Returns: Whether process ``pid`` waits for signal ``signal`` (it made its event), after
    //   setting that event so it is told.
    pub fn deliver(pid: u32, signal: i32) -> bool {
        let name = signal_event_name(pid, signal);
        let h = unsafe { OpenEventW(EVENT_MODIFY_STATE, 0, name.as_ptr()) };
        if h.is_null() {
            return false;
        }
        unsafe {
            SetEvent(h);
            CloseHandle(h);
        }
        true
    }

    // An event this process made, closed when it is dropped.
    pub struct Event(pub HANDLE);
    unsafe impl Send for Event {}
    unsafe impl Sync for Event {}

    impl Drop for Event {
        // Closes the handle.
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }

    // Returns: An auto-reset event named ``name`` (None: unnamed).
    // Errors: Windows' error.
    pub fn event(name: Option<&[u16]>) -> io::Result<Event> {
        let h = unsafe {
            CreateEventW(std::ptr::null_mut(), 0, 0, name.map_or(std::ptr::null(), |n| n.as_ptr()))
        };
        if h.is_null() {
            return Err(io::Error::last_os_error());
        }
        Ok(Event(h))
    }

    impl Event {
        // Sets it.
        pub fn set(&self) {
            unsafe { SetEvent(self.0) };
        }
    }

    // Returns: The index of the first of ``events`` set, waiting until one is.
    pub fn wait_any(events: &[&Event]) -> usize {
        let hs: Vec<HANDLE> = events.iter().map(|e| e.0).collect();
        let r = unsafe { WaitForMultipleObjects(hs.len() as u32, hs.as_ptr(), 0, INFINITE) };
        r.wrapping_sub(WAIT_OBJECT_0) as usize
    }

    // Returns: A new pipe's (read end, write end), neither inherited by children.
    // Errors: Windows' error.
    pub fn pipe() -> io::Result<(OwnedHandle, OwnedHandle)> {
        let (mut r, mut w): (HANDLE, HANDLE) = (std::ptr::null_mut(), std::ptr::null_mut());
        if unsafe { CreatePipe(&mut r, &mut w, std::ptr::null_mut(), 0) } == 0 {
            return Err(io::Error::last_os_error());
        }
        unsafe { Ok((OwnedHandle::from_raw_handle(r), OwnedHandle::from_raw_handle(w))) }
    }

    // Cancels every read or write waiting on handle ``h``'s file, from any thread.
    pub fn cancel_io(h: RawHandle) {
        unsafe { CancelIoEx(h, std::ptr::null_mut()) };
    }

    // Returns: The bytes read from ``h`` into ``buf``.
    // Errors: Windows' error.
    pub fn read(h: RawHandle, buf: &mut [u8]) -> io::Result<usize> {
        let mut n = 0u32;
        let len = buf.len().min(u32::MAX as usize) as u32;
        if unsafe { ReadFile(h, buf.as_mut_ptr(), len, &mut n, std::ptr::null_mut()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(n as usize)
    }

    // Returns: The bytes of ``buf`` written to ``h``.
    // Errors: Windows' error.
    pub fn write(h: RawHandle, buf: &[u8]) -> io::Result<usize> {
        let mut n = 0u32;
        let len = buf.len().min(u32::MAX as usize) as u32;
        if unsafe { WriteFile(h, buf.as_ptr(), len, &mut n, std::ptr::null_mut()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(n as usize)
    }

    // Makes ``link`` lead to ``original`` (see os::unix::fs::symlink).
    // Errors: The last way's error when none works.
    pub fn symlink(original: &Path, link: &Path) -> io::Result<()> {
        // Where ``original`` is, a relative one taken from the link's folder as Unix does.
        let target = if original.is_absolute() {
            original.to_path_buf()
        } else {
            link.parent().unwrap_or(Path::new(".")).join(original)
        };
        let is_dir = target.is_dir();
        let flags = SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE
            | if is_dir { SYMBOLIC_LINK_FLAG_DIRECTORY } else { 0 };
        let (l, o) = (wide(link.as_os_str()), wide(original.as_os_str()));
        if unsafe { CreateSymbolicLinkW(l.as_ptr(), o.as_ptr(), flags) } != 0 {
            return Ok(());
        }
        let absolute = std::path::absolute(&target)?;
        if is_dir {
            return junction(&absolute, link);
        }
        if !absolute.exists() {
            if let Some(parent) = absolute.parent() {
                std::fs::create_dir_all(parent)?;
            }
            std::fs::OpenOptions::new().write(true).create(true).truncate(false).open(&absolute)?;
        }
        let a = wide(absolute.as_os_str());
        if unsafe { CreateHardLinkW(l.as_ptr(), a.as_ptr(), std::ptr::null_mut()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    // Makes folder ``link`` a junction to folder ``target`` (absolute).
    // Errors: Windows' error (the empty folder made for it is removed again).
    pub fn junction(target: &Path, link: &Path) -> io::Result<()> {
        std::fs::create_dir(link)?;
        let made = (|| {
            let l = wide(link.as_os_str());
            let h = unsafe {
                CreateFileW(
                    l.as_ptr(),
                    GENERIC_WRITE,
                    0,
                    std::ptr::null_mut(),
                    OPEN_EXISTING,
                    FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                    std::ptr::null_mut(),
                )
            };
            if h == INVALID_HANDLE_VALUE {
                return Err(io::Error::last_os_error());
            }
            let h = unsafe { OwnedHandle::from_raw_handle(h) };
            let mut t = target.as_os_str().to_os_string();
            let t_str = t.to_string_lossy().into_owned();
            let print = t_str.strip_prefix(r"\\?\").unwrap_or(&t_str).to_string();
            t = format!(r"\??\{print}").into();
            let sub: Vec<u16> = t.encode_wide().collect();
            let prt: Vec<u16> = std::ffi::OsStr::new(&print).encode_wide().collect();
            let mut path: Vec<u16> = Vec::new();
            path.extend(&sub);
            path.push(0);
            path.extend(&prt);
            path.push(0);
            let data_len = 8 + path.len() * 2;
            let mut buf: Vec<u8> = Vec::with_capacity(8 + data_len);
            buf.extend(IO_REPARSE_TAG_MOUNT_POINT.to_le_bytes());
            buf.extend((data_len as u16).to_le_bytes());
            buf.extend(0u16.to_le_bytes());
            buf.extend(0u16.to_le_bytes());
            buf.extend(((sub.len() * 2) as u16).to_le_bytes());
            buf.extend((((sub.len() + 1) * 2) as u16).to_le_bytes());
            buf.extend(((prt.len() * 2) as u16).to_le_bytes());
            for u in path {
                buf.extend(u.to_le_bytes());
            }
            let mut got = 0u32;
            use std::os::windows::io::AsRawHandle;
            if unsafe {
                DeviceIoControl(
                    h.as_raw_handle(),
                    FSCTL_SET_REPARSE_POINT,
                    buf.as_ptr() as *const c_void,
                    buf.len() as u32,
                    std::ptr::null_mut(),
                    0,
                    &mut got,
                    std::ptr::null_mut(),
                )
            } == 0
            {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        })();
        if made.is_err() {
            let _ = std::fs::remove_dir(link);
        }
        made
    }
}
