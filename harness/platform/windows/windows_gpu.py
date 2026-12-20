# harness/platform/windows/windows_gpu.py
# Purpose: This Windows PC's GPU as an entry's jail (an AppContainer and job,
#   harness.platform.windows.windows_jail) uses it: the hardware display adapters DXGI lists (vendor,
#   name, memory, LUID), whether one is NVIDIA's with its CUDA driver (nvcuda.dll in System32),
#   why a run that asks for the GPU cannot be given one here, and a check run inside a jail
#   (``python windows_gpu.py --check [cuda]``): a Direct3D 12 device on each adapter, a compute
#   queue the GPU signals a fence from, DirectML's device on it, and, asked, CUDA's driver
#   (cuInit, its devices). Standard library only (ctypes), so the check runs in a jail on
#   Haskap's own interpreter with -I.
#   What a jail needs for the GPU, all of which Windows gives every AppContainer, so nothing is
#   granted for it and the jail is not widened: the GPU is reached through the graphics kernel
#   (dxgkrnl's D3DKMT calls, through win32k, which the jail does not lock down), as every
#   Store app's DirectX is; the user-mode drivers are in System32 (nvcuda.dll, DirectML.dll,
#   the Direct3D runtime) and the DriverStore (each adapter's own: nvcuda64.dll, igd12umd64.dll),
#   both readable by ALL APPLICATION PACKAGES; the driver's settings are read through D3DKMT
#   (KMTQAITYPE_QUERYREGISTRY, as a DCH driver must) or from the display class key, which
#   ALL APPLICATION PACKAGES may read too. No capability is needed and no device interface is
#   opened (the adapter's device object admits no AppContainer, and changing its access list
#   needs an administrator): an NVIDIA GPU in TCC mode, which CUDA reaches through that
#   interface rather than WDDM, is not one a jail can use, and is not listed (DXGI lists only
#   WDDM adapters).
# Used by: harness.entries.needs (whether the "gpu" need is available on Windows),
#   harness.entries.broker (a run that asks for the GPU), tests/platform/windows/test_windows_gpu.py.

from __future__ import annotations

import ctypes
import json
import os
import sys
from dataclasses import asdict, dataclass

# PCI vendor ids of the GPUs a jail may be given.
NVIDIA, AMD, INTEL, MICROSOFT = 0x10DE, 0x1002, 0x8086, 0x1414
_DXGI_ADAPTER_FLAG_SOFTWARE = 2


# One display adapter DXGI lists: its name, PCI vendor and device ids, dedicated video memory
# (bytes) and LUID (high << 32 | low), and whether it is a software one (Microsoft's Basic
# Render Driver, WARP).
@dataclass(frozen=True)
class Adapter:
    name: str
    vendor: int
    device: int
    memory: int
    luid: int
    software: bool = False

    # Returns: Whether CUDA may run on it: NVIDIA's, its CUDA driver installed (cuda_driver).
    def cuda(self) -> bool:
        return self.vendor == NVIDIA and cuda_driver() != ""


# ---- COM through ctypes ----

class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                ("d", ctypes.c_ubyte * 8)]


# Returns: The GUID written as ``text`` ("xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx").
def _guid(text: str) -> _GUID:
    import uuid

    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


IID_IDXGIFactory1 = "770aae78-f26f-4dba-a829-253c83d1b387"
IID_ID3D12Device = "189819f1-1db6-4b57-be54-1821339b85f7"
IID_ID3D12CommandQueue = "0ec870a6-5d7e-4c22-8cfc-5baae07616ed"
IID_ID3D12Fence = "0a753dcf-c4d8-4b91-adf6-be5a60d95a76"
IID_IDMLDevice = "6dbd6437-96fd-423f-a98c-ae5e7c2a573f"


class _AdapterDesc1(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint),
                ("DeviceId", ctypes.c_uint), ("SubSysId", ctypes.c_uint),
                ("Revision", ctypes.c_uint), ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t), ("LuidLow", ctypes.c_uint32),
                ("LuidHigh", ctypes.c_int32), ("Flags", ctypes.c_uint)]


class _QueueDesc(ctypes.Structure):
    _fields_ = [("Type", ctypes.c_int), ("Priority", ctypes.c_int), ("Flags", ctypes.c_int),
                ("NodeMask", ctypes.c_uint)]


# Returns: The result of calling method number ``index`` of the COM object ``obj`` (a pointer)
#   with ``args``, the method typed by ``argtypes`` (after the object) returning ``restype``.
def _call(obj: int, index: int, restype, argtypes, *args):
    vtable = ctypes.cast(ctypes.c_void_p(obj), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[0][index])
    return fn(obj, *args)


