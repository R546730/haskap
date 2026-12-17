# Windows (experimental)

Native Windows support is **experimental**. Haskap runs on Windows itself, with no Docker,
WSL or virtual machine, and has been run on a Windows 11 PC (x64): the sandbox passes every
check, the app starts and serves its interface, catalog entries with a Windows build install
and run confined, and Haskap's own checks and git run confined. Windows 10 and Windows on Arm
have not been run yet. The desktop app keeps its Docker backend unless you opt in (below).

## Installing from a checkout

You need Windows 10 (1809 or later) or 11, git, and the Python install manager (from
python.org, or "Python Install Manager" in the Microsoft Store). No administrator rights.

```powershell
git clone https://github.com/haskap-oss/haskap
cd haskap
.\setup.ps1
```

`setup.ps1` is `setup.sh`'s Windows form, with the same commands: it installs Python 3.12 for
you when it is missing, makes Haskap's own Python environment from `requirements.lock` (each
package checked against its hash), checks this PC, installs what is missing, starts Haskap in
the background and opens its setup page. `.\setup.ps1 status`, `.\setup.ps1 stop`,
`.\setup.ps1 check`, `.\setup.ps1 install entry:<id>` and `--required-only` work as they do on
Linux. If PowerShell refuses to run scripts, run it once as
`powershell -ExecutionPolicy Bypass -File .\setup.ps1`.

## What it does

Each catalog entry runs in its own AppContainer with no network and no capabilities. It can
reach only the folders it is given, and every process it starts belongs to a job object that
ends them all when the run finishes. The entry reaches its model and the web only through
Haskap's proxy, as on Linux and macOS. Haskap's own confined work (git in a copy an agent
wrote, the target's checks, the archive reader) runs the same way, in a jail of its own.

Before anything runs confined, Haskap checks that the confinement really works: secrets stay
hidden, read-only folders stay read-only (also inside a writable one), no internet, and the
whole process tree ends. If any check fails, it refuses to run entries natively.
`harness sandbox-check` (`.\.venv\Scripts\python.exe -m harness.cli sandbox-check`) shows each
check.

Haskap's own folder lets in only you (and Windows' SYSTEM and Administrators), wherever it is.
The first time a jail runs, Haskap's Python folder and its Python environment are made readable
by every AppContainer, as Program Files is (they hold only public code), so later launches start
in about a second.

These catalog entries name Windows, and each installs there: auto-editor, gitleaks, opengrep
(and its rules), OSV-Scanner, Ruff, ShellCheck, typos and Vale (gitleaks has also been run
confined from start to end). Every download is checked against its pinned digest. Tar
archives are unpacked by Haskap itself, because the last Python 3.12 installer for Windows
(3.12.10) has the known `tarfile` filter bypasses; nothing in one becomes a link.

Some pinned sources have paths longer than Windows' old 260-character limit (opengrep's tests
do). Haskap tells git to accept them; Python needs Windows' long paths setting on (off by default;
the Python installer offers to turn it on). If an install says a path is too long, an
administrator can turn it on once:
`Set-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem LongPathsEnabled 1`.

