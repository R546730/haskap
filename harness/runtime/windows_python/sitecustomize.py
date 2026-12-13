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
#   XDG_DATA_HOME when Haskap names one. And a connection to this computer's loopback on a
#   port the jail serves on another (HASKAP_LOOPBACK_PORTS) goes to that one. Then the next
#   sitecustomize on sys.path, if any, runs.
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


# Makes appdirs, once a program imports it, read its known folders from the environment.
def _appdirs_from_environment() -> None:
    import importlib.abc
    import importlib.util

    class _Finder(importlib.abc.MetaPathFinder):

        def find_spec(self, name, path=None, target=None):
            if name != "appdirs":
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
                found = getattr(module, "_get_win_folder", None)
                if callable(found):
                    module._get_win_folder = lambda c: _folder_from_env(c, found)

            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())


# Sends each connection to a port of this computer's loopback that the jail serves on another
#   (HASKAP_LOOPBACK_PORTS: "PORT=SERVED,...", windows_jail: a server the person runs here
#   holds its own port, and a container shares this computer's ports) to the port it is served
#   on: for an address the jail could not rewrite where it is named (a file the program
#   reads, such as an entry's accounts file).
def _loopback_ports() -> None:
    import socket

    try:
        served = {int(a): int(b) for a, _, b in (
            x.partition("=") for x in os.environ.get("HASKAP_LOOPBACK_PORTS", "").split(",") if x)}
    except ValueError:
        return
    if not served:
        return
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def moved(sock, address):
        if (sock.family == socket.AF_INET and isinstance(address, tuple) and len(address) == 2
                and isinstance(address[0], str)
                and address[0].lower() in ("127.0.0.1", "localhost")
                and isinstance(address[1], int) and address[1] in served):
            return ("127.0.0.1", served[address[1]])
        return address

    def connect(self, address):
        return real_connect(self, moved(self, address))

    def connect_ex(self, address):
        return real_connect_ex(self, moved(self, address))

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    # asyncio's event loops connect without socket.connect (Windows' proactor by ConnectEx),
    # an address it never looked up for a numeric host: an async client (httpx's, through
    # anyio) connects through its loop's sock_connect, given the same address.
    from asyncio import proactor_events, selector_events

    for cls in (selector_events.BaseSelectorEventLoop, proactor_events.BaseProactorEventLoop):
        def sock_connect(self, sock, address, _real=cls.sock_connect):
            return _real(self, sock, moved(sock, address))
        cls.sock_connect = sock_connect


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
        _loopback_ports()
_next_sitecustomize()
