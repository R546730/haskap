# tests/platform/windows/test_windows_gpu.py
# Purpose: Checks the GPU in Windows' sandbox (harness.platform.windows.windows_gpu and where Haskap asks
#   it): why a run that asks for the GPU is refused (no hardware display adapter; for CUDA, no
#   NVIDIA one or no CUDA driver), an NVIDIA adapter with its driver being one CUDA may run on
#   (install.nvidia_here on Windows), the "gpu" need given on Windows where there is an adapter
#   (needs.windows_problem, its reason in every language's words), the broker's grant (the jail's
#   GPU group, windows_jail.GPU_MOUNT, for a run that asks, nothing for one that does not, a
#   refusal for one that requires it with none here), the jail's plan given it (recorded, with no
#   capability and no grant more), and on this PC: the adapters DXGI lists, and a jail of its own
#   (an AppContainer with no capability, no network) making a Direct3D 12 device on its GPU, a
#   compute queue the GPU signals a fence from, and DirectML's device, with nothing granted for
#   the GPU. CUDA itself runs only on a PC with an NVIDIA GPU: there the same check asks
#   CUDA's driver for its devices in the jail (skipped elsewhere, saying so).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.platform.windows import windows_gpu, windows_jail
from harness.runtime import jail

INTEL = windows_gpu.Adapter(name="Intel(R) Iris(R) Xe Graphics", vendor=windows_gpu.INTEL,
                            device=0x9A49, memory=128 << 20, luid=1)
NVIDIA = windows_gpu.Adapter(name="NVIDIA GeForce RTX 4070", vendor=windows_gpu.NVIDIA,
                             device=0x2786, memory=12 << 30, luid=2)


# Why a jail cannot be given the GPU: none listed; for CUDA, no NVIDIA adapter (its GPUs named)
# or no CUDA driver; nothing when there is one.
def test_a_gpu_is_refused_only_where_this_pc_has_none(monkeypatch):
    monkeypatch.setattr(windows_gpu, "cuda_driver", lambda: r"C:\Windows\System32\nvcuda.dll")
    assert "no hardware display adapter" in windows_gpu.problem([])
    assert windows_gpu.problem([INTEL]) == ""
    assert "not NVIDIA's (Intel(R) Iris(R) Xe Graphics)" in windows_gpu.problem([INTEL], cuda=True)
    assert windows_gpu.problem([INTEL, NVIDIA], cuda=True) == ""
    monkeypatch.setattr(windows_gpu, "cuda_driver", lambda: "")
    assert "nvcuda.dll is not in System32" in windows_gpu.problem([NVIDIA], cuda=True)
    assert not NVIDIA.cuda() and not INTEL.cuda()


# CUDA's driver is System32's nvcuda.dll, which NVIDIA's display driver installs.
def test_cudas_driver_is_system32s_nvcuda(monkeypatch, tmp_path):
    (tmp_path / "System32").mkdir()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    assert windows_gpu.cuda_driver() == ""
    (tmp_path / "System32" / "nvcuda.dll").write_bytes(b"")
    assert windows_gpu.cuda_driver() == str(tmp_path / "System32" / "nvcuda.dll")


