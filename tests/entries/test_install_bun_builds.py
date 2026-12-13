# tests/entries/test_install_bun_builds.py
# Purpose: Checks a release's Bun builds (install.bun_builds: gstack's compiled tools) and a
#   pack's home links (pack.home_links), offline with a stand-in Bun: the pinned source is copied
#   (never its .git or node_modules) and left as it is, its packages are installed from its own
#   lock with integrity checks and no install scripts, each step runs offline in the copy with
#   "{install}" filled in, a failed step or a missing output refuses the installation, and a
#   home link is a link under the jail's home to a folder of the installation, never a home's
#   own settings.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, manifest

FAKE_BUN = """#!/bin/sh
printf '%s\\n' "$*" >> "$PWD/.bun-calls"
env > "$PWD/.bun-env-$1"
case "$1" in
  install) mkdir -p node_modules/pkg ;;
  run) [ "$2" = fail ] && { echo "it broke" >&2; exit 3; }; mkdir -p dist && echo built > dist/tool ;;
esac
"""


def _entry(tmp_path: Path, steps, makes) -> SimpleNamespace:
    src = tmp_path / "upstream"
    (src / ".git").mkdir(parents=True)
    (src / ".git" / "HEAD").write_text("ref")
    (src / "node_modules" / "stale").mkdir(parents=True)
    (src / "package.json").write_text("{}")
    (src / "bun.lock").write_text("{}")
    b = manifest.BunBuild(name="tool", to="tool", bun="bun/bun", steps=steps, makes=makes)
    m = SimpleNamespace(name="Tool", install=SimpleNamespace(bun_builds=(b,)))
    return SimpleNamespace(manifest=m, source_dir=src, source_refusal=lambda: "",
                           adapter_dir=tmp_path / "adapter")


def _work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "bun").mkdir(parents=True)
    (work / "bun" / "bun").write_text(FAKE_BUN)
    return work


def test_it_copies_installs_from_the_lock_and_builds_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    entry = _entry(tmp_path, steps=(("bun", "run", "build"),
                                    ("sh", "-c", 'mkdir -p "$1" && : > "$1/seed"', "x",
                                     "{install}/state")),
                   makes=("tool/dist/tool", "tool/node_modules/pkg", "state/seed"))
    work = _work(tmp_path)
    install._bun_builds(entry, work, tmp_path / "tmp")
    copy = work / "tool"
    assert (copy / "package.json").is_file() and (work / "state" / "seed").is_file()
    # Never the source's .git or its node_modules; the pinned source itself is untouched.
    assert not (copy / ".git").exists() and not (copy / "node_modules" / "stale").exists()
    assert not (entry.source_dir / "dist").exists()
    calls = (copy / ".bun-calls").read_text().splitlines()
    assert calls == ["install --frozen-lockfile --ignore-scripts --production --no-progress",
                     "run build"]
    online = (copy / ".bun-env-install").read_text()
    offline = (copy / ".bun-env-run").read_text()
    assert "BUN_CONFIG_REGISTRY=https://registry.npmjs.org/" in online
    assert "HTTPS_PROXY=http://proxy.example:3128" in online
    # The build steps reach no network: no proxy, no registry, no telemetry; nothing of the
    # computer's own settings (an empty home and config folder).
    assert "PROXY" not in offline and "BUN_CONFIG_REGISTRY" not in offline
    for env in (online, offline):
        assert "DO_NOT_TRACK=1" in env
        assert f"HOME={tmp_path}" in env and f"HOME={os.environ.get('HOME')}\n" not in env


def test_a_failed_step_or_a_missing_output_refuses_it(tmp_path):
    entry = _entry(tmp_path, steps=(("bun", "run", "fail"),), makes=("tool/dist/tool",))
    with pytest.raises(install.InstallError, match="it broke"):
        install._bun_builds(entry, _work(tmp_path), tmp_path / "tmp")
    entry = _entry(tmp_path / "b", steps=(("bun", "run", "build"),),
                   makes=("tool/dist/other",))
    with pytest.raises(install.InstallError, match="did not make"):
        install._bun_builds(entry, _work(tmp_path / "b"), tmp_path / "b" / "tmp")
    changed = _entry(tmp_path / "c", steps=(("bun", "run", "build"),), makes=("tool/dist/tool",))
    changed.source_refusal = lambda: "changed"
    with pytest.raises(install.InstallError, match="not as imported"):
        install._bun_builds(changed, _work(tmp_path / "c"), tmp_path / "c" / "tmp")


def test_a_bun_build_is_a_release_s_with_commands_by_name():
    ok = {"name": "x", "to": "x", "bun": "bun/bun", "steps": [["bun", "run", "build"]],
          "makes": ["x/dist/x"]}
    assert manifest.BunBuild(**ok).source == "."
    for bad in ({"steps": [["/usr/bin/bun", "run"]]}, {"makes": []}, {"to": "../x"},
                {"source": "../elsewhere"}):
        with pytest.raises(ValueError):
            manifest.BunBuild(**{**ok, **bad})
    with pytest.raises(ValueError, match="release only"):
        manifest.Install(method="none", bun_builds=[ok])


