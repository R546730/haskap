# tests/installation/test_own_git.py
# Purpose: Checks that where this computer's git is too old Haskap runs its own git build, and that setup says so truthfully;
#   on Windows, that its own git is the pinned MinGit, installed checked and whole, and found after a recent Git for Windows.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins: the "computer's git" is a script on PATH that reports an old version; "Haskap's own
# git" is a script in the toolchains folder with the pinned marker. Both run the real git for
# anything but --version and log what they ran. Nothing is downloaded or built. The Windows
# (MinGit) cases run on any computer: the platform is stubbed (own_git._windows,
# toolchains.platform_tag, sys.platform), the download is a zip made here and served by a
# stand-in urlopen, and the program in it is never run (its --version answer is stubbed).

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import install, setup_cli
from harness.runtime import host_git, own_git, toolchain_install, toolchains

ROOT = Path(__file__).resolve().parents[2]
REAL_GIT = shutil.which("git")
# Haskap's own git is built from source with make where the computer's is too old: Linux and
# macOS. Windows runs Git for Windows as it is, and its stand-ins here are shell scripts.
POSIX_BUILD = pytest.mark.skipif(sys.platform == "win32",
                                 reason="Haskap's own git is built from source (make) on Linux "
                                        "and macOS only; Windows has no such build")


# Writes a git stand-in at path that answers --version with "git version <says>" and logs every
# other call to log before running the real git.
def _git_script(path: Path, says: str, log: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "git version {says}"; '
                    f'exit 0; fi\necho "$@" >> {log}\nexec {REAL_GIT} "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


# Puts a computer's git reporting `says` first on PATH and the toolchains in tmp_path.
# Returns: the log of the computer's git.
def _old_computer_git(tmp_path: Path, monkeypatch, says: str = "2.43.0") -> Path:
    log = tmp_path / "computer-git.log"
    bin_dir = _git_script(tmp_path / "bin" / "git", says, log).parent
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    return log


# Installs a stand-in of Haskap's own git (reporting `says`) where own_git looks for it, with the
# pinned marker unless marker is given. Returns: its log.
def _own_git(tmp_path: Path, says: str | None = None, marker: str | None = None) -> Path:
    decl = own_git.declared()
    home = own_git.home_dir()
    log = tmp_path / "own-git.log"
    _git_script(home / "bin" / "git", says or decl["version"], log)
    (home / toolchains.MARKER).write_text((marker or decl["sha256"]) + "\n", encoding="utf-8")
    return log


# Returns: a repository with one commit.
def _repo(path: Path) -> Path:
    path.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                  "commit", "-q", "--allow-empty", "-m", "one"]):
        subprocess.run([REAL_GIT, "-C", str(path), *args], check=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(path)})
    return path


# An old computer git (Ubuntu 24.04's 2.43.0) is never run once Haskap's own git is built: every
# git call, confined ones too, runs the pinned build, and the git line says which git and why.
@POSIX_BUILD
def test_an_old_computer_git_makes_haskap_run_its_own_build(tmp_path, monkeypatch):
    computer = _old_computer_git(tmp_path, monkeypatch)
    repo = _repo(tmp_path / "copy")
    with pytest.raises(host_git.GitUnsafe, match="2.43.0"):
        host_git.run(repo, "rev-parse", "HEAD")
    c = next(x for x in install.components() if x.id == "git")
    assert (c.state, c.installable) == ("missing", True)
    pinned = own_git.declared()["version"]
    assert c.detail.startswith(f"Too old (2.43.0); Haskap builds its own git {pinned}"), c.detail
    own = _own_git(tmp_path)
    assert host_git.run(repo, "rev-parse", "HEAD").returncode == 0
    assert host_git.run_confined(repo, "status", writable=[repo]).returncode == 0
    # A read scope that hides the toolchains (an agent's) still lets it run Haskap's git.
    hidden = host_git.run_confined(repo, "log", "--oneline", hidden=[str(tmp_path / "toolchains")])
    assert hidden.returncode == 0 and "one" in hidden.stdout, hidden.stderr
    assert own.read_text(encoding="utf-8").count("rev-parse") == 1 and "status" in own.read_text(encoding="utf-8")
    assert not computer.exists(), f"the old git ran: {computer.read_text(encoding="utf-8")}"
    c = next(x for x in install.components() if x.id == "git")
    assert c.state == "ready"
    assert install.report([c]).startswith(
        f"  ok  git {pinned}, Haskap's own (this computer's git 2.43.0 is too old)")