# On Windows an NVIDIA GPU (for its CUDA environments) is an NVIDIA adapter with CUDA's driver.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own GPU check")
def test_an_nvidia_gpu_on_windows_is_an_nvidia_adapter_with_cudas_driver(monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(windows_gpu, "cuda_driver", lambda: "nvcuda.dll")
    for found, here in (([NVIDIA], True), ([INTEL], False), ([], False), ([INTEL, NVIDIA], True)):
        monkeypatch.setattr(windows_gpu, "adapters", lambda found=found: found)
        assert install.nvidia_here() is here
    monkeypatch.setattr(windows_gpu, "cuda_driver", lambda: "")
    assert install.nvidia_here() is False


# The "gpu" need on Windows is this PC's adapters' answer, in the words every language has.
def test_the_gpu_need_on_windows_is_given_where_there_is_an_adapter(monkeypatch):
    from harness.entries import needs
    from harness.ui import words

    monkeypatch.setattr(windows_gpu, "adapters", lambda: [INTEL])
    assert needs.windows_problem("gpu") == ""
    monkeypatch.setattr(windows_gpu, "adapters", list)
    why = needs.windows_problem("gpu")
    assert str(why) == windows_gpu.problem([]) and hasattr(why, "say")
    assert "gpu" not in needs.WINDOWS_REFUSALS
    for code in ("de", "ja", "ar"):
        assert windows_gpu.problem([]) in words.server_catalogue(code)


# The broker gives a run that asks for the GPU the jail's GPU group, a run that does not
# nothing, and refuses one that requires it on a PC with none.
@pytest.mark.skipif(sys.platform != "win32", reason="the broker's Windows GPU")
def test_the_broker_gives_the_gpu_group_to_a_run_that_asks(monkeypatch):
    from types import SimpleNamespace

    from harness.entries import broker

    def m(gpu: str, needs=()):
        return SimpleNamespace(name="X", compute=SimpleNamespace(gpu=gpu),
                               sandbox=SimpleNamespace(needs=needs))

    monkeypatch.setattr(windows_gpu, "adapters", lambda: [INTEL])
    assert broker._gpu_mounts(m("optional")) == [(windows_jail.GPU_MOUNT,)]
    assert broker._gpu_mounts(m("required")) == [(windows_jail.GPU_MOUNT,)]
    assert broker._gpu_mounts(m("none")) == []
    monkeypatch.setattr(windows_gpu, "adapters", list)
    assert broker._gpu_mounts(m("optional")) == []
    with pytest.raises(broker.Refused, match="no hardware display adapter"):
        broker._gpu_mounts(m("none", ("gpu",)))


# The jail's GPU group: the plan records it, with no capability and no grant more than a
# jail's without it.
def test_a_jail_given_the_gpu_is_widened_by_nothing(tmp_path):
    home, work, scratch = tmp_path / "home", tmp_path / "work", tmp_path / "s"
    for d in (home, work, scratch):
        d.mkdir()

    def made(*more):
        return windows_jail.build(jail.JailSpec(chdir=work, mounts=(jail.rw(work), *more)),
                                  ["prog.exe"], home=str(home), scratch_parent=str(scratch),
                                  python="/opt/py/python.exe")

    gpu, plain = made((windows_jail.GPU_MOUNT,)), made()
    assert gpu.plan["gpu"] is True and "gpu" not in plain.plan
    assert gpu.plan["capabilities"] == [] == plain.plan["capabilities"]
    assert len(gpu.plan["grants"]) == len(plain.plan["grants"])
    assert gpu.plan["env"].keys() == plain.plan["env"].keys()


# Off Windows, or with no DXGI, there are no adapters.
def test_no_adapters_off_windows(monkeypatch):
    monkeypatch.setattr(windows_gpu.sys, "platform", "linux")
    assert windows_gpu.adapters() == [] and windows_gpu.check() == {"adapters": []}


# ---- this PC ----

def _here() -> list:
    return windows_gpu.adapters() if sys.platform == "win32" else []


# DXGI's hardware adapters, each named, with its vendor and LUID; the program prints them.
@pytest.mark.skipif(not _here(), reason="this PC has no hardware display adapter (DXGI)")
def test_this_pcs_adapters_are_listed():
    found = _here()
    assert all(a.name and a.vendor and not a.software for a in found)
    out = subprocess.run([sys.executable, "-I", windows_gpu.__file__], capture_output=True,
                         text=True, timeout=60, check=True).stdout
    assert [a["name"] for a in json.loads(out)] == [a.name for a in found]


# In a jail of its own (an AppContainer with no capability and no network, nothing granted for
# the GPU), Haskap's interpreter makes a Direct3D 12 device on this PC's GPU, a compute queue the
# GPU signals a fence from, and DirectML's device on it; and, on an NVIDIA GPU with CUDA's
# driver, CUDA's driver lists its devices there too.
@pytest.mark.skipif(not _here(), reason="this PC has no hardware display adapter (DXGI)")
def test_a_jail_uses_the_gpu_with_nothing_granted(tmp_path):
    from harness.runtime import confine
    from harness.subscription import codex_runtime

    script = Path(windows_gpu.__file__)
    cuda = any(a.cuda() for a in _here())
    argv = confine.command([codex_runtime.system_python(), "-I", str(script), "--check",
                            *(["cuda"] if cuda else [])], [tmp_path], readable=[script.parent])
    r = subprocess.run(argv, capture_output=True, text=True, timeout=180, check=False,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, (r.stdout[-2000:], r.stderr[-2000:])
    got = json.loads(r.stdout.strip().splitlines()[-1])
    ok = [a for a in got["adapters"] if a["queue"] is True]
    assert ok and all(a["d3d12"] is True and a["directml"] is True for a in ok), got
    if cuda:
        assert got["cuda"] is True and got["devices"] >= 1, got


@pytest.mark.skipif(not any(a.cuda() for a in _here()),
                    reason="CUDA runs only on a PC with an NVIDIA GPU and its CUDA driver: this "
                           "PC has none, so CUDA in the jail is not run here")
def test_cuda_in_the_jail_lists_this_pcs_nvidia_gpus(tmp_path):
    test_a_jail_uses_the_gpu_with_nothing_granted(tmp_path)
