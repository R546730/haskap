#!/usr/bin/env python3
# tests/support/antigravity_standin.py
# Purpose: A stand-in for the Antigravity CLI's own account commands, for tests of the Antigravity card
#   and sign-in record without a Google account: ``login --status`` (signed in with Google while the
#   file ``standin-signed-in`` is in the CLI's settings folder of its HOME, which a test makes, as if
#   the person had signed in in a terminal), ``models`` (two models), ``usage --json`` (none) and
#   ``logout`` (removes that file). Anything else says it is not a command of the stand-in's.
# Used by: tests/subscriptions/test_antigravity_card_ui.py (HASKAP_ANTIGRAVITY_CLI names it; run by
#   harness.subscription.antigravity_cli in its sandbox, in a local-only process).

import os
import sys
from pathlib import Path

MARK = Path(os.environ.get("HOME", "/nonexistent")) / ".gemini" / "antigravity-cli" / "standin-signed-in"
MODELS = (("gemini-3.8-flash-low", "Gemini 3.8 Flash (Low)"),
          ("gemini-4-neon-high", "Gemini 4 Neon (High)"))


def main(args: list[str]) -> int:
    if args[:2] == ["login", "--status"]:
        if MARK.is_file():
            print("Signed in as standin@example.invalid")
            return 0
        print("Error: not signed in; run 'antigravity login' to sign in")
        return 1
    if args[:1] == ["models"]:
        if not MARK.is_file():
            print("Error: not signed in")
            return 1
        print("Fetching available models...")
        for mid, name in MODELS:
            print(f"{mid}\t{name}")
        return 0
    if args[:1] == ["usage"]:
        print("{}")
        return 0
    if args[:1] == ["logout"]:
        MARK.unlink(missing_ok=True)
        print("Signed out.")
        return 0
    print(f"the stand-in has no command {' '.join(args)!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
