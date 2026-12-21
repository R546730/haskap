#!/usr/bin/env python3
# scripts/suite_part.py
# Purpose: Names the test files of one part of the suite, so several computers run it at once: every
#   test file git tracks is in exactly one part, the parts balanced by the recorded times
#   (scripts/test_timings_seed.json; a file with no time counts DEFAULT_SECONDS).
# Used by: .github/workflows/linux-tests.yml, tests/infra/test_suite_part.py.
#
#   .venv/bin/python scripts/suite_part.py 2/6      # the second of six parts, one path per line

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.runtime.run_env import subprocess_env

SEED = ROOT / "scripts" / "test_timings_seed.json"
DEFAULT_SECONDS = 2.0


# Returns: Every test file git tracks under tests/, as pytest finds them (test_*.py, and none of
#   tests/fixtures: the small projects the tests work on have tests of their own), sorted.
def test_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", "tests"], cwd=ROOT, capture_output=True,
                         text=True, encoding="utf-8", env=subprocess_env(), check=True).stdout
    return sorted(p for p in out.split("\0")
                  if re.search(r"/test_[^/]*\.py$", p) and not p.startswith("tests/fixtures/"))


# Returns: ``files`` in ``count`` parts: the longest first, each to the part with the least time so
#   far (the first of equals), so the same files and times always give the same parts.
def parts(files: list[str], seconds: dict[str, float], count: int) -> list[list[str]]:
    out: list[list[str]] = [[] for _ in range(count)]
    took = [0.0] * count
    for f in sorted(files, key=lambda f: (-seconds.get(f, DEFAULT_SECONDS), f)):
        i = took.index(min(took))
        out[i].append(f)
        took[i] += seconds.get(f, DEFAULT_SECONDS)
    return [sorted(p) for p in out]


def main(argv: list[str]) -> int:
    m = re.fullmatch(r"([0-9]+)/([0-9]+)", argv[0]) if len(argv) == 1 else None
    if m is None or not 1 <= int(m[1]) <= int(m[2]):
        print("usage: suite_part.py PART/COUNT, for example 2/6", file=sys.stderr)
        return 2
    seconds = json.loads(SEED.read_text(encoding="utf-8"))
    print("\n".join(parts(test_files(), seconds, int(m[2]))[int(m[1]) - 1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