Git in Haskap's sandbox (an agent's change, a crew's copy) looks at every folder above the
repository before it writes, and the GitHub Copilot CLI's module loader looks at every folder
above its files, the drive's root too. Windows lets no sandboxed program see `C:\Users` or
`C:\` themselves. `.\setup.ps1 check` says so under "Sandboxed git". An administrator can
allow it once (each folder's name and dates only, nothing in it), in an administrator
PowerShell: `icacls "C:\" /inheritance:d /grant:r *S-1-15-2-1:(RA,S)` and
`icacls "C:\Users" /inheritance:d /grant:r *S-1-15-2-1:(RA,S)`. Keep `/inheritance:d`: on an
install whose `C:\` entries are marked inherited, writing the root's list without it removes
every entry, and then no one can list `C:\`. A target's tests, Haskap's checks and the catalog
entries do not need it.

Codex on the ChatGPT plan, Claude Code on the Claude plan, GitHub Copilot, and the GLM and Kimi
Code plans run in the sandbox too. Each reaches only its own provider's hosts, through a gate Haskap runs
outside the sandbox. Kimi Code's server is reached through a relay inside its sandbox, because
Windows lets nothing outside an AppContainer connect to a program inside one.

Three things work differently for a program in Windows' sandbox, and Haskap allows for each:

- Node: a program in an AppContainer may make a named pipe only under its own
  `\\.\pipe\LOCAL\`, and Node's own pipes for a child's input and output are named
  elsewhere, so Node would stop for good at the first program it starts with pipes (a hook, an
  MCP server). Haskap's sandbox gives every Node program a small preload, in `NODE_OPTIONS`
  after any options of its own, that makes those pipes where Windows allows them. The same
  preload gives `fork`'s message channel (and `spawn` with an `ipc` entry in its stdio, in
  Node's JSON serialization): the child connects to a pipe under `\\.\pipe\LOCAL\` by name, and
  its own copy of the preload gives it `process.send` and `'message'`. Passing a socket or
  server over that channel, and Node's "advanced" serialization, are not supported there.
- Python 3.12.4 and later make a private folder (`tempfile.mkdtemp`, pytest's cache and
  `tmp_path`) with an access list of its own, which a program in an AppContainer may not set, and
  Python then tries again without end. Haskap's sandbox puts a `sitecustomize` first on
  `PYTHONPATH` that makes such folders with the access list they inherit, which in the sandbox
  is already private to you and the sandbox. A project's own `sitecustomize` still runs after
  it. A Python program started with `-I` or `-E` does not get it.
- `cmd.exe` in the sandbox cannot start a program named by its full path (it says "Access is
  denied"), but starts one it finds on `PATH`. Haskap's hooks are written that way. A test
  command that is only a program named by its full path and its arguments is started directly,
  without `cmd.exe`; one that uses `cmd.exe` itself (`&&`, `>`, `set`, `%VAR%`) must name its
  programs as `PATH` finds them (`python -m pytest`, not `C:\...\python.exe -m pytest`).

ShellCheck's "fix" applies its changes with git: install Git for Windows in Program Files,
where every sandboxed program may run it.

Commands an agent runs in Haskap's workspace run in BusyBox's POSIX shell (busybox-w32, pinned
by sha256 in `config/toolchains.yaml`), confined like the rest, with no network: Git for
Windows' sh ends at once inside an AppContainer, and Haskap's command check reads POSIX shell.
Setup installs it; `.\setup.ps1 install busybox` installs it on its own. Its folder also holds a
`python3` that runs Haskap's Python, which has no `python3.exe` on Windows. Without it, workspace
commands are refused, saying why, and reading, writing, searching and extracting files in the
workspace still work.

Windows starts a program by name only if it is an `.exe`, and cannot run a `#!` script at all.
Where Haskap needs such a program (a host agent's wrapper inside an orchestrator, a skill pack's
tool, Haskap's checked shell and checked server, Codex Security's `CODEX_CLI_PATH`), it writes a
small `.exe` from distlib's launcher (`t64.exe` from distlib 0.4.5, pinned by sha256 in
`config/toolchains.yaml` and installed with BusyBox) with the command it runs inside: a tool
script runs on the interpreter its `#!` line names (the pack's own Python, Haskap's, BusyBox's
sh or the pinned Node), and Haskap's shells run their checked lines in BusyBox's sh. A tool
whose interpreter has no Windows form (Ruby, Perl) is refused, saying so.

Windows has no exec: BusyBox's sh imitates it by starting the program and waiting for it. When
that sh is the first program of a jail and its last command is another program (`sh -c "a; b"`
where `b` is not a shell built-in), what `b` writes is lost inside an AppContainer, whatever `b`
is. Ending such a line in `; exit $?` keeps `b` an ordinary child, and its output arrives.

