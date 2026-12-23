# desktop/windows/build_exe.ps1
# Purpose: Builds the Windows installer (.exe) from a source checkout in one command, first setting
#   up what the build needs where it is missing: the Windows counterpart of `make deb`.
# Used by: `make exe` (Makefile), and the person building on Windows without make:
#   powershell -ExecutionPolicy Bypass -File desktop\windows\build_exe.ps1
#
#   build_exe.ps1               the installer for this PC's architecture (x64 or arm64)
#   build_exe.ps1 arm64         the installer for the other one (x64 or arm64)
#   build_exe.ps1 -NoInstall    say what the build lacks and stop, installing nothing
#
# What the build needs, and what this script does when one is missing (only then):
#   * Python 3.12 (the Python launcher, py -3.12): installs it for this user with the Python
#     install manager (py install 3.12, no administrator), as setup.ps1 does.
#   * The checkout's .venv with the logo renderer (resvg-py and Pillow, each checked against its
#     hash in requirements.lock, as the release workflow's brand-venv action makes it): the
#     build draws the app's icons with it. A .venv that setup.ps1 made already has them.
#   * Node 22.18 or later: not installed here (nodejs.org); says so and stops.
#   * desktop\electron\node_modules: npm ci, the build's pinned packages.
#   * Rust's cargo, which compiles Haskap's native helpers the installer carries: rustup for this
#     user, with winget (Rustlang.Rustup; no administrator).
#   * The MSVC linker Rust uses on Windows: Visual Studio 2022 Build Tools with its C++ workload,
#     with winget (several GB; Windows asks for an administrator's approval).
# Only the installer's build needs these: the installed app needs none of them. The installer is
# written to desktop\electron\dist. Nothing is signed or published.

param(
    [Parameter(Position = 0)][ValidateSet("", "x64", "arm64")][string]$Arch = "",
    [switch]$NoInstall
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 3.0

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Electron = Join-Path $Root "desktop\electron"
$Venv = Join-Path $Root ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$PyVersion = "3.12"
$NodeNeeded = [version]"22.18.0"
$Missing = New-Object System.Collections.Generic.List[string]

# Prints a line.
function Say([string]$Text = "") { Write-Host $Text }

# Prints a message and stops with status 1.
function Fail([string]$Text) { Write-Host ""; Write-Host $Text -ForegroundColor Red; exit 1 }

# With -NoInstall, notes what is missing (said together at the end); otherwise says what is
# about to be installed. Returns: whether to install it.
function Want([string]$What) {
    if ($NoInstall) { $Missing.Add($What); return $false }
    Say "$What`: installing it"
    return $true
}

# Returns: the path of a Python 3.12 interpreter on this computer, or "" when there is none.
function Find-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $found = & py "-$PyVersion" -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { return ([string]$found).Trim() }
    }
    return ""
}

# Returns: whether winget is on PATH; stops with what to do when it is not.
function Require-Winget([string]$What) {
    if (Get-Command winget -ErrorAction SilentlyContinue) { return }
    Fail ("$What is missing and winget, which installs it, is not on this PC. Install it by " +
          "hand, then run this again.")
}

# Puts this user's cargo folder on PATH for this build when rustup installed it there.
function Add-CargoPath {
    $bin = Join-Path $env:USERPROFILE ".cargo\bin"
    if ((Test-Path -LiteralPath (Join-Path $bin "cargo.exe")) -and
        -not (($env:PATH -split ";") -contains $bin)) {
        $env:PATH = "$bin;$env:PATH"
    }
}

# Returns: whether Visual Studio (any edition, Build Tools included) has the MSVC C++ tools for
#   the architecture the build targets.
function Test-Msvc([string]$Target) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (-not (Test-Path -LiteralPath $vswhere)) { return $false }
    $component = if ($Target -eq "arm64") { "Microsoft.VisualStudio.Component.VC.Tools.ARM64" }
                 else { "Microsoft.VisualStudio.Component.VC.Tools.x86.x64" }
    $found = & $vswhere -products * -requires $component -property installationPath 2>$null
    return [bool]$found
}

