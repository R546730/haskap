# harness/runtime/windows_terminal.py
# Purpose: A terminal for one program of a Windows jail, where Linux has a pseudo-terminal: a
#   Windows pseudoconsole the launcher makes and starts the program on, what it prints passed to
#   the launcher's own output and what the launcher is sent typed into it (Terminal). Run as a
#   program in the jail (`windows_terminal.py PROGRAM ARGS...`), it turns the console's echo off
#   and runs PROGRAM there, so an answer is never shown in what it prints, as the Linux
#   pseudo-terminal's is. What a pseudoconsole sends is a screen's drawing; Words makes the
#   lines it shows of it.
# Used by: harness.runtime.windows_launch (Terminal), harness.runtime.windows_jail (the program
#   it starts), harness.entries.vendor_signin_session (Words),
#   tests/native_runtime/test_windows_terminal.py. Standard library only.

from __future__ import annotations

import codecs
import ctypes
import os
import re
import subprocess
import sys
import threading

# The console's size: wide, so a sign-in's web address is never broken over two lines.
COLUMNS, ROWS = 400, 100
STD_INPUT_HANDLE = -10
ENABLE_ECHO_INPUT = 0x0004
# A whole control sequence: CSI (its parameters and its last letter), OSC, or a short one.
_CONTROL = re.compile(r"\x1b\[([0-?]*)[ -/]*([@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
                      r"|\x1b[()][A-Z0-9]|\x1b[=>78DEHMc]")


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


# Returns: kernel32, with the calls used here declared.
def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, pointer = ctypes.c_void_p, ctypes.c_void_p
    k.CreatePseudoConsole.argtypes = [COORD, handle, handle, ctypes.c_ulong, pointer]
    k.CreatePseudoConsole.restype = ctypes.c_long
    k.ClosePseudoConsole.argtypes = [handle]
    k.ClosePseudoConsole.restype = None
    k.GetStdHandle.argtypes = [ctypes.c_ulong]
    k.GetStdHandle.restype = handle
    k.GetConsoleMode.argtypes = [handle, pointer]
    k.SetConsoleMode.argtypes = [handle, ctypes.c_ulong]
    return k


# A pseudoconsole: ``handle`` is what the program is started on (windows_sandbox.start's
# ``console``). What is printed there is written to file descriptor ``out`` and what comes from
# file descriptor ``typed`` is typed into it, each on a thread of its own.
class Terminal:
    # Errors: OSError when Windows cannot make one.
    def __init__(self, typed: int = 0, out: int = 1):
        import msvcrt

        self._api = _kernel32()
        read_in, self._type = os.pipe()
        self._shown, write_out = os.pipe()
        made = ctypes.c_void_p()
        try:
            code = self._api.CreatePseudoConsole(
                COORD(COLUMNS, ROWS), msvcrt.get_osfhandle(read_in),
                msvcrt.get_osfhandle(write_out), 0, ctypes.byref(made))
        finally:
            # (The pseudoconsole keeps its own copies.)
            os.close(read_in)
            os.close(write_out)
        if code < 0:
            os.close(self._type)
            os.close(self._shown)
            raise OSError(f"Windows could not make a terminal (0x{code & 0xFFFFFFFF:08x})")
        self.handle = made.value
        self._printing = threading.Thread(target=_pass, args=(self._shown, out), daemon=True)
        self._printing.start()
        threading.Thread(target=_pass, args=(typed, self._type), daemon=True).start()

    # Ends the terminal once its program has ended: what it printed last is passed on first.
    def close(self) -> None:
        if self.handle is None:
            return
        handle, self.handle = self.handle, None
        self._api.ClosePseudoConsole(handle)
        self._printing.join(5)


# Passes everything read from ``source`` on to ``target``, until either ends.
def _pass(source: int, target: int) -> None:
    try:
        while data := os.read(source, 4096):
            while data:
                data = data[os.write(target, data):]
    except OSError:
        pass


# What a pseudoconsole sends, as the text a person would read on its screen: a move to another
# row is a new line, a move along the row is spaces, and every other control sequence is left
# out. Fed as it comes: a character or a sequence cut in two waits for its other part.
class Words:
    def __init__(self):
        self._decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        self._kept = ""
        self._row = 1

    # Returns: The text of ``data``, the next bytes of it.
    def take(self, data: bytes) -> str:
        text = self._kept + self._decode(data)
        cut = text.rfind("\x1b")
        self._kept = ""
        if cut >= 0 and not _CONTROL.match(text, cut) and len(text) - cut < 4096:
            text, self._kept = text[:cut], text[cut:]
        out, at = [], 0
        for m in _CONTROL.finditer(text):
            out += [self._plain(text[at:m.start()]), self._moved(m.group(1) or "", m.group(2))]
            at = m.end()
        return "".join([*out, self._plain(text[at:])])

    # Returns: ``text`` as it is, its new lines counted.
    def _plain(self, text: str) -> str:
        self._row = min(ROWS, self._row + text.count("\n"))
        return text

    # Returns: What a control sequence ending in ``letter`` with ``given`` shows as.
    def _moved(self, given: str, letter: str | None) -> str:
        numbers = [int(n) if n.isdigit() else 1 for n in given.split(";")]
        if letter == "C":
            return " " * min(numbers[0], COLUMNS)
        if letter == "H" and numbers[0] != self._row:
            self._row = numbers[0]
            return "\n"
        return ""


# Runs ``argv`` on this process's console with its echo turned off.
# Returns: Its status; 65, saying why, when the echo could not be turned off.
def main(argv: list[str]) -> int:
    api = _kernel32()
    keys = api.GetStdHandle(STD_INPUT_HANDLE & 0xFFFFFFFF)
    mode = ctypes.c_ulong()
    if not api.GetConsoleMode(keys, ctypes.byref(mode)) or \
            not api.SetConsoleMode(keys, mode.value & ~ENABLE_ECHO_INPUT):
        print("Haskap could not make its terminal private; nothing was run.", file=sys.stderr)
        return 65
    return subprocess.call(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
