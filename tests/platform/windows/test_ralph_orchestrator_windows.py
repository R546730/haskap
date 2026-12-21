# tests/platform/windows/test_ralph_orchestrator_windows.py
# Purpose: Ralph Orchestrator on Windows x64, which its project builds nothing for: Haskap
#   builds the pinned source itself, unchanged, with Rust's own Windows toolchain and its own
#   stand-ins for the Unix parts Ralph uses (adapters/ralph_orchestrator_adapter/windows/).
#   Checked: every download pinned (the source archive, Rust's parts by its channel's sha256,
#   every crate by the checksum Ralph's Cargo.lock records); the build's steps (one job, the
#   lock as it is, offline, the stand-ins compiled and handed to Ralph's crates alone by the
#   rustc wrapper); the adapter files a build is given, part of the pin and copied into its
#   scratch; the Zig programs a Windows build's C compiler runs; the runner's Windows PATH and
#   git; the review's working-copy junction; and, where it is installed, the built ralph.exe
#   itself: its version, its task list and memories (locked files), its loop lock, its loop
#   registry, and its loops stop reaching a running loop.
# Used by: pytest (scripts/run_tests.py collects it). The runs of ralph.exe are skipped where
#   it is not installed (any platform but Windows x64).

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.entries import install, manifest, registry, source_build

ROOT = Path(__file__).resolve().parents[3]
ADAPTER = ROOT / "adapters" / "ralph_orchestrator_adapter"


# Returns: Ralph's pinned upstream folder (under HASKAP_UPSTREAM_ROOT in a worktree).
def _source() -> Path:
    try:
        e = registry.get("ralph-orchestrator")
    except ValueError:
        e = None
    return (e.source_dir if e is not None and e.source_dir is not None
            else ROOT / "catalog_upstream" / "ralph-orchestrator")


SOURCE = _source()
COMMIT = "7d36cc76495e2145699d0191d35414f0e9d7a801"
STAND_INS = ("windows/unix_rustc.rs", "windows/unix_std.rs", "windows/unix_nix.rs",
             "windows/unix_tokio.rs", "windows/remove_tree.rs", "windows/dlltool.rs")


def _entry() -> registry.Entry:
    e = registry.get("ralph-orchestrator")
    if e is None:
        pytest.skip("Ralph Orchestrator is not listed in this checkout")
    return e


def _build() -> manifest.Build:
    (b,) = _entry().manifest.install.builds["windows-x64"]
    return b


# ------------------------------------------------------------------ what it downloads


def test_its_windows_source_is_the_pinned_commit_and_only_what_the_build_reads():
    m = _entry().manifest
    d = m.install.release["windows-x64"]
    assert d.url == f"https://github.com/mikeyobrien/ralph-orchestrator/archive/{COMMIT}.tar.gz"
    assert m.upstream.commit == COMMIT
    assert re.fullmatch(r"[0-9a-f]{64}", d.sha256) and d.size and d.to == "ralph-src"
    assert d.strip == 1
    assert {o.split("/", 1)[1] for o in d.only} == {"Cargo.toml", "Cargo.lock", "crates",
                                                    "LICENSE", "README.md"}
    assert m.install.programs["windows-x64"] == "ralph.exe"
    assert "windows-x64" in m.platforms


def test_rusts_parts_are_one_release_for_windows_gnu():
    extra = _entry().manifest.install.extra["windows-x64"]
    rust = [d for d in extra if d.to == "rust"]
    assert sorted(d.url.rsplit("/", 1)[1] for d in rust) == [
        f"{p}-1.100.0-x86_64-pc-windows-gnu.tar.xz"
        for p in ("cargo", "rust-mingw", "rust-std", "rustc")]
    for d in rust:
        assert d.url.startswith("https://static.rust-lang.org/dist/2026-11-12/")
        assert re.fullmatch(r"[0-9a-f]{64}", d.sha256) and d.size and d.strip == 2
        # Each part's one component folder, never its installer script.
        assert len(d.only) == 1 and d.only[0].count("/") == 1


