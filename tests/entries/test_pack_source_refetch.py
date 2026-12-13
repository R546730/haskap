# tests/entries/test_pack_source_refetch.py
# Purpose: Checks that a skill pack whose pinned source is missing here (its record alone: an
#   update replaced the code copy holding it) is fetched again when a run needs its skills
#   (harness.entries.packs._fetch_if_missing, upstream.restore_from), never a run failing on a
#   missing SKILL.md; and that one that cannot be fetched says so plainly. Also that the Linux
#   desktop keeps fetched sources in the account's data folder (HASKAP_UPSTREAM_ROOT).
# Used by: pytest (scripts/run_tests.py collects it). Nothing is fetched from the network.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.entries import packs, upstream


def _record_only(tmp_path) -> Path:
    root = tmp_path / "ui-ux-pro-max"
    root.mkdir()
    (root / upstream.RECORD).write_text('{"repo": "x", "commit": "abc", "tree_sha256": "t"}')
    return root


def test_a_missing_source_is_fetched_again(tmp_path, monkeypatch):
    root = _record_only(tmp_path)
    fetched = []

    def restore(r):
        fetched.append(r)
        skill = Path(r) / ".claude" / "skills" / "ui-ux-pro-max"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: ui-ux-pro-max\n---\n")
        return "restored", "upstream"

    monkeypatch.setattr(upstream, "restore_from", restore)
    packs._fetch_if_missing("UI/UX Pro Max", root)
    assert fetched == [root] and (root / ".claude/skills/ui-ux-pro-max/SKILL.md").is_file()
    packs._fetch_if_missing("UI/UX Pro Max", root)          # present now: not fetched again
    assert fetched == [root]


def test_a_source_that_cannot_be_fetched_says_so(tmp_path, monkeypatch):
    root = _record_only(tmp_path)

    def offline(_r):
        raise OSError("network is unreachable")

    monkeypatch.setattr(upstream, "restore_from", offline)
    with pytest.raises(ValueError, match="UI/UX Pro Max: its pinned source is not on this "
                                         "computer and could not be fetched"):
        packs._fetch_if_missing("UI/UX Pro Max", root)


def test_the_linux_desktop_keeps_fetched_sources_in_its_data_folder():
    root = Path(__file__).resolve().parents[2]
    js = (root / "desktop" / "electron" / "runtime.cjs").read_text(encoding="utf-8")
    assert "env.HASKAP_UPSTREAM_ROOT=path.join(dataHome,'upstream')" in js
