# adapters/_shared/ttyd.py
# Purpose: The pinned ttyd (tsl0922/ttyd, a terminal served over a WebSocket) as a program a
#   jail can run: a copy of an installation's pinned file in the run's scratch, executable. On
#   Windows the copy names its terminal's pipes where an AppContainer may make them: ttyd's
#   Windows build makes the two named pipes of each session's ConPTY terminal as
#   \\.\pipe\ttyd-term-in-<pid>-<n> and \\.\pipe\ttyd-term-out-<pid>-<n> (src/pty.c,
#   conpty_setup), and a process of an AppContainer may make a pipe only under
#   \\.\pipe\LOCAL\ (its own namespace), so in Haskap's jail each session would close as it
#   opens. The copy's two name formats (constant strings of the program, each found exactly
#   once) read \\.\pipe\LOCAL\ttyd-i-... and \\.\pipe\LOCAL\ttyd-o-... instead, of the same
#   length; nothing else of it changes, and the pinned file itself is never written.
# Used by: adapters/mini_swe_agent_adapter/runner.py (its inspector); tests/entries/test_ttyd.py.

from __future__ import annotations

import shutil
import sys
from pathlib import Path

# ttyd's pipe name formats on Windows and what a jail's copy names them, each NUL-ended (a
#   C string of the program) and of the same length as the one it replaces.
PIPE_NAMES = (
    (b"\\\\.\\pipe\\ttyd-term-in-%d-%d\0", b"\\\\.\\pipe\\LOCAL\\ttyd-i-%d-%d\0"),
    (b"\\\\.\\pipe\\ttyd-term-out-%d-%d\0", b"\\\\.\\pipe\\LOCAL\\ttyd-o-%d-%d\0\0"),
)


# Returns: The program's name on this platform (ttyd.exe on Windows).
def name() -> str:
    return "ttyd.exe" if sys.platform == "win32" else "ttyd"


# Returns: ttyd's Windows build ``data`` with its terminal's pipes named under \\.\pipe\LOCAL\.
# Errors: ValueError when a pipe name format is not found exactly once (another build of ttyd).
def local_pipes(data: bytes) -> bytes:
    for old, new in PIPE_NAMES:
        assert len(old) == len(new)
        if data.count(old) != 1:
            raise ValueError("this ttyd does not name its terminal's pipes as ttyd 1.7.7 does "
                             f"({old[:-1].decode()!r}), so it cannot run in a Windows jail")
        data = data.replace(old, new)
    return data


# Returns: ``pinned`` (an installation's ttyd) copied to ``dest``, executable, ready for a jail
#   (on Windows its pipes named under \\.\pipe\LOCAL\: local_pipes).
def runnable(pinned: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        dest.write_bytes(local_pipes(pinned.read_bytes()))
    else:
        shutil.copyfile(pinned, dest)
        dest.chmod(0o755)
    return dest
