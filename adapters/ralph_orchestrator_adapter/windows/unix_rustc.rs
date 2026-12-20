// adapters/ralph_orchestrator_adapter/windows/unix_rustc.rs
// Purpose: The rustc wrapper (Cargo's RUSTC_WRAPPER) Haskap builds Ralph Orchestrator's pinned
//   source with on Windows. Ralph's code is written for Unix (its locks, signals, process
//   groups, worktree links are under #[cfg(unix)]; its Windows fallbacks give up locking, so
//   its task queue and memories fail there). Ralph's own crates (ralph and ralph_*) are
//   compiled with their Unix code in, unchanged:
//   * `--cfg unix` (rustc's explicit_builtin_cfgs_in_flags lint allowed for it);
//   * `std` is haskap_unix_std (unix_std.rs: the real standard library plus std::os::unix and
//     std::os::fd done with Windows' calls), `nix` is haskap_unix_nix (unix_nix.rs), and
//     `tokio` is haskap_unix_tokio (unix_tokio.rs), compiled here once against the very Tokio
//     Cargo gives that crate, so every Tokio type is Tokio's own.
//   Every other crate (Ralph's dependencies, its build script) is compiled as Cargo asks.
//   The stand-ins are found beside this program: libhaskap_unix_std.rlib and
//   libhaskap_unix_nix.rlib (built before Cargo runs) and unix_tokio.rs.
//   A command line past Windows' length limit comes from Cargo as an argument file (@file,
//   one argument a line), which is read here and, for Ralph's crates, written anew with the
//   stand-ins in.
// Used by: adapters/ralph_orchestrator_adapter/manifest.yaml (install.builds, windows-x64:
//   compiled with the pinned rustc, then named by RUSTC_WRAPPER for `cargo build`);
//   tests/platform/windows/test_ralph_orchestrator_windows.py.

use std::env;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Command, exit};

// Returns: Whether ``args`` (rustc's) compile one of Ralph's own crates: its libraries
//   (ralph_core, ralph_cli, ...) or its program (ralph).
fn is_ralph(args: &[OsString]) -> bool {
    args.windows(2).any(|w| {
        let name = w[1].to_string_lossy();
        w[0] == "--crate-name" && (name == "ralph" || name.starts_with("ralph_"))
    })
}

// Returns: ``args`` with each argument file in them (`@file`: one argument a line, as Cargo
//   writes one for a command line too long for Windows) read in, and whether there was one.
// Errors: Exits when a file cannot be read.
fn read_in(args: Vec<OsString>) -> (Vec<OsString>, bool) {
    let mut out = Vec::new();
    let mut had = false;
    for a in args {
        let text = a.to_string_lossy().into_owned();
        let Some(file) = text.strip_prefix('@') else {
            out.push(a);
            continue;
        };
        had = true;
        let body = std::fs::read_to_string(file).unwrap_or_else(|e| {
            eprintln!("unix_rustc: cannot read rustc's argument file {file}: {e}");
            exit(1)
        });
        out.extend(body.lines().map(OsString::from));
    }
    (out, had)
}

// Returns: ``args`` for rustc as one argument file, written at ``file``: `@file`.
// Errors: Exits when it cannot be written.
fn as_file(file: &Path, args: &[OsString]) -> Vec<OsString> {
    let body: Vec<String> = args.iter().map(|a| a.to_string_lossy().into_owned()).collect();
    std::fs::write(file, body.join("\n")).unwrap_or_else(|e| {
        eprintln!("unix_rustc: cannot write {}: {e}", file.display());
        exit(1)
    });
    vec![format!("@{}", file.display()).into()]
}

// Returns: A short stable hash of ``s`` (FNV-1a), to name a build by what it was built from.
fn fnv(s: &str) -> u64 {
    s.bytes().fold(0xcbf2_9ce4_8422_2325u64, |h, b| (h ^ b as u64).wrapping_mul(0x100_0000_01b3))
}

