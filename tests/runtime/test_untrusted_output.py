# tests/runtime/test_untrusted_output.py
# Purpose: What a run of untrusted code may make Haskap hold of its output
#   (harness.runtime.untrusted._Drain): bounded however much the target prints,
#   with the head and the tail kept so an early failure and the final summary
#   survive, and small output returned exactly as printed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
from types import SimpleNamespace

from harness.runtime import untrusted


def _drain(out: str, err: str = "", keep=None):
    proc = SimpleNamespace(stdout=io.StringIO(out), stderr=io.StringIO(err))
    return untrusted._Drain(proc, keep).result()


def test_small_output_is_unchanged():
    assert _drain("hello\n", "warn\n") == ("hello\n", "warn\n")
    assert _drain("x" * 1000, keep=1000) == ("x" * 1000, "")


def test_a_flood_is_bounded_with_head_and_tail_kept():
    text = "FIRST-FAILURE\n" + "y" * 500_000 + "\nFINAL-SUMMARY\n"
    out, _ = _drain(text, keep=10_000)
    assert len(out) <= 10_000 + 64
    assert out.startswith("FIRST-FAILURE\n")
    assert out.endswith("\nFINAL-SUMMARY\n")
    assert "characters cut" in out


def test_the_default_cap_is_finite():
    assert untrusted._Drain(SimpleNamespace(stdout=io.StringIO(""),
                                            stderr=io.StringIO(""))).keep \
        == untrusted.MAX_OUTPUT
    text = "head\n" + "z" * (untrusted.MAX_OUTPUT + 100_000) + "\ntail\n"
    out, _ = _drain(text)
    assert len(out) <= untrusted.MAX_OUTPUT + 64
    assert out.startswith("head\n") and out.endswith("\ntail\n")


def test_an_explicit_cap_is_honored():
    out, err = _drain("a" * 5000, "b" * 5000, keep=100)
    assert out == "a" * 100 and err == "b" * 100
    assert _drain("a" * 5000, keep=0) == ("", "")