A program that holds a run's grant keeps it from the commands it starts: they are started
without it, and on Windows the program's process lets no other process of its AppContainer open
it (its access list names only you and SYSTEM; a process of the same AppContainer could
otherwise read its memory). A process of one run cannot open another run's at all: each run is
an AppContainer of its own.

Entries that check every command before it runs (on Linux, seccomp stops each exec and asks
Haskap) are checked on Windows too: the jail's launcher starts the entry as the debugger of its
whole process tree, a right Windows gives you over the programs you start, with no
administrator. Each new process waits before its first instruction while Haskap reads its
program and command line and asks the same safety check as on Linux. A refused program is ended
before it runs; its exit code is 126, and a line on its standard error says why. A process that
switches off the debugger's hold on its own children ends the whole jail. Every start is written
to the run's exec record.

An entry's jail has no network of its own (its AppContainer is given no internet capability):
its one way out is a forwarder inside the jail to Haskap's gate, which its proxy variables
(`HTTPS_PROXY`, and `HTTP_PROXY` for an entry that reads the public web) name, with
`NODE_USE_ENV_PROXY=1` for Node. Its own hosts, the public web pages it reads (ports 80 and 443
only, checked and recorded by the same gate as on Linux) and the model hosts its tools hard-code
all go through it: for those, the forwarder stands in for the host with a certificate from the
run's own authority, trusted only inside the jail, and sends the request to Haskap's proxy on
the run's grant. A program that ignores its proxy variables reaches nothing at all.

WHOIS look-ups (GuardDog's) and the person's own service hosts that an entry's accounts name
(a GitHub Enterprise Server, an S3-compatible server) go through the same way out, by name.
There is no transparent way out, so nothing redirects their ports. A client that honours
`HTTPS_PROXY` asks the gate for the host and port, and the gate allows a service host on its own
ports and a WHOIS server, by its name, on port 43. A Python program's own socket to one of those
ports (python-whois opens one itself) is carried the same way by the jail's `sitecustomize`
(`HASKAP_TUNNEL_PORTS`); an asyncio client's own socket to such a port is not carried yet.
Mail address checks (lychee's `--include-mail`) still need the jail's own resolver for MX
look-ups, so they are not offered on Windows yet.

An AppContainer shares the PC's TCP ports. A server the person runs on this PC (a Qdrant
server, a model server on `localhost`, a target app) already holds its own port, so the forwarder
in the jail listens on a free port instead. Every `localhost:PORT` and `127.0.0.1:PORT` in the
program's arguments and environment is rewritten to that port, and the forwarder carries each
connection to the real server through the way out. A port named only in a file the program reads
is not rewritten.

An entry's installation, a pinned toolchain's folder and a pinned upstream source hold only
public code. The first jail that reads one makes it readable by every AppContainer, as Program
Files is, once. Later launches then add and remove no access-list entries on their thousands of
files. All Haskap processes on the PC take one lock to change an access list, so this keeps
launches from waiting on each other.

An installation is built in a temporary folder that Python makes private to you (its access
list inherits nothing), and Windows keeps a folder's access list when it is moved. So once an
installation is in place, Haskap gives it, and every file in the shared data store, the access
list of the folder it is now in. An entry's data files (model weights) are copies of the store's
on Windows, not hard links. A hard link would share one access list across every installation
that holds the file, so one jail's grant and revoke would reach another's. The copies use more
disk space.

A confirmed target app on your PC's loopback (a server you run, which an entry with a target
scans or tests) is reached through the same way out's proxy, and the gate lets it reach only that
address. On Windows a jail's loopback ports are your PC's, so no listener in the jail can take the
target's own port (as one does on Linux). A port an entry exposes to your PC for a run (OWASP
ZAP's proxy for your browser) is always at a port Windows picks, never the jail program's own.