# Haskap's own build is still version-checked, and counts only with the pinned marker: a build
# reporting an old version, or one without the marker, is never run.
@POSIX_BUILD
@pytest.mark.parametrize("says, marker", [("2.44.0", None), (None, "0" * 64)])
def test_haskaps_own_git_is_still_checked(tmp_path, monkeypatch, says, marker):
    computer = _old_computer_git(tmp_path, monkeypatch)
    own = _own_git(tmp_path, says=says, marker=marker)
    repo = _repo(tmp_path / "copy")
    with pytest.raises(host_git.GitUnsafe):
        host_git.run(repo, "rev-parse", "HEAD")
    assert not own.exists() and not computer.exists()
    assert next(x for x in install.components() if x.id == "git").state == "missing"


# `harness setup run` builds Haskap's own git before anything else, even with --required-only,
# saying why, and then reports it ready; a recent computer git is left alone (nothing built).
@POSIX_BUILD
def test_setup_builds_haskaps_own_git_first_and_says_why(tmp_path, monkeypatch, capsys):
    _old_computer_git(tmp_path, monkeypatch)
    asked: list[str] = []

    # Stand-in for install_component: "builds" the own git.
    def build(cid, **_kw):
        asked.append(cid)
        _own_git(tmp_path)
        return True, "git built (stand-in)"

    monkeypatch.setattr(install, "install_component", build)
    args = SimpleNamespace(port=None, no_browser=True, no_start=True, required_only=True,
                           restart=False)
    assert setup_cli._run(args) == 0
    out = capsys.readouterr().out
    assert asked == ["git"]
    assert "git (Every run works in a git copy): Too old (2.43.0); Haskap builds its own git" in out
    assert "ok  git " + own_git.declared()["version"] + ", Haskap's own" in out
    # A computer git recent enough: nothing is built and it is the git that runs.
    shutil.rmtree(own_git.home_dir())
    _old_computer_git(tmp_path / "new", monkeypatch, says="2.45.1")
    asked.clear()
    assert setup_cli._run(args) == 0
    assert asked == [] and host_git.git_binary() == str(tmp_path / "new" / "bin" / "git")


# ./setup.sh's MIN_GIT is host_git.MIN_VERSION.
def test_setup_sh_minimum_git_is_host_gits():
    line = next(x for x in (ROOT / "setup.sh").read_text(encoding="utf-8").splitlines()
                if x.startswith("MIN_GIT="))
    assert line == "MIN_GIT=" + ".".join(map(str, host_git.MIN_VERSION))


# On Debian and Ubuntu, ./setup.sh with a git older than MIN_GIT asks apt (through sudo) for
# the packages the pinned build needs that are not installed, and says why; a stand-in sudo
# records it and apt fails, so nothing else changes.
def test_setup_sh_installs_what_the_git_build_needs(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = tmp_path / "checkout"
    (root / "config").mkdir(parents=True)
    shutil.copy(ROOT / "setup.sh", root / "setup.sh")
    shutil.copy(ROOT / "config/toolchains.yaml", root / "config/toolchains.yaml")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "uname", "id", "dirname", "cat", "cut", "sort", "head", "awk", "curl",
                 "tar", "sha256sum", "ss", "bwrap", "python3", "mktemp", "mkdir", "mv", "rm",
                 "printf", "env", "apt-get", "gpgv", "cc", "c++", "grep", "realpath", "tr", "true"):
        found = shutil.which(name)
        if found:
            (bin_dir / name).symlink_to(found)
    _git_script(bin_dir / "git", "2.43.0", tmp_path / "git.log")
    # dpkg-query: make is installed, nothing else.
    (bin_dir / "dpkg-query").write_text('#!/bin/sh\n[ "$3" = make ] && printf "install ok '
                                        'installed"\nexit 0\n', encoding="utf-8")
    asked = tmp_path / "sudo-asked"
    (bin_dir / "sudo").write_text(f'#!/bin/sh\necho "$*" >> {asked}\n[ "$1" = -v ] && exit 0\n'
                                  'exit 1\n', encoding="utf-8")
    for name in ("dpkg-query", "sudo"):
        (bin_dir / name).chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh"), "--no-start"], cwd=tmp_path,
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                         env={"PATH": str(bin_dir), "HOME": str(tmp_path / "home"),
                              "TMPDIR": str(tmp_path)}, check=False)
    pinned = own_git.declared()["version"]
    assert f"git: 2.43.0 is older than 2.45.1, which Haskap needs; setup builds git {pinned}" \
        in out.stdout, out.stdout + out.stderr
    want = [p for p in own_git.declared()["build_packages"] if p != "make"]
    assert f"Installing {' '.join(want)} with apt" in out.stdout
    assert asked.read_text(encoding="utf-8").splitlines() == ["-v", "apt-get -o DPkg::Lock::Timeout=120 update -qq"]
    assert out.returncode == 1 and not (root / ".venv").exists()