// Returns: The path of haskap_unix_tokio compiled against Tokio at ``tokio`` with rustc
//   ``rustc`` and ``args``' target and library folders, compiled now unless it already is.
// Errors: Exits with rustc's status when it fails.
fn tokio_facade(rustc: &OsString, here: &Path, tokio: &str, args: &[OsString]) -> PathBuf {
    // (Named by the Tokio it is built against, its .rmeta and .rlib alike, so every Ralph crate
    // is given the one same stand-in, and one signal table.)
    let built = tokio.strip_suffix(".rmeta").or_else(|| tokio.strip_suffix(".rlib"));
    let tag = format!("{:016x}", fnv(built.unwrap_or(tokio)));
    // A check (`cargo check`: the crate's --emit has no link) is given the stand-in's metadata
    // alone, as Tokio's own there is metadata alone.
    let check = args.iter().any(|a| {
        a.to_string_lossy().strip_prefix("--emit=").is_some_and(|e| !e.contains("link"))
    });
    let ext = if check { "rmeta" } else { "rlib" };
    let out = here.join(format!("libhaskap_unix_tokio-{tag}.{ext}"));
    if out.is_file() {
        return out;
    }
    let mut given: Vec<OsString> = Vec::new();
    for a in ["--crate-name", "haskap_unix_tokio", "--crate-type", "rlib", "--edition", "2021",
              "--cap-lints", "allow", "-C", "opt-level=3", "-C"] {
        given.push(a.into());
    }
    given.push(format!("metadata=haskap-unix-tokio-{tag}").into());
    given.push(here.join("unix_tokio.rs").into());
    given.push("--extern".into());
    given.push(format!("tokio={tokio}").into());
    given.push("--extern".into());
    let std = here.join("libhaskap_unix_std.rlib");
    given.push(format!("haskap_unix_std={}", std.display()).into());
    given.push("-L".into());
    given.push(format!("dependency={}", here.display()).into());
    // The same target and library folders as the crate that asked for it.
    let mut i = 0;
    while i < args.len() {
        let a = args[i].to_string_lossy();
        if (a == "--target" || a == "-L") && i + 1 < args.len() {
            given.push(args[i].clone());
            given.push(args[i + 1].clone());
            i += 2;
            continue;
        }
        if a.starts_with("--target=") || (a.starts_with("-L") && a.len() > 2) {
            given.push(args[i].clone());
        }
        i += 1;
    }
    if check {
        given.push("--emit=metadata".into());
    }
    let partial = here.join(format!("libhaskap_unix_tokio-{tag}.part.{ext}"));
    given.push("-o".into());
    given.push(partial.clone().into());
    // (Given as an argument file: Tokio's crate brings as many library folders as Cargo gives
    // the crate that asked for it, past Windows' command line limit.)
    let file = here.join(format!("libhaskap_unix_tokio-{tag}.args"));
    let status = Command::new(rustc).args(as_file(&file, &given)).status().unwrap_or_else(|e| {
        eprintln!("unix_rustc: cannot run rustc for haskap_unix_tokio: {e}");
        exit(1)
    });
    if !status.success() {
        exit(status.code().unwrap_or(1));
    }
    std::fs::rename(&partial, &out).unwrap_or_else(|e| {
        eprintln!("unix_rustc: cannot keep haskap_unix_tokio: {e}");
        exit(1)
    });
    out
}

// Returns: ``args`` for one of Ralph's crates: its `--extern nix` and `--extern tokio` replaced
//   by the stand-ins, then the Unix cfg and the std stand-in added.
fn for_ralph(rustc: &OsString, here: &Path, args: &[OsString]) -> Vec<OsString> {
    let mut out: Vec<OsString> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        if args[i] == "--extern" && i + 1 < args.len() {
            let spec = args[i + 1].to_string_lossy().into_owned();
            let (name, path) = spec.split_once('=').unwrap_or((spec.as_str(), ""));
            if name == "nix" {
                i += 2;
                continue;
            }
            if name == "tokio" && !path.is_empty() {
                let facade = tokio_facade(rustc, here, path, args);
                out.push("--extern".into());
                out.push(format!("tokio={}", facade.display()).into());
                i += 2;
                continue;
            }
        }
        out.push(args[i].clone());
        i += 1;
    }
    for a in ["--cfg", "unix", "-A", "explicit_builtin_cfgs_in_flags", "--extern"] {
        out.push(a.into());
    }
    out.push(format!("std={}", here.join("libhaskap_unix_std.rlib").display()).into());
    out.push("--extern".into());
    out.push(format!("nix={}", here.join("libhaskap_unix_nix.rlib").display()).into());
    out.push("-L".into());
    out.push(format!("dependency={}", here.display()).into());
    out
}

// Runs rustc as Cargo asked, Ralph's crates with their Unix code in; exits with its status.
fn main() {
    let mut argv = env::args_os().skip(1);
    let Some(rustc) = argv.next() else {
        eprintln!("unix_rustc: run as Cargo's RUSTC_WRAPPER: unix_rustc <rustc> <args...>");
        exit(2)
    };
    let given: Vec<OsString> = argv.collect();
    let here = env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    let (all, had_file) = read_in(given.clone());
    let args = if !is_ralph(&all) {
        given
    } else if had_file {
        // Written anew beside Cargo's own file, which is named for this one compilation.
        let file = given.iter().find_map(|a| {
            a.to_string_lossy().strip_prefix('@').map(|f| PathBuf::from(format!("{f}.unix")))
        });
        as_file(&file.unwrap_or_else(|| here.join("rustc.args")), &for_ralph(&rustc, &here, &all))
    } else {
        for_ralph(&rustc, &here, &all)
    };
    let status = Command::new(&rustc).args(&args).status().unwrap_or_else(|e| {
        eprintln!("unix_rustc: cannot run {}: {e}", Path::new(&rustc).display());
        exit(1)
    });
    exit(status.code().unwrap_or(1));
}
