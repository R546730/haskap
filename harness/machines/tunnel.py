# harness/machines/tunnel.py
# Purpose: The SSH connections Haskap makes to a machine: the tunnel from a port on this PC's
#   loopback to the machine's Incus API on its own loopback (so no port is opened there), the
#   reverse tunnels a step's instance reaches this PC's services through (its model requests
#   through Haskap's proxy, the command check, a browser's relay), and a single command (reading
#   the join file, the machine's facts). Every one is the system's ssh, logged in by the
#   person's own SSH agent (Haskap never holds a private key), with the machine's host keys
#   pinned in Haskap's own known-hosts file when it was added (StrictHostKeyChecking, no other
#   known-hosts file, never updated), no ssh configuration file, no agent or X forwarding, and
#   killed when the thread that started it ends. This PC's Linux VM (harness.machines.kvm_vm)
#   is the one exception to the agent: it is logged in to by its own key alone. On Windows the
#   same connections are Windows' own OpenSSH client (System32\OpenSSH, ssh_program) with the
#   same options ("none" where a POSIX system names /dev/null), the person's agent its own
#   (Windows' ssh-agent service), and the same pinned keys checked the same way.
# Used by: harness.machines.{join,placement,setup}, tests/machines.

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from harness.machines.registry import MachineError
from harness.runtime import file_lock
from harness.runtime.language import kept
from harness.ui.words import saying

CONNECT_TIMEOUT = 10
# How long a new tunnel may take to accept on its local port.
READY_WAIT = 20.0

# A wrapper that makes the program it execs receive SIGKILL when the thread that started it
# ends (PR_SET_PDEATHSIG, kept across exec); if this process is already gone before it took
# hold, nothing starts.
_DIE_WITH_PARENT = (
    "import ctypes, os, signal, sys\n"
    "ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)\n"
    "if os.getppid() != int(sys.argv[1]):\n    sys.exit(1)\n"
    "os.execvp(sys.argv[2], sys.argv[2:])\n")


# Returns: Haskap's own known-hosts file for machines (made empty, 0600, when missing).
def known_hosts() -> Path:
    from harness.paths import config_dir

    p = config_dir() / "machines_known_hosts"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.touch(mode=0o600)
    return p


# Returns: ssh's name for ``host`` on ``port`` in a known-hosts file.
def host_name(host: str, port: int) -> str:
    return host if int(port) == 22 else f"[{host}]:{int(port)}"


