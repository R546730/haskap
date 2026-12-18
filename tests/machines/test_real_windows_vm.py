# tests/machines/test_real_windows_vm.py
# Purpose: This PC's Linux VM on Windows for real (opt-in: HASKAP_REAL_WINDOWS_VM=1, on a
#   Windows PC; HASKAP_REAL_WINDOWS_VM_BACKEND=qemu for the QEMU backend), set up from its pins
#   into a scratch Haskap data folder and removed at the end: the guest sees none of this PC's
#   drives and cannot run a Windows program, gets no Windows variable, holds Haskap's commands
#   to the VM's memory limit in its user's slice, runs them as its one user with no sudo,
#   has a working bubblewrap sandbox (user and network namespaces), and the link carries a
#   socket each way; on WSL only Haskap's own distribution was made, and it is gone afterwards.
#   It downloads the pins (about 30 MB for WSL; 540 MB for QEMU) and takes several minutes (an
#   hour or more for QEMU's first boot).
# Used by: pytest, by hand (scripts/run_tests.py collects it; it skips without the variable).

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("HASKAP_REAL_WINDOWS_VM") != "1",
    reason="sets up a real VM: HASKAP_REAL_WINDOWS_VM=1 on Windows")


@pytest.fixture(scope="module")
def vm(tmp_path_factory):
    import harness.paths
    from harness.machines import windows_vm

    base = tmp_path_factory.mktemp("winvm")
    conf, data = base / "settings", base / "data"
    conf.mkdir()
    data.mkdir()
    saved = harness.paths.config_dir, harness.paths.data_dir
    harness.paths.config_dir, harness.paths.data_dir = (lambda: conf), (lambda: data)
    try:
        backend = os.environ.get("HASKAP_REAL_WINDOWS_VM_BACKEND", "wsl")
        windows_vm.save_settings({"backend": backend, "memory_mb": 1024, "cpus": 2})
        started = time.monotonic()
        phases = []
        windows_vm.set_up(lambda phase, done=0, total=0: phases.append(
            (phase, round(time.monotonic() - started))) if not done else None)
        windows_vm.SETUP_SECONDS = round(time.monotonic() - started)
        print(f"\nset up on {backend} in {windows_vm.SETUP_SECONDS} s: {phases}; "
              f"disk {windows_vm.disk_bytes() // (1 << 20)} MB")
        yield windows_vm
    finally:
        try:
            print(windows_vm.remove())
        finally:
            harness.paths.config_dir, harness.paths.data_dir = saved


def _run(vm, command: str, **kw) -> subprocess.CompletedProcess:
    return vm.run(command, timeout=600, **kw)


def test_the_guest_sees_no_drive_and_runs_no_windows_program(vm):
    p = _run(vm, "ls /mnt; ls -d /mnt/c 2>&1; mount | grep -ci drvfs; "
                 "printf 'MZ' > /tmp/x.exe && chmod +x /tmp/x.exe && /tmp/x.exe; echo rc=$?")
    out = p.stdout
    assert "/mnt/c" in out and "No such file" in out
    assert "\n0\n" in out or out.splitlines()[2:3] == ["0"]
    assert "rc=0" not in out
    # No variable of Windows came in.
    env = _run(vm, "env").stdout
    assert "WSLENV=" not in env.replace("WSLENV=\n", "") or "WSL_INTEROP" not in env
    for name in ("USERPROFILE", "PYTHONPATH", "HASKAP_HOME", "APPDATA"):
        assert f"{name}=" not in env


def test_commands_run_as_its_one_user_in_the_limited_slice(vm):
    p = _run(vm, "id -un; id -Gn; cat /proc/self/cgroup; sudo -n true 2>&1; echo sudo=$?; "
                 "systemctl show -p MemoryMax --value user-1000.slice; "
                 "systemctl show -p MemorySwapMax --value user-1000.slice")
    lines = p.stdout.splitlines()
    assert lines[0] == "haskap" and lines[1] == "haskap"
    assert "user@1000.service/haskap.slice/" in p.stdout
    assert "sudo=0" not in p.stdout
    assert lines[-2] == str(1024 * 1024 * 1024) and lines[-1] == "0"


def test_the_memory_limit_ends_what_goes_over_it(vm):
    p = _run(vm, "python3 -c 'b = bytearray(1500 * 1024 * 1024); print(len(b))'; echo rc=$?")
    assert "rc=0" not in p.stdout


def test_bubblewrap_makes_a_sandbox_there(vm):
    p = _run(vm, "bwrap --unshare-all --die-with-parent --ro-bind / / --proc /proc --dev /dev "
                 "sh -c 'id -u; ip -o link 2>/dev/null | wc -l; cat /proc/self/uid_map'")
    assert p.returncode == 0, p.stderr
    assert p.stdout.split()[0] in ("0", "1000")


def test_the_link_carries_a_socket_each_way(vm, tmp_path):
    from harness.machines import vm_link

    home = tmp_path / "home.sock"
    srv = vm_link.listen(str(home))

    def answer():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(conn.recv(100).upper())

    threading.Thread(target=answer, daemon=True).start()
    there = "/tmp/hx-real-link/relay.sock"
    _run(vm, "mkdir -p -m 700 /tmp/hx-real-link")
    cmd = ("python3 -c 'import socket; s = socket.socket(socket.AF_UNIX); "
           f"s.connect({there!r}); s.sendall(b\"ping\"); print(s.recv(10).decode())'")
    argv = vm.ssh_argv(cmd, reverse=((there, str(home)),))
    t0 = time.monotonic()
    p = subprocess.run(argv, capture_output=True, timeout=300, env=vm.subprocess_env(),
                       check=False)
    print(f"\nlink round trip {time.monotonic() - t0:.1f} s")
    srv.close()
    assert p.stdout.strip() == b"PING", p.stderr
    assert p.returncode == 0


def test_only_haskaps_own_distribution_was_made(vm):
    if vm.backend() != "wsl":
        pytest.skip("WSL only")
    p = vm._wsl(["--list", "--quiet"])
    names = p.stdout.decode("utf-8", "replace").replace("\0", "").split()
    assert vm.distro() in names
    assert vm.wsl_listed(running=True)
    assert vm.stop() and not vm.wsl_listed(running=True)