# The crates.io packages of Ralph's pinned Cargo.lock: {name-version: checksum}.
def _locked() -> dict[str, str]:
    lock = tomllib.loads((SOURCE / "Cargo.lock").read_text(encoding="utf-8"))
    return {f"{p['name']}-{p['version']}": p["checksum"] for p in lock["package"]
            if p.get("source", "").startswith("registry+https://github.com/rust-lang/crates.io")}


def test_every_crate_is_the_one_its_lock_pins():
    if not (SOURCE / "Cargo.lock").is_file():
        pytest.skip("Ralph's pinned source is not checked out here")
    crates = {}
    for d in _entry().manifest.install.extra["windows-x64"]:
        if d.to != "ralph-vendor":
            continue
        name, file = d.url.removeprefix("https://static.crates.io/crates/").split("/")
        assert file.startswith(name + "-") and file.endswith(".crate")
        assert d.unpack == "tar.gz" and d.strip == 0
        crates[file.removesuffix(".crate")] = d
    locked = _locked()
    assert len(locked) == 531 and set(crates) == set(locked)
    for key, d in crates.items():
        assert d.sha256 == locked[key], key
        # All of it, or (a crate no Windows build compiles) what Cargo reads of it to know it as
        # a package: its Cargo.toml, library file and build script, if it has one.
        known = (f"{key}/Cargo.toml", f"{key}/src/lib.rs")
        assert d.only in ((), known, (*known, f"{key}/build.rs")), key
    only_toml = sorted(k for k, d in crates.items() if d.only)
    assert len(only_toml) == 85
    assert not [k for k in only_toml if k.startswith(("windows_x86_64_gnu-", "tokio-", "nix-"))]
    assert [k for k in only_toml if k.startswith(("linux-raw-sys-", "windows_aarch64_msvc-"))]


# Every crate the Windows build compiles in is open source, by its own Cargo.toml's licence
# (crate-licences.jsonl, read from the vendored crates): those goose's check accepts, and
# BlueOak-1.0.0 (synthez) and WTFPL (terminfo), both permissive.
def test_every_crate_it_builds_with_is_open_source():
    from tests.entries.test_goose_adapter import OPEN

    checked = {}
    for line in (ADAPTER / "crate-licences.jsonl").read_text(encoding="utf-8").splitlines():
        name, version, licence = json.loads(line)
        checked[f"{name}-{version}"] = licence
    if (SOURCE / "Cargo.lock").is_file():
        assert set(checked) == set(_locked())
    also = {"BlueOak-1.0.0", "WTFPL"}
    closed = sorted(f"{k}: {lic}" for k, lic in checked.items()
                    if not lic or not all(OPEN.fullmatch(part) or part in also for part in (
                        p.strip(" ()") for p in re.split(r"\s+(?:OR|AND|WITH)\s+|/", lic))
                        if part and part not in ("LLVM-exception",)))
    assert closed == []


# ------------------------------------------------------------------ how it is built


