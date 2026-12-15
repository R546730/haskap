# adapters/artex_adapter/haskap_artex/__main__.py
# Purpose: The launcher's command line (`python -m haskap_artex <entry-point>`). `test` and
#   `test-binaries` bring ARTEX up, drive it from the person's goal and tear it down (the latter
#   with ARTEX's optional Ghidra reverse-engineering sidecar); `smoke` only checks it comes up.
# Used by: runner.py (the entry point argv [python, -m, haskap_artex, <point>]).

from __future__ import annotations

import sys

from . import orchestrate


def main(argv: list[str]) -> int:
    point = argv[0] if argv else "test"
    if point not in ("test", "test-binaries", "smoke"):
        print(f"haskap_artex: unknown entry point {point!r}", file=sys.stderr)
        return 2
    return orchestrate.run(point)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
