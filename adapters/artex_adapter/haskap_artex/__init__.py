# adapters/artex_adapter/haskap_artex/__init__.py
# Purpose: Haskap's launcher for the ARTEX entry. It runs inside the entry's jail (started by
#   runner.py as `python -m haskap_artex <entry-point>`) and brings ARTEX's appliance up on
#   Haskap's container daemon, drives it headless over its own REST API from the person's goal,
#   and tears it down — so ARTEX runs exactly as upstream, with Haskap's sandbox, model proxy,
#   budget and approval around it, and no one has to use ARTEX's own console.
# Used by: haskap_artex.__main__, runner.py (the entry point argv), tests/entries/
#   test_artex_adapter.py.

from __future__ import annotations
