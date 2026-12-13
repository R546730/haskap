# tests/ui/test_run_spending_said.py
# Purpose: Checks that a run says a dollar limit and its spending only when it can spend money
#   (harness.ui.host_runs.may_spend: a model on an API key or OpenRouter, or a search on a key);
#   on plans and local models alone it says none ("$0.00 of $5.00" would suggest a cost it
#   cannot have), unless it spent some after all; a run started before this keeps saying them.
# Used by: pytest (scripts/run_tests.py collects it). No model is contacted.

from __future__ import annotations

import json

from harness.ui import host_runs


def test_only_a_run_that_can_spend_money_says_a_dollar_limit():
    plans = ["claude-code/claude-opus-5-5", "chatgpt/gpt-6.1-sol", "kimi-code/kimi-k3", ""]
    assert not host_runs.may_spend(plans)
    assert host_runs.may_spend([*plans, "anthropic/claude-sonnet-5-5"])
    assert host_runs.may_spend(["openrouter/qwen/qwen3"])
    assert host_runs.may_spend(plans, bills=True)
    assert not host_runs.may_spend([host_runs.NO_MODEL])
    mods = [{"kind": "model", "scope": "step", "step": "s1",
             "settings": json.dumps({"model": "openai/gpt-6"})},
            {"kind": "spread_reviewers", "settings": "{}"}]
    assert host_runs.step_models(mods) == ["openai/gpt-6"]
    assert host_runs.may_spend(["claude-code/claude-opus-5-5", *host_runs.step_models(mods)])


def test_a_plans_only_run_says_no_money():
    out = {"max_usd": 5.0, "spent_usd": 0.0}
    host_runs._money_said(out, {"spends": False})
    assert out == {"max_usd": None, "spent_usd": None}
    spent = {"max_usd": 5.0, "spent_usd": 0.12}
    host_runs._money_said(spent, {"spends": False})
    assert spent == {"max_usd": 5.0, "spent_usd": 0.12}
    old = {"max_usd": 5.0, "spent_usd": 0.0}
    host_runs._money_said(old, {})
    assert old == {"max_usd": 5.0, "spent_usd": 0.0}
