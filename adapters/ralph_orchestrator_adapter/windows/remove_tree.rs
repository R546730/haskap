// adapters/ralph_orchestrator_adapter/windows/remove_tree.rs
// Purpose: Removes the folders it is given, with all they hold: what Haskap's Windows build of
//   Ralph Orchestrator removes once Ralph is built (its Rust toolchain, its crates and its
//   source with Cargo's build tree). Their deepest files lie past Windows' 260-character path
//   limit, which BusyBox's rm cannot reach; Rust's standard library reaches them (it names a
//   long path in Windows' \\?\ form) and removes read-only files too.
// Used by: adapters/ralph_orchestrator_adapter/manifest.yaml (install.builds, windows-x64:
//   compiled with the pinned rustc into the build's scratch, run by its last step);
//   tests/platform/windows/test_ralph_orchestrator_windows.py.

use std::env;
use std::fs;
use std::io::ErrorKind;
use std::process::exit;

// Removes each folder named on its command line (one that is not there is already removed);
// exits 1 when one cannot be removed, saying which.
fn main() {
    let mut failed = false;
    for folder in env::args_os().skip(1) {
        // (Named by its full path, which the standard library gives in its long form.)
        let path = env::current_dir().map(|d| d.join(&folder)).unwrap_or_else(|_| folder.into());
        if let Err(e) = fs::remove_dir_all(&path) {
            if e.kind() != ErrorKind::NotFound {
                eprintln!("remove_tree: cannot remove {}: {e}", path.display());
                failed = true;
            }
        }
    }
    exit(i32::from(failed))
}
