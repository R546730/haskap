// adapters/ralph_orchestrator_adapter/windows/unix_tokio.rs
// Purpose: Haskap's Windows stand-in for tokio::signal::unix, the part of Tokio that Ralph
//   Orchestrator's own crates call on Unix (crate haskap_unix_tokio): built by unix_rustc.rs
//   against the very Tokio a build of Ralph compiled, and given to Ralph's crates as `tokio`,
//   so every other name is Tokio's own (the same crate, the same types). signal(kind) gives a
//   stream that is told each time the signal reaches this process:
//   * from another process's kill or killpg (unix_nix.rs: a named event per process and
//     signal, which this process makes when it first asks for the signal, so a process that
//     asked is told rather than ended);
//   * from Windows itself where it has the like: SIGHUP when the console window is closed,
//     SIGTERM when the user logs off or Windows shuts down (Tokio's own Windows signals).
//   Every stream for one signal is told, as on Unix.
// Used by: unix_rustc.rs (compiled on the first Ralph crate that names Tokio);
//   adapters/ralph_orchestrator_adapter/manifest.yaml (install.builds, windows-x64);
//   tests/platform/windows/test_ralph_orchestrator_windows.py.

#![allow(clippy::all)]

pub use tokio::*;

pub mod signal {
    pub use tokio::signal::*;

    pub mod unix {
        use std::collections::HashMap;
        use std::io;
        use std::sync::{Mutex, OnceLock};
        use std::task::{Context, Poll};
        use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};

        // A kind of signal, by its Linux number.
        #[derive(Clone, Copy, Debug, Eq, PartialEq, Hash)]
        pub struct SignalKind(i32);

        impl SignalKind {
            // Returns: The kind of signal number ``n``.
            pub const fn from_raw(n: i32) -> SignalKind {
                SignalKind(n)
            }
            // Returns: Its number.
            pub const fn as_raw_value(&self) -> i32 {
                self.0
            }
            // SIGALRM.
            pub const fn alarm() -> SignalKind {
                SignalKind(14)
            }
            // SIGCHLD.
            pub const fn child() -> SignalKind {
                SignalKind(17)
            }
            // SIGHUP.
            pub const fn hangup() -> SignalKind {
                SignalKind(1)
            }
            // SIGINT.
            pub const fn interrupt() -> SignalKind {
                SignalKind(2)
            }
            // SIGIO.
            pub const fn io() -> SignalKind {
                SignalKind(29)
            }
            // SIGPIPE.
            pub const fn pipe() -> SignalKind {
                SignalKind(13)
            }
            // SIGQUIT.
            pub const fn quit() -> SignalKind {
                SignalKind(3)
            }
            // SIGTERM.
            pub const fn terminate() -> SignalKind {
                SignalKind(15)
            }
            // SIGUSR1.
            pub const fn user_defined1() -> SignalKind {
                SignalKind(10)
            }
            // SIGUSR2.
            pub const fn user_defined2() -> SignalKind {
                SignalKind(12)
            }
            // SIGWINCH.
            pub const fn window_change() -> SignalKind {
                SignalKind(28)
            }
        }

        impl From<i32> for SignalKind {
            // Returns: The kind of signal number ``n``.
            fn from(n: i32) -> SignalKind {
                SignalKind(n)
            }
        }

        impl From<SignalKind> for i32 {
            // Returns: Its number.
            fn from(k: SignalKind) -> i32 {
                k.0
            }
        }

        // The streams waiting for each signal (by number), told each time it arrives.
        fn waiting() -> &'static Mutex<HashMap<i32, Vec<UnboundedSender<()>>>> {
            static W: OnceLock<Mutex<HashMap<i32, Vec<UnboundedSender<()>>>>> = OnceLock::new();
            W.get_or_init(|| Mutex::new(HashMap::new()))
        }

        // Tells every stream waiting for signal ``n``.
        fn tell(n: i32) {
            if let Ok(mut w) = waiting().lock() {
                if let Some(list) = w.get_mut(&n) {
                    list.retain(|tx| tx.send(()).is_ok());
                }
            }
        }

        // Starts listening for signal ``n``: its named event (unix_nix.rs sets it), waited on
        //   by a thread of its own, and Windows' own like of it, if it has one.
        // Errors: Windows' error making the event.
        fn listen(n: i32) -> io::Result<()> {
            use haskap_unix_std::__haskap as w;
            let name = w::signal_event_name(w::this_pid(), n);
            let event = w::event(Some(name.as_slice()))?;
            std::thread::Builder::new().name(format!("haskap-signal-{n}")).spawn(move || {
                loop {
                    w::wait_any(&[&event]);
                    tell(n);
                }
            })?;
            // Windows' own: a closed console window (SIGHUP), a log-off or shutdown (SIGTERM).
            if let Ok(rt) = tokio::runtime::Handle::try_current() {
                if n == 1 {
                    if let Ok(mut c) = tokio::signal::windows::ctrl_close() {
                        rt.spawn(async move {
                            while c.recv().await.is_some() {
                                tell(1);
                            }
                        });
                    }
                } else if n == 15 {
                    if let Ok(mut s) = tokio::signal::windows::ctrl_shutdown() {
                        rt.spawn(async move {
                            while s.recv().await.is_some() {
                                tell(15);
                            }
                        });
                    }
                    if let Ok(mut l) = tokio::signal::windows::ctrl_logoff() {
                        rt.spawn(async move {
                            while l.recv().await.is_some() {
                                tell(15);
                            }
                        });
                    }
                }
            }
            Ok(())
        }

        // A stream of one signal's arrivals.
        #[derive(Debug)]
        pub struct Signal {
            rx: UnboundedReceiver<()>,
        }

        // Returns: A stream told each time signal ``kind`` reaches this process.
        // Errors: Windows' error when it cannot be listened for.
        pub fn signal(kind: SignalKind) -> io::Result<Signal> {
            let (tx, rx) = unbounded_channel();
            let mut w = waiting().lock().map_err(|_| io::Error::other("signal table"))?;
            if !w.contains_key(&kind.0) {
                listen(kind.0)?;
                w.insert(kind.0, Vec::new());
            }
            w.get_mut(&kind.0).expect("listed").push(tx);
            Ok(Signal { rx })
        }

        impl Signal {
            // Returns: Some(()) when the signal next arrives.
            pub async fn recv(&mut self) -> Option<()> {
                self.rx.recv().await
            }

            // Returns: Ready(Some(())) once the signal has arrived.
            pub fn poll_recv(&mut self, cx: &mut Context<'_>) -> Poll<Option<()>> {
                self.rx.poll_recv(cx)
            }
        }
    }
}
