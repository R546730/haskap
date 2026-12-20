# adapters/openhands_adapter/shim/haskap_oh_tmp.py
# Purpose: Gives browser-use (OpenHands' browser tool's library) its default downloads folder
#   in the run's own temporary folder on Windows. A BrowserProfile given no downloads_path makes
#   "/tmp/browser-use-downloads-<id>" as it is made, and its session module makes one such
#   profile as it is imported; on Linux /tmp is the jail's own, but Windows reads "/tmp" as the
#   drive's root folder \tmp, which no jail may make, so the browser tool's executor failed to
#   start and OpenHands offered no browser tool at all (it continues without one). Only that
#   one path of browser-use's is read as the temporary folder; nothing of it is changed on disk.
# Used by: adapters/openhands_adapter/shim/haskap_openhands.py (before OpenHands is imported,
#   for a run with a browser); tests/entries/test_openhands_adapter.py.

from __future__ import annotations

import sys
import tempfile

# The folder browser-use names for a profile's downloads when it is given none.
POSIX_TMP = "/tmp/"


# Returns: Nothing. On Windows (``windows``: this computer is), makes browser-use's profile
#   module build each path it names under POSIX_TMP under this process's temporary folder
#   (tempfile.gettempdir(): the jail's own) instead, every other path as it was; once, however
#   often it is called. Nothing elsewhere.
def jail_tmp_for_browser_use(windows: bool = sys.platform == "win32") -> None:
    if not windows:
        return
    from browser_use.browser import profile

    real = profile.Path
    if getattr(real, "haskap_jail_tmp", False):
        return

    # Returns: The path ``parts`` name, one under POSIX_TMP made one under the temporary folder.
    def path(*parts):
        first = str(parts[0]).replace("\\", "/") if parts else ""
        if first.startswith(POSIX_TMP):
            return real(tempfile.gettempdir(), first[len(POSIX_TMP):], *parts[1:])
        return real(*parts)

    path.haskap_jail_tmp = True
    profile.Path = path
