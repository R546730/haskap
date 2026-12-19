# adapters/_shared/injail/windows_hook_check.py
# Purpose: hook_check.py's Windows form: runs one command hook of a skill pack's Claude Code
#   plugin (harness.entries.packs.checked_hooks_of on Windows, the line PowerShell runs:
#   `<python> -I windows_hook_check.py <this folder> <busybox> <plugin folder> --b64 <the hook's
#   command, base64>`, or the older `<this folder> <busybox> -- <command>`) under
#   Haskap's command check, as hook_check.py does on Linux and macOS: before the hook's command
#   runs, asks Haskap's safety check (risk_client, on the run's risk socket) about the command
#   line as it will run (${CLAUDE_PLUGIN_ROOT} filled in); a command it refuses does not run (the
#   hook exits 2 with the reason, so Claude Code blocks a PreToolUse hook's tool call); one
#   allowed is not asked about again in this session (a mark in the jail's TMPDIR, named by its
#   digest). It then runs the command unchanged in the pinned BusyBox's sh (``<busybox>``, the
#   POSIX shell a plugin's hook lines are written for, `bash "${CLAUDE_PLUGIN_ROOT}/hooks/x.sh"`
#   among them: BusyBox's own bash applet), given exactly what Claude Code gives the hook (its
#   JSON on stdin, its variables), started and waited for (Windows has no exec), its output and
#   exit status passed back. The command comes base64-encoded: Windows PowerShell (5.1) passes a
#   program an argument holding double quotes without them (`bash "${CLAUDE_PLUGIN_ROOT}/x.sh"`
#   arrived as `bash ${CLAUDE_PLUGIN_ROOT}/x.sh`), which breaks a path with a space. And the
#   hook is given CLAUDE_PLUGIN_ROOT, its plugin's folder, when Claude Code's environment for it
#   has none (a hook on Windows found it empty: "can't open /hooks/run_guard.sh"), as Claude
#   Code gives it on Linux and macOS. A pack that pins a real bash for Windows (pack.platform_tools
#   windows-x64 ``bash``: MSYS2's, for a hook script BusyBox's bash applet cannot run, with `[[ =~
#   ]]` and BASH_REMATCH) is named after the command (`--bash <its bash.exe>`): its folder then
#   comes first on the shell's PATH and BusyBox runs a `bash` of the line as that program
#   (BB_OVERRIDE_APPLETS), never Windows' own bash.exe (WSL's, in System32). Haskap's own
#   interpreter's folder (its base installation's, which the jail reads) comes last on the
#   shell's PATH, as a Linux jail's /usr/bin has python3: a hook script that runs `python` (Academic
#   Research Skills' write-scope guard, which lets every write through when it finds none) finds
#   it. It runs in the jail, as the hook does.
# Used by: adapters/claude_code_adapter/runner.py on Windows (the hooks.json of each pack plugin's
#   folder, adapters/_shared/skills.checked_hooks_folder). Standard library only, run with
#   Haskap's own interpreter and -I; imports nothing from Haskap but risk_client beside it.
#   hook_check.py is the reference for the check: a change to it is a change here too.

import base64
import binascii
import hashlib
import os
import subprocess
import sys


# Returns: (busybox, the plugin's folder ("" when not given), the hook's command, the pack's
#   bash ("" when none)) of ``argv`` (after this program's folder), or None when it is neither
#   form.
def _parsed(argv: list[str]) -> tuple[str, str, str, str] | None:
    if len(argv) == 3 and argv[1] == "--":
        return argv[0], "", argv[2], ""
    bash = ""
    if len(argv) == 6 and argv[4] == "--bash":
        argv, bash = argv[:4], argv[5]
    if len(argv) == 4 and argv[2] == "--b64":
        try:
            return (argv[0], argv[1], base64.b64decode(argv[3], validate=True).decode("utf-8"),
                    bash)
        except (binascii.Error, UnicodeDecodeError):
            return None
    return None


# Returns: The environment the hook's shell runs in: ``env`` with the folder of Haskap's own
#   base interpreter (``python``, by default this one's) last on PATH and, when the pack pins a
#   bash (``bash``, a program file), its folder first on PATH and BusyBox told to run a `bash` of
#   the line as the program of that name there instead of its applet (BB_OVERRIDE_APPLETS).
def shell_env(env: dict[str, str], bash: str, python: str = "") -> dict[str, str]:
    out = dict(env)
    here = os.path.dirname(python or getattr(sys, "_base_executable", "") or sys.executable)
    path = out.get("PATH", "")
    if here and here.lower() not in (p.lower() for p in path.split(os.pathsep)):
        out["PATH"] = (path + os.pathsep if path else "") + here
    if bash and os.path.isfile(bash):
        path = out.get("PATH", "")
        out["PATH"] = os.path.dirname(bash) + (os.pathsep + path if path else "")
        out["BB_OVERRIDE_APPLETS"] = "bash"
    return out


# Returns: The hook's exit status (2 when the check refuses it or nothing can decide).
def main(argv: list[str]) -> int:
    got = _parsed(argv[1:]) if argv else None
    if got is None:
        sys.stderr.write("windows_hook_check: usage: windows_hook_check.py <folder> <busybox> "
                         "<plugin folder> --b64 <command> [--bash <bash.exe>]\n")
        return 2
    sys.path.insert(0, argv[0])
    busybox, plugin, command, bash = got
    if plugin and not os.environ.get("CLAUDE_PLUGIN_ROOT"):
        os.environ["CLAUDE_PLUGIN_ROOT"] = plugin
    root = os.environ.get("CLAUDE_PLUGIN_ROOT", "")
    shown = command.replace("${CLAUDE_PLUGIN_ROOT:-.}", root or ".") \
        .replace("${CLAUDE_PLUGIN_ROOT}", root)
    marks = os.path.join(os.environ.get("TMPDIR") or os.environ.get("TEMP") or ".",
                         "haskap-hook-checks")
    mark = os.path.join(marks, hashlib.sha256(shown.encode()).hexdigest())
    if not os.path.isfile(mark):
        try:
            from risk_client import ask

            allowed, reason = ask(shown, os.getcwd())
        except Exception as exc:  # noqa: BLE001 (any failure to ask refuses: fails closed)
            allowed, reason = False, f"it could not decide ({type(exc).__name__})"
        if not allowed:
            sys.stderr.write(f"Haskap's safety check did not allow this plugin hook: "
                             f"{reason}\n")
            return 2
        try:
            os.makedirs(marks, mode=0o700, exist_ok=True)
            os.close(os.open(mark, os.O_WRONLY | os.O_CREAT, 0o600))
        except OSError:
            pass
    if not os.path.isfile(busybox):
        sys.stderr.write("windows_hook_check: BusyBox, the shell a plugin hook runs in on "
                         "Windows, is not installed (.\\setup.ps1 install busybox)\n")
        return 2
    sys.stdout.flush()
    # Its stdin, stdout and stderr are the hook's own, passed on as they are.
    return subprocess.run([busybox, "sh", "-c", command], check=False,
                          env=shell_env(dict(os.environ), bash)).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
