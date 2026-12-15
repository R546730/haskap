# adapters/artex_adapter/haskap_artex/__main__.py
# Purpose: The launcher's command line (`python -m haskap_artex <entry-point>`). Only the `test`
#   entry point exists: it brings ARTEX up, drives it from the person's goal and tears it down.
# Used by: runner.py (the entry point argv [python, -m, haskap_artex, test]).

from __future__ import annotations

import sys

from . import orchestrate


def main(argv: list[str]) -> int:
    point = argv[0] if argv else "test"
    if point not in ("test", "smoke"):
        print(f"haskap_artex: unknown entry point {point!r}", file=sys.stderr)
        return 2
    return orchestrate.run(point)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
