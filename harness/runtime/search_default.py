# harness/runtime/search_default.py
# Purpose: Reads the plan web searches go through, as chosen in Settings, Models (Web search).
# Used by: harness.entries.search_service.
# The choice is stored as the "fallback" value of harness.runtime.search_settings. It serves every
# run while it can search, whatever plan the run's model is on. Only a subscription route can be
# chosen: a key's search is Paid web search's. Reading or saving sends nothing to any provider and starts no search.

from __future__ import annotations


# Returns the chosen plan's connection id ("" for Automatic: the run's own plan first).
# Inside a run's sandbox this is the value handed in by its supervisor (search_settings.current).
def current() -> str:
    from harness.runtime import search_settings

    return search_settings.current().fallback


