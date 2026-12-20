// adapters/ralph_orchestrator_adapter/windows/dlltool.rs
// Purpose: The dlltool rustc runs in Haskap's Windows build of Ralph Orchestrator, to make the
//   import library of a Windows DLL a crate links by name (raw-dylib). It runs MinGW's own
//   dlltool (rust-mingw's, in the toolchain of the rustc on its PATH), whose GNU import
//   libraries MinGW's linker binds right, in a short folder of its own (in the build's
//   TMPDIR): Cargo's build tree lies deeper than the 260 characters MinGW's dlltool can open,
//   so it is given a copy of the definitions file there (by the same name), and the library
//   it makes is copied back to where rustc asked for it (Rust's standard library reaches a
//   long path, naming it in Windows' \\?\ form). It names the assembler dlltool runs, the
//   Zig toolchain's as (found on PATH), as rust-mingw has none.
// Used by: adapters/ralph_orchestrator_adapter/manifest.yaml (install.builds, windows-x64:
//   compiled with the pinned rustc into the build's haskap-unix folder, first on its PATH);
//   tests/platform/windows/test_ralph_orchestrator_windows.py.

use std::env;
use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{exit, Command};

// Returns: The first file called `name` in a folder of PATH.
fn on_path(name: &str) -> Option<PathBuf> {
    env::split_paths(&env::var_os("PATH")?).map(|d| d.join(name)).find(|f| f.is_file())
}

// Returns: The arguments `given` for a run in a folder of its own: the definitions file
//   ("-d") and the library ("-l") by their file names alone, in that folder (the library's name
//   is kept: dlltool names its import descriptor's symbols after it, which must differ for
//   each DLL), then the assembler `as_exe` ("-S"); with (the definitions file, the library) as
//   given.
fn in_own_folder(given: &[OsString], as_exe: &Path) -> (Vec<OsString>, Option<PathBuf>,
                                                       Option<PathBuf>) {
    let (mut out, mut def, mut lib) = (Vec::new(), None, None);
    let mut rest = given.iter();
    while let Some(a) = rest.next() {
        out.push(a.clone());
        let file = match a.to_str() {
            Some("-d" | "--input-def") => &mut def,
            Some("-l" | "--output-lib") => &mut lib,
            _ => continue,
        };
        if let Some(v) = rest.next() {
            let path = PathBuf::from(v);
            out.push(path.file_name().map_or_else(|| v.clone(), OsString::from));
            *file = Some(path);
        }
    }
    out.push("-S".into());
    out.push(as_exe.into());
    (out, def, lib)
}

// Where rust-mingw puts MinGW's dlltool in a Rust toolchain (from its bin folder's parent).
const MINGW_DLLTOOL: &str = "lib/rustlib/x86_64-pc-windows-gnu/bin/self-contained/dlltool.exe";

// Says what failed, and exits 1.
fn fail(what: String) -> ! {
    eprintln!("haskap dlltool: {what}");
    exit(1)
}

// Runs MinGW's dlltool as the file comment says; exits with its status.
fn main() {
    let real = on_path("rustc.exe").and_then(|r| Some(r.parent()?.parent()?.join(MINGW_DLLTOOL)))
        .filter(|d| d.is_file())
        .unwrap_or_else(|| fail("no rust-mingw dlltool beside the rustc on PATH".into()));
    let as_exe = on_path("as.exe").unwrap_or_else(|| fail("no as.exe on PATH".into()));
    let given: Vec<OsString> = env::args_os().skip(1).collect();
    let (args, def, lib) = in_own_folder(&given, &as_exe);
    let here = env::current_dir().unwrap_or_else(|e| fail(format!("no current folder: {e}")));
    // (In the build's temporary folder, short, as the folder rustc runs it in may be long.)
    let temp = env::var_os("TMPDIR").map(PathBuf::from).unwrap_or_else(env::temp_dir);
    let own = here.join(temp).join(format!("haskap-dlltool-{}", std::process::id()));
    fs::create_dir_all(&own).unwrap_or_else(|e| fail(format!("{}: {e}", own.display())));
    if let Some(d) = &def {
        fs::copy(here.join(d), own.join(d.file_name().unwrap_or_default()))
            .unwrap_or_else(|e| fail(format!("{}: {e}", d.display())));
    }
    let status = Command::new(&real).args(&args).current_dir(&own).status()
        .unwrap_or_else(|e| fail(format!("{}: {e}", real.display())));
    if status.success() {
        if let Some(l) = &lib {
            fs::copy(own.join(l.file_name().unwrap_or_default()), here.join(l))
                .unwrap_or_else(|e| fail(format!("{}: {e}", l.display())));
        }
    }
    let _ = fs::remove_dir_all(&own);
    exit(status.code().unwrap_or(1))
}