# Returns: The known-hosts lines for ``host``/``port`` in the person's own known-hosts file
#   (``theirs``, default ~/.ssh/known_hosts): the keys they accepted when they logged in to it
#   themselves, which Haskap pins.
# Errors: MachineError when it has none (they have not logged in to it with ssh yet).
def their_keys(host: str, port: int, theirs: Path | None = None) -> list[str]:
    theirs = theirs or Path.home() / ".ssh" / "known_hosts"
    name = host_name(host, port)
    lines: list[str] = []
    keygen = ssh_program("ssh-keygen")
    if theirs.is_file() and shutil.which(keygen, path=subprocess_env()["PATH"]):
        p = subprocess.run([keygen, "-F", name, "-f", str(theirs)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=15, env=subprocess_env(), check=False)
        lines = [ln.strip() for ln in p.stdout.splitlines()
                 if ln.strip() and not ln.startswith("#")]
    if not lines:
        raise MachineError(
            "Your SSH has no saved key for {name}. Log in to it once yourself (ssh -p {port} "
            "you@{host}) and check its fingerprint, then add it here: Haskap uses the key you "
            "accepted.", name=name, port=str(port), host=host)
    # A hashed line's name is not readable: it is written again under the plain name.
    return [f"{name} {' '.join(ln.split()[1:])}" for ln in lines]


# Pins ``lines`` for ``host``/``port`` in Haskap's file (replacing earlier ones for it).
def pin(host: str, port: int, lines: list[str]) -> None:
    f = known_hosts()
    name = host_name(host, port)
    keep = [ln for ln in f.read_text(encoding="utf-8").splitlines() if ln.split(" ", 1)[0] != name]
    tmp = f.with_name(f.name + ".new")
    tmp.write_text("".join(f"{ln}\n" for ln in [*keep, *lines]), encoding="utf-8")
    os.chmod(tmp, 0o600)
    file_lock.replace(tmp, f)


# Removes the pinned keys of ``host``/``port``.
def unpin(host: str, port: int) -> None:
    pin(host, port, [])


# Returns: The environment ssh runs with: the system PATH, HOME, a fixed locale, and the
#   person's SSH agent (SSH_AUTH_SOCK), nothing else, passed through run_env.subprocess_env
#   (which strips any credential).
def subprocess_env() -> dict[str, str]:
    from harness.runtime import run_env

    if sys.platform == "win32":
        return _windows_env()
    out = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8"}
    if os.environ.get("SSH_AUTH_SOCK"):
        out["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    env = run_env.subprocess_env(base=out, harness_tools=False)
    return {k: v for k, v in env.items() if k in (*out, "PATH")}


# Returns: On Windows, the environment ssh runs with there: Windows' own folders on PATH (its
#   OpenSSH client among them), the person's profile folders (where ssh finds ~/.ssh and the
#   agent service's pipe by default), the person's own agent when they named one
#   (SSH_AUTH_SOCK), nothing else, passed through run_env.subprocess_env (which
#   strips any credential).
def _windows_env() -> dict[str, str]:
    from harness.runtime import run_env

    root = os.environ.get("SystemRoot", r"C:\Windows")
    out = {"SystemRoot": root, "windir": root,
           "PATH": os.pathsep.join([str(Path(root) / "System32"),
                                    str(Path(root) / "System32" / "OpenSSH"), root])}
    for k in ("USERPROFILE", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
              "USERNAME", "SystemDrive", "ProgramData", "SSH_AUTH_SOCK"):
        if os.environ.get(k):
            out[k] = os.environ[k]
    env = run_env.subprocess_env(base=out, harness_tools=False)
    return {k: v for k, v in env.items() if k in (*out, "PATH")}


# Returns: The OpenSSH program ``name`` (ssh, ssh-keygen): on Windows its own client's
#   (System32\OpenSSH\<name>.exe, whether or not it is there), elsewhere the name, found on
#   subprocess_env's PATH.
def ssh_program(name: str = "ssh") -> str:
    if sys.platform == "win32":
        return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH"
                   / f"{name}.exe")
    return name


# Returns: The ssh options every connection to a machine has. (No configuration file and no
#   known-hosts file but Haskap's: /dev/null for none, "none" on Windows, which has no
#   /dev/null; there the file's path quoted, with forward slashes, since ssh reads the option
#   as a list of files split at spaces, and a Windows profile's path may hold one.)
def options() -> list[str]:
    windows = sys.platform == "win32"
    null = "none" if windows else "/dev/null"
    hosts = (f'"{known_hosts().as_posix()}"' if windows else str(known_hosts()))
    return ["-F", null,
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={hosts}", "-o", f"GlobalKnownHostsFile={null}",
            "-o", "UpdateHostKeys=no", "-o", "PasswordAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no", "-o", "ForwardAgent=no",
            "-o", "ForwardX11=no", "-o", "ControlMaster=no", "-o", "ControlPath=none",
            "-o", f"ConnectTimeout={CONNECT_TIMEOUT}", "-o", "ServerAliveInterval=3",
            "-o", "ServerAliveCountMax=3", "-o", "ExitOnForwardFailure=yes",
            "-o", "StreamLocalBindMask=0177", "-o", "StreamLocalBindUnlink=yes"]


# Returns: The ssh argv for machine ``m``: ``local`` (port here, address there) tunnels,
#   ``reverse`` (socket there, socket here) tunnels, and ``command`` run there (none: -N).
def argv(m: dict, *, local: tuple[tuple[int, str], ...] = (),
         reverse: tuple[tuple[str, str], ...] = (), command: str | None = None) -> list[str]:
    ssh = m.get("ssh") or {}
    out = [ssh_program(), *options()]
    if m.get("vm") == "kvm":
        # This PC's Linux VM (harness.machines.kvm_vm): its own login key alone, never the
        # person's agent, and its host key pinned under its alias, whatever loopback port.
        from harness.machines import kvm_vm

        out += kvm_vm.ssh_options()
    out += ["-p", str(int(ssh["port"])), "-l", str(ssh["user"])]
    for port, there in local:
        out += ["-L", f"127.0.0.1:{int(port)}:{there}"]
    for there, here in reverse:
        out += ["-R", f"{there}:{here}"]
    if command is None:
        out.append("-N")
    # After "--", so a destination is never read as an option, even from a file edited by hand.
    out += ["--", str(ssh["host"])]
    if command is not None:
        out.append(command)
    return out


# Returns: ``cmd`` wrapped so it is killed when the thread that started it ends. On Windows,
#   which has no parent-death signal, ``cmd`` itself: a command's ssh ends with the command, and
#   a session's when its input is closed or its connection drops (harness.machines.vm_link's
#   client ends it with the session).
# Errors: MachineError when ssh is not installed.
def dies_with_parent(cmd: list[str]) -> list[str]:
    if sys.platform == "win32":
        if not Path(cmd[0]).is_file():
            raise MachineError("Windows' OpenSSH client is not installed on this PC (Settings, "
                               "System, Optional features: OpenSSH Client)")
        return list(cmd)
    if not shutil.which(cmd[0], path=subprocess_env()["PATH"]):
        raise MachineError("ssh is not installed on this PC (Ubuntu: the openssh-client "
                           "package)")
    return [sys.executable, "-I", "-S", "-c", _DIE_WITH_PARENT, str(os.getpid()), *cmd]


# Runs ``command`` on machine ``m``.
# Returns: The CompletedProcess (text).
# Errors: MachineError when it could not connect (the reason in plain words).
def run(m: dict, command: str, *, timeout: float = 60.0, input: str | None = None
        ) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(dies_with_parent(argv(m, command=command)), input=input,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=subprocess_env(),
                           check=False)
    except subprocess.TimeoutExpired:
        raise MachineError("The machine did not answer in time.") from None
    if p.returncode == 255:
        raise MachineError(reason(p.stderr))
    return p


# Returns: Why an ssh connection failed, in the person's words: its English, keeping its saying
#   (language.kept), so the page says it in the person's language.
def reason(stderr: str) -> str:
    e = stderr or ""
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in e or "Host key verification failed" in e:
        return kept(saying("The machine's SSH key is not the one Haskap pinned, so nothing was "
                           "sent. If you know why it changed, remove the machine and add it "
                           "again."))
    if "Permission denied" in e:
        return kept(saying("The machine refused your SSH key. Check that your SSH agent holds a "
                           "key it accepts (ssh-add -l)."))
    if "Connection refused" in e:
        return kept(saying("Nothing accepted SSH on that port."))
    if "Could not resolve hostname" in e:
        return kept(saying("That machine's name does not resolve from this PC."))
    if "No route to host" in e or "Network is unreachable" in e:
        return kept(saying("There is no network route to that machine."))
    if "timed out" in e:
        return kept(saying("The machine did not answer in time."))
    if "forwarding" in e.lower():
        return kept(saying("The machine's SSH server refused a tunnel (it must allow TCP and Unix "
                           "socket forwarding: AllowTcpForwarding, AllowStreamLocalForwarding)."))
    last = [x for x in e.strip().splitlines() if x][-1:]
    if not last:
        return kept(saying("The connection failed: no reason given"))
    return kept(saying("The connection failed: {why}", why=last[0][:200]))


# An open tunnel to a machine's Incus API: a local port on this PC's loopback forwarded to the
# machine's own loopback API, plus any reverse tunnels; closed (ssh ended) by ``close``.
class Tunnel:

    def __init__(self, m: dict, *, port: int, there: str,
                 reverse: tuple[tuple[str, str], ...] = ()) -> None:
        self.m, self.port, self.there, self.reverse = m, int(port), there, tuple(reverse)
        self.proc: subprocess.Popen | None = None

    # Returns: The ssh argv this tunnel runs.
    def argv(self) -> list[str]:
        return argv(self.m, local=((self.port, self.there),), reverse=self.reverse)

    # Starts it and waits until its local port accepts.
    # Errors: MachineError when ssh ends first or the port does not accept in READY_WAIT.
    def open(self, *, wait: float = READY_WAIT) -> Tunnel:
        self.proc = subprocess.Popen(dies_with_parent(self.argv()), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     env=subprocess_env())
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                err = (self.proc.stderr.read() or b"").decode("utf-8", "replace")
                raise MachineError(reason(err))
            if accepts(self.port):
                return self
            time.sleep(0.1)
        self.close()
        raise MachineError("The tunnel to the machine did not open in time.")

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=5)
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def __enter__(self) -> Tunnel:  # noqa: PYI034 - open() returns this tunnel
        return self.open() if self.proc is None else self

    def __exit__(self, *exc) -> None:
        self.close()


# Returns: Whether something accepts on ``port`` of this PC's loopback.
def accepts(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", int(port)))
            return True
        except OSError:
            return False