def _pack(**kw) -> manifest.Pack:
    return manifest.Pack(**{"hosts": ["claude-code"], "skills": [{"name": "a", "path": "a"}],
                            "tools": {"bun": "bun/bun"}, **kw})


def test_a_home_link_is_a_folder_of_its_own_under_the_home():
    assert _pack(home_links={".claude/skills/tool": "tool"}).home_links
    for bad in ({".ssh/keys": "tool"}, {".config/x": "tool"}, {"tool": "tool"},
                {"../x/y": "tool"}, {".claude/skills/tool": "../elsewhere"}):
        with pytest.raises(ValueError):
            _pack(home_links=bad)
    with pytest.raises(ValueError, match="tools"):
        manifest.Pack(hosts=["claude-code"], skills=[{"name": "a", "path": "a"}],
                      home_links={".claude/skills/tool": "tool"})


def test_the_broker_links_it_into_the_jail_home(tmp_path, monkeypatch):
    root = tmp_path / "inst"
    (root / "tool" / "bin").mkdir(parents=True)
    pack = SimpleNamespace(manifest=SimpleNamespace(
        name="Tool", pack=_pack(home_links={".claude/skills/tool": "tool"})))
    monkeypatch.setattr(install, "installed", lambda e: root)
    home = tmp_path / "home"
    assert broker._home_links(pack, home) == [
        ("--symlink", str((root / "tool").resolve()), str(home / ".claude/skills/tool"))]
    pack.manifest.pack = _pack(home_links={".claude/skills/tool": "missing"})
    with pytest.raises(broker.Refused, match="not in its installation"):
        broker._home_links(pack, home)
    monkeypatch.setattr(install, "installed", lambda e: None)
    with pytest.raises(broker.Refused, match="not installed"):
        broker._home_links(pack, home)


def test_an_installed_build_is_built_where_its_download_is_and_copies_adapter_files(tmp_path):
    entry = _entry(tmp_path, steps=(("bun", "run", "build"),
                                    ("sh", "-c", 'cp "$1" "$2"', "x", "{adapter}/shim.sh",
                                     "{install}/shim.sh")),
                   makes=("dl/dist/tool", "shim.sh"))
    entry.adapter_dir.mkdir()
    (entry.adapter_dir / "shim.sh").write_text("echo shim\n")
    entry.manifest.install.bun_builds = (manifest.BunBuild(
        name="dl", source="dl", to="dl", installed=True, bun="bun/bun",
        steps=entry.manifest.install.bun_builds[0].steps, makes=("dl/dist/tool", "shim.sh")),)
    work = _work(tmp_path)
    with pytest.raises(install.InstallError, match="downloads hold no dl"):
        install._bun_builds(entry, work, tmp_path / "tmp")
    (work / "dl").mkdir()
    (work / "dl" / "package.json").write_text("{}")
    install._bun_builds(entry, work, tmp_path / "tmp2")
    assert (work / "dl" / "node_modules" / "pkg").is_dir()
    assert (work / "shim.sh").read_text() == "echo shim\n"
    # Never the pinned source: nothing of it is copied for an installed build.
    assert not (work / "dl" / "bun.lock").exists()
    with pytest.raises(ValueError, match="built where it is"):
        manifest.BunBuild(name="dl", source="dl", to="other", installed=True, bun="bun/bun",
                          steps=[["bun", "x"]], makes=["other/x"])
    with pytest.raises(ValueError, match="adapter file"):
        manifest.BunBuild(name="x", to="x", bun="bun/bun", makes=["x/y"],
                          steps=[["cp", "{adapter}../secret", "x"]])


def test_a_checkout_names_its_path_in_its_other_variables(tmp_path, monkeypatch):
    from harness.entries import packs

    c = manifest.PackCheckout(name="state", source="seed", env="TOOL_STATE",
                              env_also=["OTHER_HOME"])
    for bad in (["HOME"], ["HASKAP_X"], ["lower"]):
        with pytest.raises(ValueError):
            manifest.PackCheckout(name="state", source="seed", env="TOOL_STATE", env_also=bad)
    where = tmp_path / "checkout"
    where.mkdir()
    (where / packs.CHECKOUT_MARK).write_text("x")
    root = tmp_path / "inst"
    (root / "seed").mkdir(parents=True)
    pack = SimpleNamespace(manifest=SimpleNamespace(name="Tool", pack=SimpleNamespace(
        checkout=c)))
    monkeypatch.setattr(packs, "checkout_dir", lambda p: where)
    monkeypatch.setattr(packs, "checkout_source", lambda p: root / "seed")
    monkeypatch.setattr(install, "installed", lambda e: root)
    env = {"PATH": "/usr/bin"}
    assert broker._checkout_mounts(pack, env) == [("--bind", str(where.resolve()),
                                                    str(where.resolve()))]
    assert env["TOOL_STATE"] == env["OTHER_HOME"] == str(where.resolve())