OWASP ZAP runs without containers on Windows x64, in its own jail: ZAP's own 2.17.0
cross-platform release on Eclipse Temurin's Java 21 JRE, both pinned by sha256, started as
`java.exe -jar zap-2.17.0.jar`, never its `zap.bat`. Its baseline, full and API scans run ZAP's
Automation Framework on a plan Haskap writes, with the same steps and the same JSON, HTML, Markdown
and XML reports as its scan scripts. Those take only `-m`, `-T`, `-z`, `-I` and `-s` of the
scripts' options there; the others drive its Linux container's scripts and are refused. Its
automation, daemon and proxy entry points run as on Linux. Its upstream proxy is the jail's way
out. Its GUI is not there: on Linux it is Webswing from ZAP's Docker image.

A Python package that an entry needs and whose project publishes only its source (Docling's
webrtcvad, GPT Researcher's sgmllib3k) is built as the entry installs, in a jail of its own
with no network, as on Linux: the pinned Zig (`config/toolchains.yaml`, Zig's own Windows build)
is its C and C++ compiler, named to setuptools as its MinGW compiler, so neither Visual Studio
nor any other compiler on your PC is used. The first build of an installation takes a few
minutes more while Zig prepares its C library. An entry's Python environment is compiled as it
installs (its `.pyc` files), because in the sandbox its folder is read-only and Python would
otherwise compile every module again at each start.

A program that an entry needs and whose project ships it for Windows only as an installer (the
Tesseract OCR engine OCRmyPDF and Docling use, and Ghostscript for OCRmyPDF) is never run as an
installer. Haskap downloads it, checks it against its pinned sha256 and takes its files out with
the pinned 7-Zip (`config/toolchains.yaml` `seven_zip`), which reads installers made with NSIS.
7-Zip runs in a jail of its own that has no network, reads only the installer and writes only an
empty folder. Haskap then copies the files it needs into the entry's installation, leaving out
the installer's own plug-ins and uninstaller. 7-Zip itself is taken out of 7-Zip's installer the
same way, by its standalone `7zr.exe`. The first such install takes a few minutes more. OCRmyPDF's
`--clean` and its higher `--optimize` levels need unpaper, jbig2enc and pngquant, which have no
pinned Windows builds yet: on Windows, OCRmyPDF stops and says which program is missing.

An entry that needs a display (on Linux an Xvfb of its own: Blender, Godot, text-to-cad's
snapshots) is given a desktop of its own on Windows: a new desktop in your sign-in's window
station that only you, the system and that run's AppContainer may use, made when the run starts
and closed when it ends. Its windows are never on your screen, it cannot read or send input to
your windows, and it has your graphics card's OpenGL as any program does. No administrator is
needed.

An entry's model cache is shown to its run at the cache folder's own place. Windows' Hugging
Face client keeps copies, not links, in it. For an entry that keeps its other downloads too,
each pinned repository's place among them is a junction to its checked files during the run,
since the jail cannot show one folder over a place in another. Haskap never follows a junction
it finds in a cache: it removes it as a link, and the folder it led to is left alone.

A checkout in OneDrive works. OneDrive and the virus scanner read new files before letting
them be moved, so Haskap waits for them (up to a minute for a folder) rather than failing.

An install makes its files in a private staging folder (Python's `tempfile.mkdtemp`, whose
access list passes nothing on). When it moves an installation, a toolchain, or a pinned data
file of the shared data store into place, Haskap makes it take its access list from the
folder it now sits in, so the sandbox's grants on that folder reach it.

Bernstein runs on Windows x64. It finds its agents' wrappers on its PATH as `.exe` programs,
runs the person's test command in the pinned BusyBox's sh (in place of `/bin/sh`), and uses
your PC's git. Its task server listens on a free loopback port, since a jail's loopback ports
are your PC's. On Linux an agent's wrapper reads the run's grant from Bernstein's own process
through `/proc`, as Bernstein gives its agents an environment of its own; no process of a
Windows jail can read another's start environment, so there Bernstein lets the grant's one
variable through to its agents and closes its own process to every other process of the jail.
The commands its agents run still never get it.

mini-swe-agent runs on Windows x64. The commands it runs (it runs them with `shell=True`, which
is cmd.exe on Windows) run in the pinned BusyBox's sh, as on Linux they run in `/bin/sh`, each
checked first. Its prompts, which need a console on Windows, read end of input as they do
anywhere without a terminal. Its inspector runs in ttyd's own Windows build of the same release
(1.7.7, pinned by sha256), a terminal served on the jail's loopback and opened from the run's
page. ttyd names the two pipes of each terminal session `\\.\pipe\ttyd-term-...`, and a process
in an AppContainer may make pipes only under `\\.\pipe\LOCAL\`, so the copy a run starts names
them there (the same two strings, of the same length; the pinned file is not changed). jless,
which the inspector opens a step in, has no Windows build: the inspector says it is not
installed, as on Linux arm64. Its SWE-bench entry points need Haskap's container daemon, which
Windows does not have without WSL.

Qwen Code runs on Windows in the same sandbox, each with Haskap's check before every
command and its connection's grant kept from every program it starts:

- Qwen Code runs on its pinned Windows Node. Haskap starts its bundled CLI directly, as its
  launcher would, because the launcher would start it as a second program. Its commands run
  in Windows PowerShell (its own choice when `ComSpec` names PowerShell). Haskap's Node preload
  also removes the variables `HASKAP_CLIENT_ONLY` names from every program Node starts,
  because Qwen Code does not remove its key from its commands itself.

A project's own settings, servers and hooks for it are not given on Windows, and the
run says so: on Linux they run through Haskap's checked shell and server.

## What does not work on Windows yet

- Catalog entries without a Windows build (most of the catalog today: each needs a Windows
  pin), and entries that need system packages, a browser, containers or the GPU.
- OpenCode: on Linux each command it runs is kept from its connection's grant by a sandbox of
  its own. On Windows a command runs in OpenCode's own AppContainer, which could read
  OpenCode's memory unless OpenCode's process closes itself to the container as Haskap's grant
  guard does; that, and a Windows form of its start and its confined shell (POSIX scripts
  today), are not done yet, so it is not run on Windows.
- Google Chrome must be installed by hand.
- Roo Code CLI: Roo Code publishes no Windows build (its releases have Linux and macOS
  tarballs only, and its `install.sh` refuses Windows), and its repository is archived.
- Ralph Orchestrator: its project publishes no Windows build ("Windows excluded: Ralph requires
  Unix PTY and signal handling"), and its source does not build for Windows (it needs the
  Unix-only nix crate on every platform).
- Gas City: its project publishes no Windows build, its `gc` locks files with `flock`, which Go
  has not on Windows, and every session of a city runs in tmux, which has no Windows build.
- Running an entry on a saved machine: the machine agent is a Linux program (bubblewrap,
  Linux's resource limits), and a machine is given this PC's installation of the entry, which
  is a Windows one, so a Linux machine refuses it.
- Voice input and voice calls on Windows on ARM (ONNX Runtime 1.23.2, which the voice call's
  end-of-turn model runs on, has no wheel for it), and tool search's model there (PyTorch's
  CPU build is pinned for x64). On x64 all three work.

## The desktop app

The desktop app stays on its Docker backend unless you opt in:

```powershell
$env:HASKAP_DESKTOP_BACKEND = "native-windows"
```

`HASKAP_NATIVE_WORKFLOWS=0` turns native runs off again.

## Checking it on your PC

From a Haskap checkout, with Python 3.12:

```powershell
py -3.12 scripts\windows_check.py
```

It needs no administrator rights, undoes everything it changes, and prints one line per
check. It exits 0 only when all of them pass. Please report the output in an issue,
whether it passes or fails.
