# tests/installation/test_pin_versions.py
# Purpose: Checks that a program pinned for several platforms is the same release on each: every
#   platform's download in config/toolchains.yaml names the version its declaration gives, and the
#   native Mac app's own pins of Codex and Claude Code (harness.subscription.native_codex,
#   native_claude, desktop/electron/signin.cjs) are the ones config/toolchains.yaml gives macOS. So a
#   new pin made for Linux alone fails here instead of leaving macOS or Windows on the old release.
# Used by: pytest (scripts/run_tests.py collects it).
#
# These read the real files: nothing is downloaded or installed.

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchains
from harness.subscription import native_claude, native_codex

ROOT = Path(__file__).resolve().parents[2]
RAW = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))
# Declarations whose download names something other than the version: what every platform's
# download names instead, and why.
NAMES_OTHERWISE = {
    # The portable-ffmpeg-full wheel carries ffmpeg 9.0.2; the wheel's own version is 0.5.0.
    "ffmpeg": "portable_ffmpeg_full-0.5.0-",
}


# Returns: [(declaration, platform tag or "" for its own keys, version, url)] for every download of a
#   declaration that gives a version: a refusal ("unavailable") has none, and one pinned by its
#   signer (Google Chrome for Mac: team_id) is always the publisher's current build.
def downloads() -> list[tuple[str, str, str, str]]:
    out = []
    for name, decl in RAW.items():
        if not isinstance(decl, dict):
            continue
        for tag in ("", *sorted(toolchains.BLOCK_KEYS & set(decl))):
            block = decl if not tag else decl[tag]
            if not isinstance(block, dict) or "unavailable" in block or "team_id" in block:
                continue
            version = str(block.get("version") or decl.get("version") or "")
            url = str(block.get("url") or (decl.get("url") if tag else "") or "")
            if version and url:
                out.append((name, tag, version, url))
    return out


# Checks the list above is the real one: every program pinned for macOS or Windows is in it.
def test_every_platform_download_is_read():
    seen = {(n, t) for n, t, _v, _u in downloads()}
    assert {("codex", "darwin-arm64"), ("codex", "win32-x64"), ("claude_code", "darwin-x64"),
            ("node", "win32-arm64"), ("python_runtime", "darwin-arm64"), ("ffmpeg", "aarch64"),
            ("browser", "win32-x64")} <= seen
    assert len(seen) > 60


# Checks every platform's download names its declaration's version (or what NAMES_OTHERWISE
#   gives): a version moved on one platform alone fails here.
@pytest.mark.parametrize(("name", "tag", "version", "url"), downloads(),
                         ids=[f"{n}-{t or 'linux-x64'}" for n, t, _v, _u in downloads()])
def test_each_download_names_its_version(name, tag, version, url):
    want = NAMES_OTHERWISE.get(name, version)
    assert want in url, (f"{name} ({tag or 'linux-x64'}) downloads {url}, which does not name "
                         f"{want}: move every platform's pin together")


# Checks each NAMES_OTHERWISE entry still holds (a declaration that names its version again
#   leaves it).
@pytest.mark.parametrize("name", sorted(NAMES_OTHERWISE))
def test_names_otherwise_is_still_needed(name):
    assert all(str(RAW[name]["version"]) not in u for n, _t, _v, u in downloads() if n == name)


# Checks the native Mac app's Codex is the one config/toolchains.yaml pins for Apple silicon: the
#   same version, tarball and sha512.
def test_the_mac_apps_codex_is_the_pinned_one():
    decl, mac = RAW["codex"], RAW["codex"]["darwin-arm64"]
    assert native_codex.VERSION == str(decl["version"])
    assert native_codex.PACKAGE_URL == mac["url"]
    assert native_codex.PACKAGE_INTEGRITY == "sha512-" + mac["sha512"]
    assert native_codex.PACKAGE_MEMBER == mac["binary"]
    assert native_codex.VERSION in native_codex.CHAT_VERSIONS


# Checks the native Mac app's Claude Code is the one config/toolchains.yaml pins for each Mac: the
#   same version and executable sha256, in Python and in the desktop app's sign-in alike.
def test_the_mac_apps_claude_code_is_the_pinned_one():
    decl = RAW["claude_code"]
    assert native_claude.SUPPORTED_VERSION == str(decl["version"])
    assert native_claude.PUBLISHED_SHA256 == {"arm64": decl["darwin-arm64"]["binary_sha256"],
                                              "x86_64": decl["darwin-x64"]["binary_sha256"]}
    signin = (ROOT / "desktop/electron/signin.cjs").read_text(encoding="utf-8")
    assert re.search(r"const SUPPORTED_VERSION='([^']+)'", signin)[1] == native_claude.SUPPORTED_VERSION
    shown = dict(re.findall(r"(arm64|x86_64):'([0-9a-f]{64})'",
                            re.search(r"const PUBLISHED_SHA256=\{([^}]*)\}", signin)[1]))
    assert shown == native_claude.PUBLISHED_SHA256