# Releases the COM object ``obj`` (IUnknown::Release) when there is one.
def _release(obj: int | None) -> None:
    if obj:
        _call(obj, 2, ctypes.c_ulong, [])


# Errors: OSError naming ``what`` when ``hr`` (an HRESULT) is a failure.
def _ok(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} failed (HRESULT {hr & 0xFFFFFFFF:#010x})")


# Returns: Each display adapter DXGI lists with its IDXGIAdapter1 (a pointer the caller
#   releases), in DXGI's order, as (Adapter, pointer). [] off Windows or without DXGI.
def _listed() -> list[tuple[Adapter, int]]:
    if sys.platform != "win32":
        return []
    try:
        dxgi = ctypes.WinDLL("dxgi")
    except OSError:
        return []
    factory = ctypes.c_void_p()
    iid = _guid(IID_IDXGIFactory1)
    dxgi.CreateDXGIFactory1.restype = ctypes.c_long
    if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) < 0:
        return []
    out = []
    try:
        for i in range(64):
            adapter = ctypes.c_void_p()
            # IDXGIFactory1::EnumAdapters1 (method 12); DXGI_ERROR_NOT_FOUND ends the list.
            if _call(factory.value, 12, ctypes.c_long,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], i,
                     ctypes.byref(adapter)) < 0:
                break
            desc = _AdapterDesc1()
            # IDXGIAdapter1::GetDesc1 (method 10).
            if _call(adapter.value, 10, ctypes.c_long, [ctypes.POINTER(_AdapterDesc1)],
                     ctypes.byref(desc)) < 0:
                _release(adapter.value)
                continue
            out.append((Adapter(name=desc.Description, vendor=desc.VendorId,
                                device=desc.DeviceId, memory=int(desc.DedicatedVideoMemory),
                                luid=(desc.LuidHigh << 32) | desc.LuidLow,
                                software=bool(desc.Flags & _DXGI_ADAPTER_FLAG_SOFTWARE)),
                        adapter.value))
    finally:
        _release(factory.value)
    return out


# Returns: The hardware display adapters of this PC (DXGI's, without software ones), [] when
#   there are none or this is not Windows.
def adapters() -> list[Adapter]:
    found = _listed()
    for _a, pointer in found:
        _release(pointer)
    return [a for a, _p in found if not a.software]


# Returns: The path of NVIDIA's CUDA driver (System32's nvcuda.dll, which NVIDIA's display
#   driver installs and which loads its own copy from the DriverStore), "" when it is not there.
def cuda_driver() -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    path = os.path.join(root, "System32", "nvcuda.dll")
    return path if os.path.isfile(path) else ""


# Returns: Why a jail cannot be given a GPU here, "" when it can: a hardware display adapter
#   (``cuda``: an NVIDIA one with its CUDA driver). ``found``: the adapters (adapters()).
def problem(found: list[Adapter] | None = None, cuda: bool = False) -> str:
    found = adapters() if found is None else found
    if not found:
        return ("needs a GPU, and this PC has no hardware display adapter Windows lists "
                "(DXGI) for it")
    if cuda and not any(a.cuda() for a in found):
        if not any(a.vendor == NVIDIA for a in found):
            return ("needs an NVIDIA GPU for CUDA, and this PC's GPU is not NVIDIA's ("
                    + ", ".join(a.name for a in found) + ")")
        return ("needs NVIDIA's CUDA driver, and nvcuda.dll is not in System32 (install "
                "NVIDIA's display driver)")
    return ""


# ---- the check run inside a jail ----

