# tests/entries/test_gstack_browser_signins.py
# Purpose: gstack's setup-browser-cookies in a run (adapters/gstack_adapter/browser_signins.py and
#   its shims): the sign-ins of the sites the person chose, from a Chromium-family browser on this
#   computer, reach the run as gstack's own import reads them, and nothing else does.
# Used by: pytest.
#
# A stand-in Chrome profile (its Cookies database as Chrome keeps it, values encrypted as Chrome
# does on Linux: v10 under "peanuts", v11 under the keyring's password, each with its 32-byte
# prefix) and a stand-in secret-tool answering the keyring's password.

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.gstack_adapter import browser_signins as bs
from harness.entries import registry

ADAPTER = Path(bs.__file__).resolve().parent
KEYRING = "the-keyring-password"

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="the stand-in profile is Chrome's on Linux")


def _enc(prefix: bytes, password: str, host: str, value: str) -> bytes:
    plain = hashlib.sha256(host.encode()).digest() + value.encode()
    return prefix + bs.encrypt(bs.derive(password, 1), plain)


# Makes a Chrome profile "Default" (its name "Work") under home with cookies for github.com (its
# own and its subdomains'), example.org and bank.test.
def _profile(home: Path) -> Path:
    d = home / ".config" / "google-chrome"
    (d / "Default").mkdir(parents=True)
    (d / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Work"}}}, "os_crypt": {"encrypted_key": "secret"}}))
    con = sqlite3.connect(d / "Default" / "Cookies")
    con.execute("CREATE TABLE meta(key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
    con.execute("INSERT INTO meta VALUES ('version', '24')")
    con.execute("CREATE TABLE cookies(creation_utc INTEGER, host_key TEXT, name TEXT, value TEXT,"
                " encrypted_value BLOB, path TEXT, expires_utc INTEGER, is_secure INTEGER,"
                " is_httponly INTEGER, has_expires INTEGER, samesite INTEGER)")
    rows = [(".github.com", "user_session", "", _enc(b"v11", KEYRING, ".github.com", "gh-session")),
            ("github.com", "_gh_sess", "", _enc(b"v10", "peanuts", "github.com", "gh-old")),
            ("github.com", "plain", "visible", b""),
            ("example.org", "sid", "", _enc(b"v11", KEYRING, "example.org", "ex")),
            (".bank.test", "auth", "", _enc(b"v11", KEYRING, ".bank.test", "bank-secret"))]
    con.executemany("INSERT INTO cookies VALUES (1, ?, ?, ?, ?, '/', 0, 1, 1, 0, 0)", rows)
    con.commit()
    con.close()
    return d


# A secret-tool on this computer's PATH that knows the keyring's password for Chrome.
@pytest.fixture
def keyring(tmp_path, monkeypatch):
    bin_ = tmp_path / "hostbin"
    bin_.mkdir()
    tool = bin_ / "secret-tool"
    tool.write_text(f'#!/bin/sh\n[ "$2 $3" = "Title Chrome Safe Storage" ] && echo {KEYRING} '
                    '&& exit 0\nexit 1\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    return tool


def _gstack_reads(db: Path, password: str, host: str) -> dict[str, str]:
    # As gstack's decryptCookieValue on Linux: v10 under "peanuts", v11 under the keyring's.
    keys = {b"v10": bs.derive("peanuts", 1), b"v11": bs.derive(password, 1)}
    con = sqlite3.connect(db)
    out = {}
    for name, value, ev in con.execute("SELECT name, value, encrypted_value FROM cookies "
                                       "WHERE host_key IN (?, ?)", (host, "." + host)):
        out[name] = value or bs.decrypt(keys[bytes(ev[:3])], bytes(ev[3:]))[32:].decode()
    con.close()
    return out


# Setup lists the profile by its own name and its sites with their cookies (a site's own and its
# subdomains' together), and keeps the choice, checking the cookies can be read here.
def test_profiles_sites_and_the_choice(tmp_path, keyring):
    home = tmp_path / "home"
    _profile(home)
    assert bs.profiles(home) == [{"browser": "Chrome", "profile": "Default", "label": "Work"}]
    assert bs.sites("Chrome", "Default", home) == [
        {"site": "github.com", "cookies": 3}, {"site": "bank.test", "cookies": 1},
        {"site": "example.org", "cookies": 1}]
    got = bs.choose("gstack", "Chrome", "Default", ["github.com", "example.org"], home)
    assert got["sites"] == ["example.org", "github.com"] and got["label"] == "Work"
    assert got["readable"] == got["cookies"] == 4 and got["problem"] == ""
    assert bs.chosen("gstack")["sites"] == ["example.org", "github.com"]
    with pytest.raises(ValueError):
        bs.choose("gstack", "Chrome", "Default", ["nothere.test"], home)
    with pytest.raises(ValueError):
        bs.sites("Chrome", "../Default", home)
    bs.forget("gstack")
    assert bs.chosen("gstack") is None


# Without the keyring's password the v11 cookies cannot be read, and Setup says why.
def test_without_the_keyring_setup_says_so(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _profile(home)
    monkeypatch.setattr(bs, "keyring_password", lambda b: None)
    got = bs.choose("gstack", "Chrome", "Default", ["github.com"], home)
    assert got["readable"] == 2 and got["cookies"] == 3
    assert got["problem"] == "keyring"


# The run is given the chosen sites' cookies alone, each value as the browser had it but under
# the run's own key, at the place gstack reads it, with a Local State naming that profile alone
# (no key of the browser's); the shim answers that browser's lookup with the run's key, and no
# other lookup. Nothing is given when nothing was chosen.
def test_a_run_gets_the_chosen_sites_alone_under_its_own_key(tmp_path, keyring):
    home, jail_home = tmp_path / "home", Path("/home/user")
    _profile(home)
    assert bs.prepare("gstack", tmp_path / "none", jail_home, host_home=home) == ([], {})
    bs.choose("gstack", "Chrome", "Default", ["github.com"], home)
    out = tmp_path / "out"
    binds, env = bs.prepare("gstack", out, jail_home, host_home=home)
    assert binds == [("--ro-bind", str(out / "browser"), str(jail_home / ".config/google-chrome")),
                     ("--ro-bind", str(out / "key"), str(jail_home / ".cache/haskap-browser-signins"))]
    assert env == {bs.KEY_ENV: str(jail_home / ".cache/haskap-browser-signins")}
    db = out / "browser" / "Default" / "Cookies"
    hosts = {h for (h,) in sqlite3.connect(db).execute("SELECT host_key FROM cookies")}
    assert hosts == {"github.com", ".github.com"}
    assert json.loads((out / "browser" / "Local State").read_text()) == {
        "profile": {"info_cache": {"Default": {"name": "Work"}}}}
    service, app, password = (out / "key" / "key").read_text().splitlines()
    assert (service, app) == ("Chrome Safe Storage", "chrome") and password != KEYRING
    # Every encrypted value is now v11 under the run's password; the keyring's no longer opens it.
    evs = [bytes(ev) for (ev,) in sqlite3.connect(db).execute(
        "SELECT encrypted_value FROM cookies WHERE value = ''")]
    assert evs and all(ev[:3] == b"v11" for ev in evs)
    assert _gstack_reads(db, password, "github.com") == {
        "user_session": "gh-session", "_gh_sess": "gh-old", "plain": "visible"}
    with pytest.raises(ValueError):
        bs.decrypt(bs.derive(KEYRING, 1), evs[0][3:])
    # The shim, as gstack calls it (by name, with the run's folder in its environment).
    shim = ADAPTER / "shim" / "secret-tool"
    run = lambda *a: subprocess.run([str(shim), *a], capture_output=True, text=True,  # noqa: E731
                                    env={"PATH": "/usr/bin:/bin", bs.KEY_ENV: str(out / "key")})
    assert run("lookup", "Title", "Chrome Safe Storage").stdout.strip() == password
    assert run("lookup", "xdg:schema", "chrome_libsecret_os_crypt_password_v2", "application",
               "chrome").stdout.strip() == password
    for other in (("lookup", "Title", "Brave Safe Storage"), ("store", "x"),
                  ("lookup", "xdg:schema", "other", "application", "chrome")):
        got = run(*other)
        assert got.returncode == 1 and got.stdout == ""


# gstack's manifest gives it: its stand-ins installed and on its PATH where gstack asks them,
# and its runs given the sign-ins (pack.browser_signins); the skill is offered.
def test_gstack_offers_it():
    m = registry.get("gstack").manifest
    assert m.pack.browser_signins
    assert m.pack.platform_tools["linux-x64"]["secret-tool"] == "bin/secret-tool"
    assert m.pack.platform_tools["darwin-arm64"]["security"] == "bin/security"
    assert "setup-browser-cookies" in {s.name for s in m.pack.skills}


# The run's broker makes the copy beside the run's /tmp before gstack's host starts, and removes
# it when the run ends; none is made when nothing was chosen.
def test_the_broker_gives_it_and_removes_it_when_the_run_ends(tmp_path, keyring, monkeypatch):
    from harness.entries import broker

    home = tmp_path / "home"
    _profile(home)
    monkeypatch.setattr(bs, "_home", lambda h=None: Path(h or home))
    private = tmp_path / "run" / "tmp"
    private.mkdir(parents=True)
    b = broker.Broker(private / "b.sock", private_tmp=private, writable=[])
    pack = registry.get("gstack")
    assert b._browser_signins(pack, Path("/home/user")) == ([], {})
    bs.choose("gstack", "Chrome", "Default", ["example.org"], home)
    binds, env = b._browser_signins(pack, Path("/home/user"))
    made = Path(binds[0][1]).parent
    assert made.parent == private.parent and made.name.startswith("tmp.browser-signins-")
    assert (made / "browser" / "Default" / "Cookies").is_file() and env
    b.stop()
    assert not made.exists()
