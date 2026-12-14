# tests/support/sources.py
# Purpose: Skips a test whose entry's pinned upstream source is not fetched in this
#   checkout (catalog_upstream/<id> holds only its pin record, as a fresh clone or a
#   worktree does), instead of failing it for a file that was never downloaded; and
#   skips a test that needs Haskap's git where the git here is older than Haskap
#   runs and its own build is not installed.
# Used by: tests/entries (the adapter and pack tests), tests/memory, tests/ui, and
#   the git-boundary tests.
#
# Only the not-fetched state skips. A source that is here but changed, at another
# commit, or with a record that does not read is a real failure and still fails
# (assert_source checks the whole refusal once the source is present). With
# HASKAP_SOURCES=required (CI and the release check, as HASKAP_SANDBOX_TESTS=required
# is for the sandbox) a missing source fails instead of skipping, so a run that is
# meant to have every source restored cannot pass by skipping them all.

from __future__ import annotations

import os

import pytest

# The environment variable that makes a missing source (or an old git) a failure.
REQUIRED_ENV = "HASKAP_SOURCES"


# Returns: Whether missing sources must fail rather than skip in this run.
def required() -> bool:
    return os.environ.get(REQUIRED_ENV, "") == "required"


# Returns: The entry ``entry`` names: itself, or the entry of that id (its
#   replacement's, when it was replaced; an unlisted adapter loads by its id).
def _entry(entry):
    if isinstance(entry, str):
        from harness.entries import registry

        return registry.load_one(registry.current(entry))
    return entry


# Returns: The folders of ``entry`` whose source is not fetched yet: its upstream
#   folder and each non-free part's, that hold only their pin record.
def missing(entry) -> list:
    from harness.entries import upstream

    e = _entry(entry)
    if e is None or e.source_dir is None:
        return []
    folders = [e.source_dir, *(e.part_dir(name) for name in e.manifest.nonfree_parts)]
    return [folder for folder in folders if upstream.missing_source(folder)]


# Skips the test when any of ``entries`` (ids or Entry objects) keeps only its pin
# record here, naming how to fetch it; fails instead when HASKAP_SOURCES=required.
# An entry with no upstream copy (a binary-pinned program) needs nothing. A fetched source is not checked here: a changed one
# still fails the test that reads it, or assert_source.
def needs_sources(*entries) -> None:
    for entry in entries:
        e = _entry(entry)
        gone = missing(e) if e is not None else []
        if not gone:
            continue
        where = ", ".join(str(folder) for folder in gone)
        why = (f"upstream source not fetched: {where} holds only its pin record "
               f"(scripts/upstream_restore.py {e.id} fetches it)")
        if required():
            assert False, f"{why}; {REQUIRED_ENV}=required, so it may not skip"
        pytest.skip(why)


# needs_sources for one entry.
def needs_source(entry) -> None:
    needs_sources(entry)


# Checks that ``entry``'s upstream copy is the pinned commit unchanged, as
# ``assert entry.source_refusal() == ""`` did, except that a source not fetched
# yet skips (or fails under HASKAP_SOURCES=required) instead of failing: there is
# nothing here to have changed. A fetched source that changed, sits at another
# commit, or cannot be hashed still fails, with the refusal as the message.
def assert_source(entry, message: str = "") -> None:
    e = _entry(entry)
    needs_source(e)
    why = e.source_refusal()
    assert why == "", message or f"{e.id}: {why}"


# Skips the test where the git Haskap would run is older than it accepts (or
# missing) and its own build is not installed, as on a fresh clone before
# ./setup.sh built one; fails instead when HASKAP_SOURCES=required. Where the git
# is new enough, or Haskap's own is built, this does nothing.
def needs_supported_git() -> None:
    from harness.runtime import host_git

    why = host_git.version_problem()
    if not why:
        return
    if required():
        assert False, f"{why}; {REQUIRED_ENV}=required, so it may not skip"
    pytest.skip(why)
