# tests/entries/test_catalog_caches.py
# Purpose: The catalog's caches (parsed manifests, adapters/index.yaml, the entries mapping
#   with local pins applied, one toolchain declaration, the saved language) answer again
#   without re-reading, and never go stale: a changed manifest, index, pin record or
#   language file is picked up, a caller cannot change another's copy, and an entry's
#   install state is still read as it is now.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
from pathlib import Path

from harness.entries import manifest as manifest_mod
from harness.entries import registry
from harness.paths import harness_root
from harness.runtime import language, private_json, toolchains


def test_a_manifest_is_parsed_once_until_it_changes(tmp_path):
    src = harness_root() / "adapters/claude_code_adapter/manifest.yaml"
    path = tmp_path / "manifest.yaml"
    shutil.copyfile(src, path)
    one = manifest_mod.load(path)
    assert manifest_mod.load(path) is one
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(f"name: {one.name}", f"name: {one.name} (renamed)", 1),
                    encoding="utf-8")
    two = manifest_mod.load(path)
    assert two is not one and two.name == one.name + " (renamed)"


def test_the_index_is_read_again_when_it_changes(tmp_path):
    adapters = tmp_path / "adapters"
    adapters.mkdir()
    index = adapters / "index.yaml"
    index.write_text("entries: [one, two]\n", encoding="utf-8")
    assert registry.listed(tmp_path) == ["one", "two"]
    index.write_text("entries: [one, two, three]\nreplaced: {old: one}\n", encoding="utf-8")
    assert registry.listed(tmp_path) == ["one", "two", "three"]
    assert registry.current("old", tmp_path) == "one"


def test_get_loads_one_entry_and_entries_hands_out_copies():
    e = registry.get("claude-code")
    assert e is not None and e.id == "claude-code"
    assert registry.get("no-such-entry") is None
    # An entry that was replaced answers as its replacement.
    assert registry.get("android-sdk").id == "android-skills"
    got = registry.entries()
    assert got["claude-code"] is e or got["claude-code"].id == "claude-code"
    got.clear()
    assert "claude-code" in registry.entries()


def test_one_toolchain_declaration_is_its_own_copy():
    one = toolchains.declared_one("node")
    assert one and one == toolchains.declared()["node"]
    one["version"] = "0.0.0-changed-by-a-caller"
    assert toolchains.declared_one("node")["version"] != "0.0.0-changed-by-a-caller"
    assert toolchains.declared_one("no-such-toolchain") == {}


def test_the_saved_language_is_read_again_when_it_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    assert language.choice() == "auto"
    assert language.save("fr")[0] == 200
    assert language.choice() == "fr" and language.current() == "fr"
    # Changed outside save() (another process, a hand edit): picked up by mtime and size.
    (tmp_path / language.NAME).write_text(
        json.dumps({"version": 1, "language": "de", "saved_at": 1}), encoding="utf-8")
    assert language.choice() == "de"


def test_an_install_state_change_is_seen_at_once(monkeypatch):
    from harness.entries import install, install_queue, sizes

    here = {"installed": False}
    monkeypatch.setattr(install, "installed",
                        lambda e: Path("/installed") if here["installed"] else None)
    monkeypatch.setattr(sizes, "estimate", lambda entry_id, here=True: 123)
    # (The catalog's own entry: its state is read from its manifest too, such as whether it is
    # installed only on the machine it runs on, install.on_its_machine.)
    e = registry.get("claude-code")
    assert install_queue.state_of(e)["state"] == "not_installed"
    here["installed"] = True
    got = install_queue.state_of(e)
    assert got["installed"] is True and got["state"] == "installed"