# The package lines of requirements.lock for the named packages, each with its hashes.
function Lock-Lines([string[]]$Names) {
    $lines = Get-Content -LiteralPath (Join-Path $Root "requirements.lock")
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($name in $Names) {
        $on = $false
        foreach ($line in $lines) {
            if (-not $on -and $line.StartsWith("$name==")) { $on = $true }
            if ($on) {
                $out.Add($line)
                if (-not $line.TrimEnd().EndsWith("\")) { break }
            }
        }
        if (-not $on) { Fail "requirements.lock pins no $name. Nothing was built." }
    }
    return $out
}

if (-not $Arch) {
    $Arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
}
Say "Building the Haskap installer for Windows on $Arch"

# Python 3.12 and .venv with the logo renderer.
$Base = Find-Python
if (-not $Base -and (Want "Python $PyVersion")) {
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
        Fail ("The build needs Python $PyVersion. Install the Python install manager from " +
              "https://www.python.org/downloads/windows/, then run this again.")
    }
    & py install $PyVersion
    $Base = Find-Python
    if (-not $Base) { Fail "Installing Python $PyVersion did not finish (above). Run this again." }
}
$brand = $false
if (Test-Path -LiteralPath $Py) {
    & $Py -I -c "import resvg_py, PIL" *> $null
    $brand = $LASTEXITCODE -eq 0
}
if (-not $brand -and $Base -and (Want "The logo renderer in .venv (resvg-py, Pillow)")) {
    if (-not (Test-Path -LiteralPath $Py)) {
        & $Base -m venv $Venv
        if ($LASTEXITCODE -ne 0) { Fail "Making .venv failed (above). Run this again." }
    }
    $list = Join-Path ([IO.Path]::GetTempPath()) ("haskap-brand-" + [guid]::NewGuid() + ".txt")
    Set-Content -LiteralPath $list -Value (Lock-Lines @("resvg-py", "pillow")) -Encoding ascii
    try {
        & $Py -m pip install --quiet --disable-pip-version-check --require-hashes `
            --only-binary :all: -r $list
        if ($LASTEXITCODE -ne 0) { Fail "Installing resvg-py and Pillow failed (above). Run this again." }
    } finally {
        Remove-Item -LiteralPath $list -Force -ErrorAction SilentlyContinue
    }
}

# Node and the build's npm packages.
$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) {
    Fail "The build needs Node $NodeNeeded or later (https://nodejs.org). Install it, then run this again."
}
$have = [version]((& node --version).TrimStart("v").Split("-")[0])
if ($have -lt $NodeNeeded) {
    Fail "Node $have is older than the build needs ($NodeNeeded or later, https://nodejs.org)."
}
if (-not (Test-Path -LiteralPath (Join-Path $Electron "node_modules")) -and
    (Want "The build's npm packages (npm ci)")) {
    Push-Location $Electron
    try {
        & npm ci
        if ($LASTEXITCODE -ne 0) { Fail "npm ci failed (above). Run this again." }
    } finally { Pop-Location }
}

# Rust's cargo.
Add-CargoPath
if (-not (Get-Command cargo -ErrorAction SilentlyContinue) -and (Want "Rust (rustup, for this user)")) {
    Require-Winget "Rust"
    & winget install --id Rustlang.Rustup -e --silent --accept-package-agreements `
        --accept-source-agreements
    Add-CargoPath
    if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
        Fail "Installing Rust did not finish (above). Run this again."
    }
}

# The MSVC linker.
if (-not (Test-Msvc $Arch) -and (Want "Visual Studio 2022 Build Tools with the C++ workload")) {
    Require-Winget "The MSVC C++ build tools"
    Say "  (several GB; Windows asks for an administrator's approval)"
    $add = "--add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
    if ($Arch -eq "arm64") { $add += " --add Microsoft.VisualStudio.Component.VC.Tools.ARM64" }
    & winget install --id Microsoft.VisualStudio.2022.BuildTools -e --accept-package-agreements `
        --accept-source-agreements --override "--quiet --wait --norestart $add"
    if (-not (Test-Msvc $Arch)) {
        Fail "Installing the MSVC C++ build tools did not finish (above). Run this again."
    }
}

if ($NoInstall -and $Missing.Count -gt 0) {
    Say ""
    Say "The build needs, and this PC lacks:"
    foreach ($m in $Missing) { Say "  - $m" }
    Fail "Run this again without -NoInstall to install them. Nothing was built."
}

# The build itself.
Push-Location $Electron
try {
    $env:CSC_IDENTITY_AUTO_DISCOVERY = "false"
    & node build.cjs windows $Arch
    if ($LASTEXITCODE -ne 0) { Fail "The build failed (above)." }
} finally { Pop-Location }

$built = @(Get-ChildItem -LiteralPath (Join-Path $Electron "dist") -Filter "*-win-$Arch.exe" |
           Where-Object { $_.Name -notmatch "__uninstaller" } |
           Sort-Object LastWriteTime -Descending)
if ($built.Count -eq 0) { Fail "The build finished but wrote no installer to desktop\electron\dist." }
Say ""
Say ("Built " + $built[0].FullName)
Say "Install it by opening it. It is not signed, so Windows SmartScreen may ask first: More info, Run anyway."