# ---------------------------------------------------------------- Windows: MinGit


# Stubs this computer as a Windows PC on x64 for own_git and the pins, with the toolchains in
# tmp_path.
@pytest.fixture
def windows_pins(monkeypatch, tmp_path):
    monkeypatch.setattr(own_git, "_windows", lambda: True)
    monkeypatch.setattr(own_git, "_PIN", {})
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "win32-x64")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    for name in ("HASKAP_DESKTOP_CONTAINER", "HASKAP_NATIVE_DESKTOP"):
        monkeypatch.delenv(name, raising=False)


# Writes a zip at path holding members ({name: bytes}). Returns: its sha256.
def _zip(path: Path, members: dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Serves archive for every download (no mirror) and pins its sha256 as MinGit's; the program
# in it answers --version with says (default: the pinned version). Returns: the URLs fetched.
def _serve(monkeypatch, archive: Path, says: str | None = None) -> list[str]:
    decl = {**own_git.declared(), "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
    own_git._PIN["decl"] = decl
    served: list[str] = []

    # Stand-in for urlopen: the archive's bytes, as a context manager.
    def urlopen(url, timeout=None):
        served.append(url)
        return io.BytesIO(archive.read_bytes())

    # Stand-in for subprocess.run: what the program says to --version.
    def run(cmd, **_kw):
        assert cmd[1:] == ["--version"]
        return SimpleNamespace(stdout=f"git version {says or decl['version']}\n", returncode=0)

    monkeypatch.setattr(own_git.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(own_git, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(toolchain_install.mirror, "file_url", lambda _sha: "")
    monkeypatch.setattr(toolchain_install, "_inherit", lambda _dest: None)
    monkeypatch.setattr(host_git, "version_problem", lambda _path=None: "")
    return served


# Windows pins Git for Windows' own MinGit zip for each machine, at a version Haskap runs; Linux
# and macOS keep the source build's pin, and have no MinGit.
def test_windows_pins_mingit_for_each_machine(windows_pins, monkeypatch):
    decl = own_git.declared()
    assert decl["url"].startswith("https://github.com/git-for-windows/git/releases/download/")
    assert decl["url"].endswith("-64-bit.zip") and len(decl["sha256"]) == 64
    assert decl["binary"] == "cmd/git.exe" and not decl.get("unavailable")
    assert tuple(int(x) for x in decl["version"].split(".")[:3]) >= host_git.MIN_VERSION
    assert own_git.home_dir().name == f"mingit-{decl['version']}-win32-x64"
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "win32-arm64")
    own_git._PIN.clear()
    assert own_git.declared()["url"].endswith("-arm64.zip")
    for tag in ("linux-x64", "darwin-arm64"):
        monkeypatch.setattr(toolchains, "platform_tag", lambda tag=tag: tag)
        assert toolchains.declared()["mingit"]["unavailable"]
        assert toolchains.declared()["git"]["url"].endswith(".tar.xz")


# It is installed checked and whole: the program, its licence, the marker last; a confined git run
# may read its folder; once installed nothing is downloaded again.
def test_windows_installs_mingit_checked_and_whole(windows_pins, monkeypatch, tmp_path):
    archive = tmp_path / "MinGit.zip"
    _zip(archive, {"cmd/git.exe": b"MZ stand-in", "usr/bin/sh.exe": b"MZ", "LICENSE.txt": b"GPL"})
    served = _serve(monkeypatch, archive)
    assert own_git.binary() is None
    line = own_git.install()
    home = own_git.home_dir()
    assert own_git.binary() == home / "cmd" / "git.exe"
    assert (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == \
        own_git.declared()["sha256"]
    assert (home / "LICENSE.txt").read_bytes() == b"GPL"
    assert own_git.read_roots() == [str(home)]
    assert served == [own_git.declared()["url"]] and "sha256 checked" in line
    assert "is installed" in own_git.install() and len(served) == 1


# Nothing is installed from a download that is not the pinned one, holds a member outside its
# folder, or holds a git that says another version.
@pytest.mark.parametrize("case", ["digest", "escape", "version"])
def test_windows_refuses_a_mingit_that_is_not_the_pinned_one(windows_pins, monkeypatch,
                                                             tmp_path, case):
    archive = tmp_path / "MinGit.zip"
    members = {"cmd/git.exe": b"MZ stand-in"}
    if case == "escape":
        members["../outside.txt"] = b"no"
    _zip(archive, members)
    _serve(monkeypatch, archive, says="2.40.0" if case == "version" else None)
    if case == "digest":
        own_git._PIN["decl"] = {**own_git.declared(), "sha256": "0" * 64}
    with pytest.raises(toolchain_install.InstallError, match="refused"):
        own_git.install()
    assert not own_git.home_dir().exists() and own_git.binary() is None
    assert not (tmp_path / "toolchains" / "outside.txt").exists()


# On Windows a missing git, or a Git for Windows too old, is a required part setup installs
# (Haskap's own MinGit), so neither setup.ps1 nor the Windows app needs one installed first.
def test_windows_git_is_installable_where_there_is_none(windows_pins, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    # Stand-in for on_path on a PC with no git.
    def no_git():
        raise FileNotFoundError("git is not installed")

    monkeypatch.setattr(host_git, "on_path", no_git)
    c = install._git()
    assert c.required and c.state == "missing" and c.installable
    assert c.detail == "Not installed yet: setup installs it."
    monkeypatch.setattr(host_git, "on_path", lambda: "C:/Old/cmd/git.exe")
    monkeypatch.setattr(host_git, "_version_of", lambda _p: (2, 40, 0))
    c = install._git()
    assert c.state == "missing" and c.installable and "older than Haskap needs" in c.detail


# A Git for Windows on PATH that is recent enough comes before Haskap's MinGit (it has the bash
# a Bun build needs); MinGit runs where it is missing or too old. Linux and macOS keep running
# Haskap's own build first.
def test_windows_prefers_a_recent_git_for_windows_over_mingit(windows_pins, monkeypatch,
                                                              tmp_path):
    own = tmp_path / "mingit" / "cmd" / "git.exe"
    versions = {"C:/Git/cmd/git.exe": (2, 47, 1), "/usr/bin/git": (2, 47, 1)}
    monkeypatch.setattr(own_git, "binary", lambda: own)
    monkeypatch.setattr(host_git, "_version_of", lambda p: versions.get(str(p)))
    monkeypatch.setattr(host_git, "on_path", lambda: "C:/Git/cmd/git.exe")
    monkeypatch.setattr(sys, "platform", "win32")
    assert host_git._found() == "C:/Git/cmd/git.exe"
    versions["C:/Git/cmd/git.exe"] = (2, 40, 0)
    assert host_git._found() == str(own)

    # Stand-in for on_path on a PC with no git.
    def no_git():
        raise FileNotFoundError("git is not installed")

    monkeypatch.setattr(host_git, "on_path", no_git)
    assert host_git._found() == str(own)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(host_git, "on_path", lambda: "/usr/bin/git")
    assert host_git._found() == str(own)
