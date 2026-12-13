# harness/runtime/windows_python/sitecustomize.py
# Purpose: Lets Python make a private folder inside Haskap's Windows jail (an AppContainer,
#   harness.runtime.windows_jail). Since 3.12.4, os.mkdir(path, 0o700) on Windows makes the
#   folder with an access list of its own (SYSTEM, Administrators and its owner, inheriting
#   nothing), and a program in an AppContainer cannot make a folder with an access list it gives
#   (ERROR_ACCESS_DENIED); one made so would not name its container, so it could not use it
#   either. tempfile.mkdtemp asks for exactly that, and on Windows it takes the refusal for a
#   name already in use and tries the next, about 2**31 times: TemporaryDirectory, pytest's
#   cache and its tmp_path never return. In a jail such a folder is made with the access list
#   it inherits instead, which the jail's own folders and the places it is given already keep
#   to this user and its container. Then the next sitecustomize on sys.path, if any, runs.
# Used by: every Python program the Windows jail starts without -I or -E
#   (windows_jail.with_helpers puts this folder first on PYTHONPATH), and
#   tests/native_runtime/test_windows_jail.py.

from __future__ import annotations

import os
import sys


# Returns: Whether this process runs in an AppContainer (its token says so).
def _in_container() -> bool:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008,  # TOKEN_QUERY
                                     ctypes.byref(token)):
        return False
    try:
        flag, size = wintypes.DWORD(), wintypes.DWORD()
        ok = advapi32.GetTokenInformation(token, 29,  # TokenIsAppContainer
                                          ctypes.byref(flag), ctypes.sizeof(flag),
                                          ctypes.byref(size))
        return bool(ok) and bool(flag.value)
    finally:
        kernel32.CloseHandle(token)


def _private_folders_inherit() -> None:
    real = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        if mode == 0o700:
            mode = 0o777
        if dir_fd is None:
            return real(path, mode)
        return real(path, mode, dir_fd=dir_fd)

    mkdir.__doc__ = real.__doc__
    os.mkdir = mkdir


# Runs the sitecustomize this one stands in front of, as site would have.
def _next_sitecustomize() -> None:
    import importlib.machinery
    import importlib.util

    here = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
    rest = [p for p in sys.path
            if os.path.normcase(os.path.abspath(p or os.curdir)) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    sys.modules["sitecustomize"] = module
    spec.loader.exec_module(module)


if sys.platform == "win32":
    try:
        inside = _in_container()
    except OSError:
        inside = False
    if inside:
        _private_folders_inherit()
_next_sitecustomize()
