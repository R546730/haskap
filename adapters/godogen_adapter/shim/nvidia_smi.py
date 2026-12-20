#!/usr/bin/env python3
# adapters/godogen_adapter/shim/nvidia_smi.py
# Purpose: `nvidia-smi` on Godogen's host's PATH on Windows, ahead of NVIDIA's own: asset-gen's
#   rembg_matting.py tries the GPU only when `nvidia-smi --query-gpu=name --format=csv,noheader`
#   answers with a name, and runs on the CPU, saying no more than "rembg: using CPU", when it
#   does not. NVIDIA's nvidia-smi.exe (System32, from the display driver) can be read and
#   started in Haskap's Windows jail (an AppContainer), and NVML (System32's nvml.dll, a loader
#   of the DriverStore's) talks to the driver by the graphics kernel's D3DKMT escapes, which an
#   AppContainer may make; but NVML also names the driver's control device (\\.\NvAdminDevice),
#   which may admit no AppContainer, so it may fail there on a PC whose GPU the run can use.
#   So NVIDIA's own is asked first, and whatever it answers is passed on as it is. Only when it
#   cannot answer that one question are the GPUs named by CUDA's own driver (nvcuda.dll:
#   cuInit, cuDeviceGetName), as the run itself would reach them; and when NVIDIA's driver is
#   installed (nvcuda.dll in System32) but CUDA cannot start here either, the GPU is still
#   named, so rembg tries it and says plainly, in its own words, that the GPU is there and that
#   it runs on the CPU instead. Either way this says on its error output why it answered. On a
#   PC without NVIDIA's driver, and for any other question, NVIDIA's own answer stands (or its
#   failure, when it cannot start).
# Used by: harness.entries.packs.tools (manifest pack.platform_adapter_tools, windows-x64), as
#   `nvidia-smi` on its host's PATH; tests/entries/test_godogen_adapter.py.

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

# How long NVIDIA's own may take: rembg_matting.py waits 5 s for the whole answer, CUDA's
# driver asked after it when it cannot answer.
OWN_TIMEOUT_S = 2.0
# The exit status NVIDIA's nvidia-smi gives when it cannot reach the driver.
NO_DRIVER = 9


# Returns: The path of a program in System32 (NVIDIA's nvidia-smi.exe, CUDA's nvcuda.dll).
def system32(name: str) -> str:
    return os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", name)


# Returns: Whether ``args`` ask only for each GPU's name in CSV without its header, the one
#   question rembg_matting.py asks (its options in any order, "=" or a space before a value).
def asks_names(args: list[str]) -> bool:
    words, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("--query-gpu", "--format") and i + 1 < len(args):
            a, i = f"{a}={args[i + 1]}", i + 1
        words.append(a)
        i += 1
    return sorted(words) == ["--format=csv,noheader", "--query-gpu=name"]


# Returns: (exit status, output, error output) of NVIDIA's own nvidia-smi given ``args``;
#   (NO_DRIVER, "", why) when it is not there, cannot start or does not answer in time.
def own(args: list[str], program: str = "") -> tuple[int, str, str]:
    program = program or system32("nvidia-smi.exe")
    if not os.path.isfile(program):
        return NO_DRIVER, "", f"{program} is not there"
    try:
        r = subprocess.run([program, *args], capture_output=True, text=True, check=False,
                           timeout=OWN_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return NO_DRIVER, "", f"NVIDIA's nvidia-smi could not run here: {exc}"
    return r.returncode, r.stdout, r.stderr


# Returns: (the names of the GPUs CUDA's driver gives this process, "") or ([], why not).
def cuda_names(path: str = "") -> tuple[list[str], str]:
    path = path or system32("nvcuda.dll")
    if not os.path.isfile(path):
        return [], "nvcuda.dll is not in System32"
    try:
        cu = ctypes.WinDLL(path)
        rc = cu.cuInit(0)
        if rc != 0:
            return [], f"CUDA's driver did not start here (cuInit returned {rc})"
        count = ctypes.c_int()
        rc = cu.cuDeviceGetCount(ctypes.byref(count))
        if rc != 0:
            return [], f"cuDeviceGetCount returned {rc}"
        names = []
        for i in range(count.value):
            dev, name = ctypes.c_int(), ctypes.create_string_buffer(256)
            if cu.cuDeviceGet(ctypes.byref(dev), i) == 0 and \
                    cu.cuDeviceGetName(name, 256, dev) == 0:
                names.append(name.value.decode("utf-8", "replace"))
        return names, "" if names else "CUDA's driver gives no GPU here"
    except (OSError, AttributeError) as exc:
        return [], f"nvcuda.dll: {exc}"


# Runs it with nvidia-smi's arguments ``args`` (``program`` and ``driver``: NVIDIA's
# nvidia-smi and CUDA's driver, System32's when not given), writing its answer.
# Returns: The exit status.
def main(args: list[str], program: str = "", driver: str = "") -> int:
    rc, out, err = own(args, program)
    driver = driver or system32("nvcuda.dll")
    if (rc == 0 and out.strip()) or not asks_names(args) or not os.path.isfile(driver):
        # NVIDIA's own answer stands: it answered, the question is another, or this PC has
        # no NVIDIA driver.
        sys.stdout.write(out)
        sys.stderr.write(err if err.endswith("\n") or not err else err + "\n")
        return rc
    why_own = (err or out).strip().splitlines()[-1:] or [f"exit status {rc}"]
    names, why = cuda_names(driver)
    if names:
        print("\n".join(names))
        print(f"nvidia-smi: NVIDIA's own could not answer in Haskap's Windows sandbox "
              f"({why_own[0]}); these are the GPUs CUDA's driver gives this run.", file=sys.stderr)
    else:
        print("NVIDIA GPU")
        print(f"nvidia-smi: NVIDIA's driver is installed, but neither its nvidia-smi "
              f"({why_own[0]}) nor CUDA ({why}) answers in Haskap's Windows sandbox, so a "
              "program that tries the GPU will say it cannot use it.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
