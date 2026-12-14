# tests/infra/test_sources_helper.py
# Purpose: Checks tests/support/sources.py: a pinned upstream source that is not
#   fetched in this checkout (only its pin record is here, as a fresh clone has it)
#   skips the test that needs it, a fetched source that changed still fails, and
#   HASKAP_SOURCES=required turns the skip into a failure for CI and the release
#   check. The same for a git older than Haskap runs.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.entries import upstream
from tests.support import sources


# An entry whose upstream folder is ``folder``, refusing with ``why`` once fetched.
# Returns: the entry (the shape sources.missing and assert_source read).
def _entry(folder, why=""):
    return SimpleNamespace(
        id="echo-agent", source_dir=folder,
        manifest=SimpleNamespace(nonfree_parts=()),
        part_dir=lambda name: folder / name,
        source_refusal=lambda: why)


# A folder holding only its pin record: a source not fetched yet.
# Returns: the folder.
def _not_fetched(tmp_path):
    folder = tmp_path / "catalog_upstream" / "echo-agent"
    folder.mkdir(parents=True)
    (folder / upstream.RECORD).write_text("{}\n")
    return folder


def test_a_source_not_fetched_skips_and_names_how_to_fetch_it(tmp_path, monkeypatch):
    monkeypatch.delenv(sources.REQUIRED_ENV, raising=False)
    e = _entry(_not_fetched(tmp_path))
    assert sources.missing(e) == [e.source_dir]
    with pytest.raises(pytest.skip.Exception, match="upstream_restore.py echo-agent"):
        sources.needs_source(e)
    with pytest.raises(pytest.skip.Exception, match="not fetched"):
        sources.assert_source(e)


def test_a_source_not_fetched_fails_when_sources_are_required(tmp_path, monkeypatch):
    monkeypatch.setenv(sources.REQUIRED_ENV, "required")
    e = _entry(_not_fetched(tmp_path))
    with pytest.raises(AssertionError, match="HASKAP_SOURCES=required"):
        sources.needs_sources(e)
    with pytest.raises(AssertionError, match="HASKAP_SOURCES=required"):
        sources.assert_source(e)


def test_a_fetched_source_that_changed_still_fails(tmp_path, monkeypatch):
    monkeypatch.delenv(sources.REQUIRED_ENV, raising=False)
    folder = _not_fetched(tmp_path)
    (folder / "README.md").write_text("changed\n")
    e = _entry(folder, why=f"{folder}: changed since it was imported (tree hash differs)")
    assert sources.missing(e) == []
    sources.needs_source(e)  # fetched: no skip, whatever its state
    with pytest.raises(AssertionError, match="changed since it was imported"):
        sources.assert_source(e)


def test_a_fetched_unchanged_source_passes(tmp_path, monkeypatch):
    monkeypatch.delenv(sources.REQUIRED_ENV, raising=False)
    folder = _not_fetched(tmp_path)
    (folder / "README.md").write_text("as pinned\n")
    sources.assert_source(_entry(folder))


def test_an_entry_with_no_upstream_copy_needs_nothing(monkeypatch):
    monkeypatch.setenv(sources.REQUIRED_ENV, "required")
    e = _entry(None)
    assert sources.missing(e) == []
    sources.needs_source(e)
    sources.assert_source(e)


def test_an_old_git_skips_and_fails_when_required(monkeypatch):
    from harness.runtime import host_git

    monkeypatch.setattr(host_git, "version_problem",
                        lambda path=None: "git 2.43.0 is older than 2.45.1")
    monkeypatch.delenv(sources.REQUIRED_ENV, raising=False)
    with pytest.raises(pytest.skip.Exception, match="older than 2.45.1"):
        sources.needs_supported_git()
    monkeypatch.setenv(sources.REQUIRED_ENV, "required")
    with pytest.raises(AssertionError, match="HASKAP_SOURCES=required"):
        sources.needs_supported_git()
    monkeypatch.setattr(host_git, "version_problem", lambda path=None: "")
    sources.needs_supported_git()