# Returns: What a jail's process can do with ``adapter`` (an IDXGIAdapter1 pointer): a dict with
#   "d3d12" (a Direct3D 12 device made at feature level 11_0), "queue" (a compute queue on it
#   signalled a fence the GPU completed) and "directml" (DirectML's device on it), each True or
#   the error's text.
def _d3d12(adapter: int) -> dict:
    out: dict = {"d3d12": False, "queue": False, "directml": False}
    try:
        d3d12 = ctypes.WinDLL("d3d12")
    except OSError as exc:
        out["d3d12"] = f"d3d12.dll: {exc}"
        return out
    device, queue, fence = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    d3d12.D3D12CreateDevice.restype = ctypes.c_long
    iid = _guid(IID_ID3D12Device)
    hr = d3d12.D3D12CreateDevice(ctypes.c_void_p(adapter), 0xB000, ctypes.byref(iid),
                                 ctypes.byref(device))
    if hr < 0:
        out["d3d12"] = f"D3D12CreateDevice: HRESULT {hr & 0xFFFFFFFF:#010x}"
        return out
    out["d3d12"] = True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    event = kernel32.CreateEventW(None, False, False, None)
    try:
        desc = _QueueDesc(2, 0, 0, 0)  # D3D12_COMMAND_LIST_TYPE_COMPUTE
        qiid, fiid = _guid(IID_ID3D12CommandQueue), _guid(IID_ID3D12Fence)
        # ID3D12Device::CreateCommandQueue (8), ::CreateFence (36).
        _ok(_call(device.value, 8, ctypes.c_long,
                  [ctypes.POINTER(_QueueDesc), ctypes.POINTER(_GUID),
                   ctypes.POINTER(ctypes.c_void_p)],
                  ctypes.byref(desc), ctypes.byref(qiid), ctypes.byref(queue)),
            "CreateCommandQueue")
        _ok(_call(device.value, 36, ctypes.c_long,
                  [ctypes.c_uint64, ctypes.c_int, ctypes.POINTER(_GUID),
                   ctypes.POINTER(ctypes.c_void_p)],
                  0, 0, ctypes.byref(fiid), ctypes.byref(fence)), "CreateFence")
        # ID3D12CommandQueue::Signal (14); ID3D12Fence::SetEventOnCompletion (9),
        # ::GetCompletedValue (8).
        _ok(_call(queue.value, 14, ctypes.c_long, [ctypes.c_void_p, ctypes.c_uint64],
                  fence.value, 1), "Signal")
        _ok(_call(fence.value, 9, ctypes.c_long, [ctypes.c_uint64, ctypes.c_void_p], 1,
                  ctypes.c_void_p(event)), "SetEventOnCompletion")
        kernel32.WaitForSingleObject(ctypes.c_void_p(event), 10000)
        done = _call(fence.value, 8, ctypes.c_uint64, [])
        out["queue"] = True if done == 1 else f"the GPU did not signal the fence ({done})"
    except OSError as exc:
        out["queue"] = str(exc)
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(event))
    try:
        dml = ctypes.WinDLL("DirectML")
        dml.DMLCreateDevice.restype = ctypes.c_long
        dml_device = ctypes.c_void_p()
        diid = _guid(IID_IDMLDevice)
        hr = dml.DMLCreateDevice(device, 0, ctypes.byref(diid), ctypes.byref(dml_device))
        out["directml"] = True if hr >= 0 else f"DMLCreateDevice: HRESULT {hr & 0xFFFFFFFF:#010x}"
        _release(dml_device.value)
    except OSError as exc:
        out["directml"] = f"DirectML.dll: {exc}"
    for obj in (fence.value, queue.value, device.value):
        _release(obj)
    return out


# Returns: What CUDA's driver gives this process: {"cuda": True, "devices": n, "names": [...]}
#   or {"cuda": <why not>}: cuInit, cuDeviceGetCount and cuDeviceGetName from nvcuda.dll.
def _cuda() -> dict:
    path = cuda_driver()
    if not path:
        return {"cuda": "nvcuda.dll is not in System32"}
    try:
        cu = ctypes.WinDLL(path)
    except OSError as exc:
        return {"cuda": f"nvcuda.dll: {exc}"}
    rc = cu.cuInit(0)
    if rc != 0:
        return {"cuda": f"cuInit returned {rc}"}
    count = ctypes.c_int()
    rc = cu.cuDeviceGetCount(ctypes.byref(count))
    if rc != 0:
        return {"cuda": f"cuDeviceGetCount returned {rc}"}
    names = []
    for i in range(count.value):
        dev, name = ctypes.c_int(), ctypes.create_string_buffer(256)
        if cu.cuDeviceGet(ctypes.byref(dev), i) == 0 and \
                cu.cuDeviceGetName(name, 256, dev) == 0:
            names.append(name.value.decode("utf-8", "replace"))
    return {"cuda": True, "devices": count.value, "names": names}


# Returns: The check's findings: each hardware adapter (asdict) with what _d3d12 found on it,
#   and with ``cuda`` what _cuda found.
def check(cuda: bool = False) -> dict:
    found = []
    for a, pointer in _listed():
        try:
            if not a.software:
                found.append({**asdict(a), **_d3d12(pointer)})
        finally:
            _release(pointer)
    out: dict = {"adapters": found}
    if cuda:
        out.update(_cuda())
    return out


# Prints check()'s findings as JSON (``--check``, with ``cuda`` after it for CUDA's) or the
# adapters (no argument). Returns: 0, or 1 when no adapter passed the check asked for.
def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"]:
        got = check(cuda="cuda" in argv[1:])
        print(json.dumps(got))
        ok = any(a.get("queue") is True for a in got["adapters"])
        return 0 if ok and ("cuda" not in argv[1:] or got.get("cuda") is True) else 1
    print(json.dumps([asdict(a) for a in adapters()]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
