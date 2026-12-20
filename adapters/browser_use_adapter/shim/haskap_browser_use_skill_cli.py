# adapters/browser_use_adapter/shim/haskap_browser_use_skill_cli.py
# Purpose: browser-use's own CLI (`browser-use`, browser_use/cli.py of
#   catalog_upstream/browser-use, unmodified), run in its host's jail as its browser-use skill
#   runs it (`browser-use <<'PY' ... PY`, its own commands): the Python on its stdin run in its
#   persistent browser session with browser-harness's helpers pre-imported. Its browser is the
#   one Haskap started for the run, reached only through Haskap's browser relay: the CLI's own
#   setting for a browser at a DevTools address (BU_CDP_URL, which browser-harness attaches to
#   instead of looking for a local Chrome) is the relay's (HASKAP_BROWSER_CDP), so every page it
#   opens is checked, counted and recorded, as the pack's MCP server's are. Its telemetry and
#   update checks are off, as the MCP server has them. With the person's Browser Use Cloud key
#   (BROWSER_USE_API_KEY, from their account) its cloud browsers (start_remote_daemon) are
#   theirs, as its skill says.
# Used by: shim/browser-use (the pack's `browser-use` command: manifest pack.adapter_tools),
#   tests/entries/test_browser_use_adapter.py.
#
#   python -I haskap_browser_use_cli.py [browser-use's arguments]
#
# Standard library only until the CLI is imported. Exit code: the CLI's own.

from __future__ import annotations

import os
import sys
from pathlib import Path


# Returns: browser-harness's folder ``name`` for its daemon's socket: in the jail's own short
#   /tmp; on Windows, where /tmp is C:\tmp, which no jail may write, in the jail's own short
#   temporary folder (TEMP) instead.
def _runtime_dir(name: str) -> str:
    if sys.platform == "win32":
        return os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".", name)
    return f"/tmp/{name}"


# Its own settings: nothing sent home, nothing looked up, and browser-harness's daemon socket in
# the jail's own short /tmp (a Unix socket's path is capped at 108 bytes; _runtime_dir), apart
# from the MCP server's.
QUIET = {"ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
         "DO_NOT_TRACK": "1", "BH_UPDATE_CHECK": "0",
         "BH_RUNTIME_DIR": _runtime_dir("haskap-bh-cli")}
# The pinned source, beside the adapter: catalog_upstream/browser-use.
SOURCE = Path(__file__).resolve().parents[3] / "catalog_upstream" / "browser-use"


def main(argv: list[str]) -> int:
    if not (SOURCE / "browser_use" / "cli.py").is_file():
        print(f"browser-use: its pinned source is not at {SOURCE}", file=sys.stderr)
        return 2
    cdp = os.environ.get("HASKAP_BROWSER_CDP", "")
    if not cdp:
        print("browser-use here drives Haskap's browser only, and none was given "
              "(HASKAP_BROWSER_CDP)", file=sys.stderr)
        return 2
    for k, v in QUIET.items():
        os.environ.setdefault(k, v)
    os.environ["BU_CDP_URL"] = cdp
    os.environ.pop("BU_CDP_WS", None)
    # Its pinned source, and beside this shim its version's metadata (browser_use-1.0.5
    # .dist-info), as an installed copy has it.
    sys.path[:0] = [str(SOURCE), str(Path(__file__).resolve().parent)]
    from browser_use.cli import main as cli_main

    sys.argv = ["browser-use", *argv]
    result = cli_main()
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
