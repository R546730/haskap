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
#   to this user and its container. And appdirs (crewAI's and many other programs' way to
#   their data folders) asks Windows' shell for a known folder through pywin32 when it is
#   installed, which fails in an AppContainer (com_error: the path is not found): in a jail it
#   reads those folders from APPDATA, LOCALAPPDATA and PROGRAMDATA, which the jail names (its
#   own home's, harness.runtime.windows_jail.rewrite_env), a program's own data folder from
#   XDG_DATA_HOME when Haskap names one. And multiprocessing's pipes (its Queue and Pipe, which
#   a spawned worker talks over: AIDE's interpreter, a Pool) are named under \\.\pipe\LOCAL\,
#   the only place a program in an AppContainer may make a named pipe (anywhere else Windows
#   refuses it, and every Queue fails). Then the next sitecustomize on sys.path, if any, runs.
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


# Where appdirs looks for each known folder, by its CSIDL name: the jail's own, from the
# environment.
_FOLDER_VARS = {"CSIDL_APPDATA": "APPDATA", "CSIDL_LOCAL_APPDATA": "LOCALAPPDATA",
                "CSIDL_COMMON_APPDATA": "PROGRAMDATA"}


# Returns: appdirs' known folder ``csidl_name`` from the environment, else as appdirs would
#   have found it (``fallback``). A program's own data folder (its user data, roaming or local)
#   is XDG_DATA_HOME when Haskap names one (an entry's storage kept across its runs, as on
#   Linux): Windows names an AppContainer's LOCALAPPDATA after its container, which is new for
#   each run.
def _folder_from_env(csidl_name: str, fallback):
    data = os.environ.get("XDG_DATA_HOME", "")
    if data and csidl_name in ("CSIDL_APPDATA", "CSIDL_LOCAL_APPDATA"):
        return data
    value = os.environ.get(_FOLDER_VARS.get(csidl_name, ""), "")
    return value if value else fallback(csidl_name)


# Makes appdirs read its known folders from the environment (once a program imports it).
def _appdirs_patch(module) -> None:
    found = getattr(module, "_get_win_folder", None)
    if callable(found):
        module._get_win_folder = lambda c: _folder_from_env(c, found)


# The start of a named pipe's name, and of one a program in an AppContainer may make.
_PIPES = "\\\\.\\pipe\\"
_LOCAL_PIPES = _PIPES + "LOCAL\\"


# Makes multiprocessing.connection name its pipes under \\.\pipe\LOCAL\ (once a program
# imports it): its arbitrary_address("AF_PIPE"), which its Pipe and Listener name theirs by.
def _multiprocessing_patch(module) -> None:
    real = getattr(module, "arbitrary_address", None)
    if not callable(real):
        return

    def arbitrary_address(family):
        address = real(family)
        if family == "AF_PIPE" and isinstance(address, str) \
                and address.startswith(_PIPES) and not address.startswith(_LOCAL_PIPES):
            address = _LOCAL_PIPES + address[len(_PIPES):]
        return address

    module.arbitrary_address = arbitrary_address


# Each module patched as a program imports it, by name.
_PATCHES = {"appdirs": _appdirs_patch, "multiprocessing.connection": _multiprocessing_patch}


# Patches each module of _PATCHES once a program imports it.
def _patch_on_import() -> None:
    import importlib.abc
    import importlib.util

    class _Finder(importlib.abc.MetaPathFinder):

        def find_spec(self, name, path=None, target=None):
            patch = _PATCHES.get(name)
            if patch is None:
                return None
            sys.meta_path.remove(self)
            try:
                spec = importlib.util.find_spec(name)
            finally:
                sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return None
            run = spec.loader.exec_module

            def exec_module(module):
                run(module)
                patch(module)

            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())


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
        _patch_on_import()
_next_sitecustomize()