def test_its_build_runs_the_lock_as_it_is_offline_on_one_job():
    b = _build()
    # The dlltool rustc finds first for raw-dylib links is Haskap's (windows/dlltool.rs), which
    # runs rust-mingw's (GNU import libraries, which MinGW's ld binds right); linked by rustc's
    # own default linker, not LLD.
    assert b.source == "ralph-src" and b.toolchains == ("zig",) and b.path == (
        "ralph-src/haskap-unix", "rust/bin")
    assert b.adapter_files == STAND_INS
    assert b.env["CARGO_BUILD_JOBS"] == "1" and b.env["CARGO_NET_OFFLINE"] == "true"
    assert b.env["CARGO_HOME"].startswith("{source}/")
    assert b.env["RUSTC_WRAPPER"] == "{source}/haskap-unix/unix_rustc.exe"
    assert "CARGO_ENCODED_RUSTFLAGS" not in b.env and "RUSTFLAGS" not in b.env
    cargo = next(s for s in b.steps if s[0] == "cargo")
    assert cargo[:4] == ("cargo", "build", "--release", "--locked")
    assert "--offline" in cargo and cargo[cargo.index("--target") + 1] == "x86_64-pc-windows-gnu"
    # Cargo reads crates only from the vendored folder, each checked by the lock's checksum.
    first = b.steps[0][2]
    assert "replace-with = 'vendored'" in first and "{install}/ralph-vendor" in first
    assert '\\"package\\"' in first and "Cargo.lock" in first
    # The stand-ins are compiled from the adapter's copies, for the same target.
    rustc = [s for s in b.steps if s[0] == "rustc"]
    assert [next(a for a in s if a.startswith("{adapter}/")) for s in rustc] == [
        "{adapter}/windows/unix_rustc.rs", "{adapter}/windows/dlltool.rs",
        "{adapter}/windows/unix_std.rs", "{adapter}/windows/unix_nix.rs",
        "{adapter}/windows/remove_tree.rs"]
    assert rustc[1][-2:] == ("-o", "{source}/haskap-unix/dlltool.exe")
    assert all(s[s.index("--target") + 1] == "x86_64-pc-windows-gnu" for s in rustc[2:4])
    # Once built, the toolchain, crates and source are removed (by remove_tree, which reaches
    # their files past Windows' path limit): only Ralph is kept.
    assert rustc[4][-2:] == ("-o", "{adapter}/windows/remove_tree.exe")
    copy, clean = b.steps[-2][2], b.steps[-1][2]
    assert "cp '{adapter}/windows/remove_tree.exe' '{install}/remove_tree.exe'" in copy
    assert b.steps[-1][:2] == ("cmd", "/c")
    assert ("cd /d {install} && remove_tree.exe rust ralph-vendor ralph-src && "
            "del remove_tree.exe") in clean
    assert "for %d in (rust ralph-vendor ralph-src remove_tree.exe) do if exist %d exit /b 1" in clean
    assert "rm -rf" not in copy and "rm -rf" not in clean
    assert b.makes == ("ralph.exe", "LICENSE")


def test_the_wrapper_gives_the_stand_ins_to_ralphs_own_crates_alone():
    src = (ADAPTER / "windows" / "unix_rustc.rs").read_text(encoding="utf-8")
    assert '"--crate-name"' in src and '"ralph_"' in src
    for flag in ('"unix"', '"explicit_builtin_cfgs_in_flags"', '"std={}"', '"nix={}"',
                 '"tokio={}"'):
        assert flag in src, flag
    # Cargo's argument file (a command line past Windows' limit) is read, and written anew.
    assert "strip_prefix('@')" in src and 'format!("@{}"' in src
    for name in STAND_INS:
        text = (ADAPTER / name).read_text(encoding="utf-8")
        assert text.startswith(f"// adapters/ralph_orchestrator_adapter/{name}\n"), name


# Haskap's dlltool runs MinGW's in a short folder of its own, with the files by their own names
# there (Cargo's build tree lies past the 260 characters MinGW's can open), and names the Zig
# toolchain's as for it.
def test_the_dlltool_runs_mingws_in_a_short_folder_with_zigs_as():
    src = (ADAPTER / "windows" / "dlltool.rs").read_text(encoding="utf-8")
    # rust-mingw's dlltool, in the toolchain of the rustc on PATH.
    assert 'on_path("rustc.exe")' in src and 'on_path("as.exe")' in src
    assert '"lib/rustlib/x86_64-pc-windows-gnu/bin/self-contained/dlltool.exe"' in src
    assert 'out.push("-S".into())' in src
    for given in ('Some("-d" | "--input-def")', 'Some("-l" | "--output-lib")',
                  "path.file_name()", ".current_dir(&own)", 'env::var_os("TMPDIR")'):
        assert given in src, given
    # The library keeps its name: dlltool names its import descriptor's symbols after it, so
    # one name for every DLL would put all their functions under the first.
    assert '"i.lib"' not in src
    assert "fs::copy(own.join(l.file_name().unwrap_or_default()), here.join(l))" in src
    assert "fs::remove_dir_all(&own)" in src


