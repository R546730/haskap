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
#   XDG_DATA_HOME when Haskap names one. And asyncio names the pipes it starts a program with
#   "\\.\pipe\python-pipe-...", which an AppContainer may not make (ERROR_ACCESS_DENIED: no
#   asyncio subprocess with a pipe, so no MCP server a Python agent starts): in a jail they are
#   named under the container's own "\\.\pipe\LOCAL\". Then the next sitecustomize on
#   sys.path, if any, runs.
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


# Has ``fix`` change module ``name`` once a program imports it, after its own code has run.
def _after_import(name: str, fix) -> None:
    import importlib.abc
    import importlib.util

    class _Finder(importlib.abc.MetaPathFinder):

        def find_spec(self, wanted, path=None, target=None):
            if wanted != name:
                return None
            sys.meta_path.remove(self)
            try:
                spec = importlib.util.find_spec(wanted)
            finally:
                sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return None
            run = spec.loader.exec_module

            def exec_module(module):
                run(module)
                fix(module)

            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())


# Makes appdirs, once a program imports it, read its known folders from the environment.
def _appdirs_from_environment() -> None:
    def fix(module):
        found = getattr(module, "_get_win_folder", None)
        if callable(found):
            module._get_win_folder = lambda c: _folder_from_env(c, found)

    _after_import("appdirs", fix)


# Where Windows keeps named pipes, and the part of it an AppContainer may make them in.
_PIPES, _LOCAL_PIPES = "\\\\.\\pipe\\", "\\\\.\\pipe\\LOCAL\\"


# What asyncio's windows_utils is given as its tempfile module: the same, but a pipe's name it
#   makes is one under the AppContainer's own "\\.\pipe\LOCAL\".
class _LocalPipeNames:

    def __init__(self, real) -> None:
        self._real = real

    def mktemp(self, suffix="", prefix="tmp", dir=None):
        if prefix.startswith(_PIPES):
            prefix = _LOCAL_PIPES + prefix[len(_PIPES):]
        return self._real.mktemp(suffix, prefix, dir)

    def __getattr__(self, name):
        return getattr(self._real, name)


# Makes asyncio, once a program imports it, start a program with pipes: its pipes are named
#   under "\\.\pipe\LOCAL\" (windows_utils.pipe names them "\\.\pipe\python-pipe-...",
#   which an AppContainer may not make: ERROR_ACCESS_DENIED, [WinError 5], at every
#   asyncio.create_subprocess_exec with a pipe, and so at every MCP server a Python agent starts).
def _asyncio_pipes_local() -> None:
    def fix(module):
        module.tempfile = _LocalPipeNames(module.tempfile)

    _after_import("asyncio.windows_utils", fix)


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
        _appdirs_from_environment()
        _asyncio_pipes_local()
_next_sitecustomize()
