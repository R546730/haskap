# tests/support/entries_installed.py
# Purpose: Says catalog entries are installed, so a test of a plan that names them reads the same on
#   a computer where they are not: Haskap asks before it plans with an entry that is not installed
#   (harness.haskap_agents.planner.install_problems).
# Used by: tests/haskap_agents, tests/memory/test_memory.py, tests/ui (the planner's tests).

from __future__ import annotations


# Makes install_queue.state_of say every entry is installed, its other answers as they are.
def say_installed(monkeypatch) -> None:
    from harness.entries import install_queue

    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True})