def test_a_build_names_its_adapter_only_with_the_files_it_is_given():
    base = {"name": "x", "source": "src", "makes": ["out/x"]}
    with pytest.raises(ValidationError):
        manifest.Build(**base, steps=[["cp", "{adapter}/a.rs", "."]])
    with pytest.raises(ValidationError):
        manifest.Build(**base, steps=[["make"]], env={"X": "{adapter}/a"})
    with pytest.raises(ValidationError):
        manifest.Build(**base, steps=[["make"]], adapter_files=["../elsewhere.rs"])
    b = manifest.Build(**base, steps=[["cp", "{adapter}/a.rs", "."]], adapter_files=["a.rs"])
    assert b.adapter_files == ("a.rs",)
    assert source_build._fill("{adapter}/a.rs", Path("i"), Path("s"), Path("ad")) == str(
        Path("ad")) + "/a.rs"
    assert source_build._fill("{adapter}", Path("i"), Path("s")) == "{adapter}"


def test_the_files_a_build_is_given_are_part_of_its_pin(tmp_path):
    e = _entry()
    before = install.lock_sha256(e)
    copy = tmp_path / "adapter"
    shutil.copytree(e.adapter_dir, copy, ignore=shutil.ignore_patterns("__pycache__"))
    same = registry.Entry(manifest=e.manifest, adapter_dir=copy, source_dir=e.source_dir)
    assert install.lock_sha256(same) == before
    with (copy / "windows" / "unix_nix.rs").open("a", encoding="utf-8") as f:
        f.write("\n// changed\n")
    assert install.lock_sha256(same) != before


# A build's adapter files are copied into its scratch, which "{adapter}" names in its steps
# and env; one that is not a plain file of the adapter is refused.
def test_a_builds_adapter_files_are_copied_and_named(tmp_path, monkeypatch):
    work, dest = tmp_path / "work", tmp_path / "dest"
    (work / "src").mkdir(parents=True)
    adapter = tmp_path / "adapter"
    (adapter / "w").mkdir(parents=True)
    (adapter / "w" / "a.rs").write_text("fn main() {}\n", encoding="utf-8")
    e = registry.Entry(manifest=_entry().manifest, adapter_dir=adapter, source_dir=SOURCE)
    seen: list = []

    def fake_argv(layout, inner, *, missing):
        seen.append(list(inner))
        given = Path(inner[1])
        assert given.read_text(encoding="utf-8") == "fn main() {}\n"
        return ["launch"]

    def fake_run(cmd, **kw):
        (work / "out").mkdir(exist_ok=True)
        (work / "out" / "x").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(source_build.jail, "argv", fake_argv)
    monkeypatch.setattr(source_build.subprocess, "run", fake_run)
    monkeypatch.setattr(source_build, "_hide_compilers", lambda empty: [])
    b = manifest.Build(name="x", source="src", steps=[["cat", "{adapter}/w/a.rs"]],
                       makes=["out/x"], adapter_files=["w/a.rs"], env={"A": "{adapter}"})
    if sys.platform == "darwin":
        pytest.skip("no build sandbox on macOS")
    source_build.build(e, b, work, dest, tmp_path / "scratch")
    assert Path(seen[0][1]) == tmp_path / "scratch" / "build-x" / "adapter" / "w" / "a.rs"
    (adapter / "w" / "a.rs").unlink()
    (adapter / "w" / "a.rs").mkdir()
    with pytest.raises(install.InstallError, match="not a file of its adapter"):
        source_build.build(e, b, work, dest, tmp_path / "scratch")


# The program a Windows build's cc, c++, ar and ranlib are: Zig's subcommand, given a clang
# target of four parts (as Rust's cc crate names it) as Zig's three.
def test_the_zig_programs_name_a_target_as_zig_does(tmp_path):
    echo = tmp_path / "echo.py"
    echo.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    prog = tmp_path / "zigcc.py"
    # Zig stood in for by Python running echo.py (as "zig cc" would be run).
    prog.write_text(source_build._ZIG_PROGRAM.format(zig=sys.executable, sub=str(echo),
                                                     as_=False), encoding="utf-8")

    def args(*given: str) -> list[str]:
        out = subprocess.run([sys.executable, str(prog), *given], capture_output=True,
                             text=True, check=True)
        return json.loads(out.stdout)

    assert args("--target=x86_64-pc-windows-gnu", "-c", "a.c") == [
        "-target", "x86_64-windows-gnu", "-c", "a.c"]
    assert args("-target", "x86_64-pc-windows-gnu", "-O2") == [
        "-target", "x86_64-windows-gnu", "-O2"]
    assert args("--target", "x86_64-windows-gnu") == ["-target", "x86_64-windows-gnu"]
    assert args("-I", "x y", "-DX=1") == ["-I", "x y", "-DX=1"]


# Zig's as is given MinGW dlltool's call of GNU as as Zig's cc assembling for x86-64 Windows,
# without GNU as's word-size switch; MinGW's dlltool (rust-mingw's) is the one rustc finds.
def test_the_zig_as_is_given_what_zigs_cc_takes(tmp_path):
    echo = tmp_path / "echo.py"
    echo.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    prog = tmp_path / "as.py"
    prog.write_text(source_build._ZIG_PROGRAM.format(zig=sys.executable, sub=str(echo),
                                                     as_=True), encoding="utf-8")
    out = subprocess.run([sys.executable, str(prog), "--64", "-o", "dh.o", "dh.s"],
                         capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == ["-c", "-x", "assembler", "-target", "x86_64-windows-gnu",
                                      "-o", "dh.o", "dh.s"]
    assert source_build.WINDOWS_ZIG_PROGRAMS == {"as": "cc"}
    assert "dlltool" not in source_build.WINDOWS_ZIG_PROGRAMS


@pytest.mark.skipif(sys.platform != "win32", reason="Windows programs")
def test_on_windows_the_zig_programs_are_programs(tmp_path):
    echo = tmp_path / "echo.py"
    echo.write_text("import sys\nprint(' '.join(sys.argv[1:]))\n", encoding="utf-8")
    exe = tmp_path / "cc.exe"
    source_build._zig_program(exe, Path(sys.executable), str(echo))
    out = subprocess.run([str(exe), "--target=x86_64-pc-windows-gnu", "-c"],
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "-target x86_64-windows-gnu -c"


# ------------------------------------------------------------------ its runs on Windows


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' PATH and git")
def test_on_windows_its_jail_has_the_system_s_shell_and_git():
    from adapters._shared.jail_path import git_folder, jail_path

    path = jail_path(Path("b"), Path("p"), git=True).split(os.pathsep)
    assert path[:2] == ["b", "p"]
    runner = (ADAPTER / "runner.py").read_text(encoding="utf-8")
    assert runner.count("jail_path(bin_dir, program.parent, git=True)") == 2
    assert runner.count("*git_folder()") == 2
    assert all(str(f) in path for f in git_folder())


def test_the_reviews_working_copy_link_is_a_folder_link(tmp_path):
    sys.path.insert(0, str(ADAPTER / "shim"))
    try:
        import haskap_ralph_review as review
    finally:
        sys.path.remove(str(ADAPTER / "shim"))
    target = tmp_path / "ws"
    target.mkdir()
    (target / "a.txt").write_text("x", encoding="utf-8")
    link = tmp_path / "working-copy"
    review.link_folder(target, link)
    assert (link / "a.txt").read_text(encoding="utf-8") == "x"
    # (A junction on Windows: no privilege needed, and reading it is reading the folder.)
    assert os.path.realpath(link) == os.path.realpath(target)
    if sys.platform == "win32":
        assert os.path.isjunction(link)
        # Made by the file system's own call, not _winapi.CreateJunction, which asks for a
        # privilege a jail's token cannot take; a link that cannot be made is not left behind.
        src = (ADAPTER / "shim" / "haskap_ralph_review.py").read_text(encoding="utf-8")
        assert "CreateJunction(" not in src and "0x000900A4" in src
        with pytest.raises(OSError):
            review.junction(target, tmp_path / "no-such-folder" / "link")


# ------------------------------------------------------------------ the built ralph.exe


def _ralph() -> Path:
    if install.platform_key() != "windows-x64":
        pytest.skip("Ralph's own Windows build is only for Windows x64")
    inst = install.installed(_entry())
    if inst is None:
        pytest.skip("Ralph Orchestrator is not installed here")
    return inst / "ralph.exe"


# Runs ralph.exe with ``args`` in ``cwd``, its environment Windows' own and nothing of the
# person's; returns the finished process.
def _run(cwd: Path, *args: str, timeout: int = 120, **kw) -> subprocess.CompletedProcess:
    env = {k: os.environ[k] for k in ("SystemRoot", "SYSTEMROOT", "windir", "PATHEXT", "TEMP",
                                      "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")
           if k in os.environ}
    env.update(PATH=os.environ.get("PATH", ""), RALPH_NO_UPDATE_CHECK="1", NO_COLOR="1",
               HOME=str(cwd.parent / "home"))
    return subprocess.run([str(_ralph()), *args], cwd=cwd, env=env, capture_output=True,
                          check=False, text=True, encoding="utf-8", errors="replace", timeout=timeout, **kw)


def _project(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "home").mkdir()
    git = shutil.which("git")
    if git:
        subprocess.run([git, "init", "-q", str(ws)], check=True)
    return ws


def test_the_built_ralph_runs_as_its_own_version():
    out = subprocess.run([str(_ralph()), "--version"], capture_output=True, text=True,
                         check=True, env={**os.environ, "RALPH_NO_UPDATE_CHECK": "1"})
    assert out.stdout.strip() == "ralph 2.12.0"
    assert (_ralph().parent / "LICENSE").read_bytes() == (SOURCE / "LICENSE").read_bytes()


# Its task list and memories are files it locks (flock on Linux; a byte-range lock on
# Windows): both work, where upstream's own non-Unix code refuses them.
def test_the_built_ralph_keeps_tasks_and_memories(tmp_path):
    ws = _project(tmp_path)
    added = _run(ws, "tools", "task", "add", "Write the tests")
    assert added.returncode == 0, added.stderr
    listed = _run(ws, "tools", "task", "list")
    assert listed.returncode == 0 and "Write the tests" in listed.stdout, listed
    mem = _run(ws, "tools", "memory", "add", "div rounds down", "--type", "pattern")
    assert mem.returncode == 0, mem.stderr
    shown = _run(ws, "tools", "memory", "list")
    assert shown.returncode == 0 and "div rounds down" in shown.stdout, shown


# A stand-in agent (Ralph's custom backend): writes its pid, then waits.
SLEEPER = """import os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
time.sleep(600)
"""


# Signals process ``pid`` as unix_nix.rs's kill does for one that listens for ``signal``: sets
# its named event (False when it does not listen).
def _signal(pid: int, signal: int) -> bool:
    import ctypes

    k = ctypes.windll.kernel32
    k.OpenEventW.restype = ctypes.c_void_p
    h = k.OpenEventW(0x2, 0, f"Local\\haskap-unix-signal-{pid}-{signal}")
    if not h:
        return False
    k.SetEvent(ctypes.c_void_p(h))
    k.CloseHandle(ctypes.c_void_p(h))
    return True


# Returns: Whether process ``pid`` is still running.
def _running(pid: int) -> bool:
    import ctypes

    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, 0, pid)
    if not h:
        return False
    code = ctypes.c_ulong(0)
    k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return code.value == 259


# Starts ``ralph run`` in a new project whose one hat runs SLEEPER; returns (the process, the
# project, the agent's pid file) once the agent is running and its loop holds the lock.
def _loop(tmp_path: Path):
    ws = _project(tmp_path)
    agent = tmp_path / "agent.py"
    agent.write_text(SLEEPER, encoding="utf-8")
    pid_file = tmp_path / "agent.pid"
    cfg = ws / "ralph.yml"
    cfg.write_text(json.dumps({
        "cli": {"backend": "custom", "command": sys.executable.replace("\\", "/"),
                "args": ["-I", str(agent).replace("\\", "/"), str(pid_file).replace("\\", "/")],
                "prompt_mode": "arg"},
        "event_loop": {"max_iterations": 1, "completion_promise": "DONE"}}), encoding="utf-8")
    (ws / "PROMPT.md").write_text("Wait.\n", encoding="utf-8")
    env = {k: os.environ[k] for k in ("SystemRoot", "SYSTEMROOT", "windir", "PATHEXT", "TEMP",
                                      "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")
           if k in os.environ}
    env.update(PATH=os.environ.get("PATH", ""), RALPH_NO_UPDATE_CHECK="1", NO_COLOR="1",
               HOME=str(tmp_path / "home"))
    log = (tmp_path / "ralph.log").open("w", encoding="utf-8")
    proc = subprocess.Popen([str(_ralph()), "run", "-c", "ralph.yml", "--autonomous",
                             "--skip-preflight"], cwd=ws,
                            env=env, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and not (pid_file.is_file() and pid_file.read_text()):
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    log.close()
    assert pid_file.is_file(), (tmp_path / "ralph.log").read_text(encoding="utf-8")
    return proc, ws, int(pid_file.read_text())


# Its loop lock (a locked file) names the running loop; loops list shows it; SIGTERM reaches
# it (as a listening process, through Haskap's signal) and it ends its agent's process group
# (the agent's tree) on the way out, as on Linux.
def test_the_built_ralph_stops_on_sigterm_and_ends_its_agent(tmp_path):
    proc, ws, agent = _loop(tmp_path)
    try:
        lock = json.loads((ws / ".ralph" / "loop.lock").read_text(encoding="utf-8"))
        assert lock["pid"] == proc.pid
        # loops list finds its process alive: by its registry entry, else by the lock (the
        # primary loop).
        reg = ws / ".ralph" / "loops.json"
        ids = [x["id"] for x in (json.loads(reg.read_text(encoding="utf-8"))["loops"]
                                 if reg.is_file() else []) if x["pid"] == proc.pid]
        listed = _run(ws, "loops", "list", "--json")
        assert listed.returncode == 0, listed
        assert [(r["id"], r["status"]) for r in json.loads(listed.stdout)] == [
            ((ids or ["(primary)"])[0], "running")]
        assert _running(agent)
        assert _signal(proc.pid, 15)
        proc.wait(timeout=60)
        deadline = time.monotonic() + 20
        while _running(agent) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _running(agent)
    finally:
        if proc.poll() is None:
            proc.kill()
        if _running(agent):
            subprocess.run(["taskkill", "/F", "/PID", str(agent)], capture_output=True, check=False)


# loops stop --force: SIGKILL, which Haskap's kill does as Windows ends a process, its exit
# status carrying the signal.
def test_the_built_ralph_force_stops_its_loop(tmp_path):
    proc, ws, agent = _loop(tmp_path)
    try:
        stopped = _run(ws, "loops", "stop", "--force")
        assert stopped.returncode == 0, stopped.stderr
        assert proc.wait(timeout=30) == 0x4853_5300 | 9
    finally:
        if proc.poll() is None:
            proc.kill()
        if _running(agent):
            subprocess.run(["taskkill", "/F", "/PID", str(agent)], capture_output=True, check=False)
