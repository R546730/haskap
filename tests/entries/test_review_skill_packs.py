# tests/entries/test_review_skill_packs.py
# Purpose: Checks the three review skill packs added on 2026-12-12 (Sentry Skills, Jeff Allan's
#   Claude Skills and Cloudflare Security Audit): pin, licence, shelf and every skill each ships
#   offered under its SKILL.md's name; Claude Skills' whole plugin (its commands in sub-folders,
#   its hooks) and Sentry's sub-agents and browser; the tools their skills run on their hosts'
#   PATH; their accounts (GitHub, Sentry, Linear, Notion, Atlassian) given on the person's own
#   account; what each fetches declared; and each brief asking the person through Haskap's
#   ask_person tool.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re

import pytest

from harness.entries import accounts, areas, packs, registry, upstream
from tests.support.sources import assert_source

PINS = {
    "sentry-skills": ("https://github.com/getsentry/skills",
                      "c6bfe453920f579a497019f3b03e8adbf182c32d", "", "Apache-2.0", "skills", 32),
    "claude-skills": ("https://github.com/jeffallan/claude-skills",
                      "c2ab1d07c2fff462407b0ef85423a5422a176f94", "v0.5.4", "MIT",
                      "plugin/skills", 72),
    "cloudflare-security-audit": ("https://github.com/cloudflare/security-audit-skill",
                                  "b76cf16b6b6b9d386f37ca15dbc8b4d292c9a7f6", "", "MIT",
                                  "skills", 1),
}


def _name(skill_md) -> str:
    m = re.match(r"---\n(.*?)\n---", skill_md.read_text(encoding="utf-8"), re.DOTALL)
    n = re.search(r"^name:\s*(.+?)\s*$", m.group(1), re.MULTILINE) if m else None
    return n.group(1).strip("'\"") if n else ""


@pytest.mark.parametrize("pack_id", sorted(PINS))
def test_its_pin_licence_and_every_skill(pack_id):
    repo, commit, tag, licence, folder, count = PINS[pack_id]
    e = registry.load_one(pack_id)
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag) == (repo, commit, tag)
    assert m.upstream.licence == licence and areas.area(m) == areas.MAIN
    assert_source(e)
    assert packs.problems(e) == []
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    skills = sorted((e.source_dir / folder).glob("*/SKILL.md"))
    assert len(skills) == count == len(m.pack.skills)
    assert {s.name: s.path for s in m.pack.skills} == {
        _name(f): f"{folder}/{f.parent.name}" for f in skills}
    brief = (e.adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in brief and "nobody is there" not in brief.lower()
    assert m.risk.tier >= m.pack.tier and m.risk.reasons


def test_sentry_skills_has_its_tools_and_its_accounts():
    m = registry.load_one("sentry-skills").manifest
    assert {"uv", "gh", "node", "npm", "npx"} <= set(m.pack.tools)
    assert m.network.web == "public"
    # Its security-review references are CC BY-SA 4.0, kept with their licence file.
    assert "skills/security-review/LICENSE" in m.upstream.licence_files
    assert set(m.accounts) == {"github", "sentry", "linear-mcp", "notion"}
    remote = m.pack.remote_mcp
    assert {k: r.url for k, r in remote.items()} == {
        "sentry": "https://mcp.sentry.dev/mcp", "linear": "https://mcp.linear.app/mcp",
        "notion": "https://mcp.notion.com/mcp"}
    for r in remote.values():
        assert accounts.ACCOUNTS[r.account].oauth.resource == r.url
    assert all(m.account_use[a].why for a in m.accounts)


def test_claude_skills_gives_its_whole_plugin_and_its_trackers():
    e = registry.load_one("claude-skills")
    m = e.manifest
    # Its plugin whole, under the name its commands call its skills and agents by.
    assert m.pack.plugins == ("plugin",) and m.pack.plugin is None
    (p,) = packs.pack_plugins(e)
    assert p.name == "fullstack-dev-skills" and p.hooks is not None
    assert len(list(p.agents.glob("*.md"))) == 8
    # Its 13 slash commands as Claude Code names them (commands/ and its sub-folders; its YAML
    # companion files are not commands), the same as its plugin.json's own map.
    named = dict(packs.plugin_commands(p.commands))
    own = json.loads((p.root / ".claude-plugin" / "plugin.json").read_text())["commands"]
    assert set(named) == set(own) and len(named) == 13
    assert {k: str(f.relative_to(p.root)) for k, f in named.items()} == {
        k: v["source"].removeprefix("./") for k, v in own.items()}
    assert (p.commands / "ticket" / "execute.yaml").is_file()
    # Its ticket-guard hooks, each command checked by Haskap first, running its guard with uv
    # and the pinned Python.
    hooks = json.loads((p.hooks / "hooks.json").read_text())["hooks"]
    assert set(hooks) == {"PreToolUse", "PostToolUse", "Stop", "SessionStart"}
    assert {"uv", "uvx", "gh"} <= set(m.pack.tools) and m.pack.python == "venv"
    assert m.install.python == "3.12" and m.pack.env["UV_OFFLINE"] == "1"
    r = m.pack.remote_mcp["atlassian"]
    assert r.url == "https://mcp.atlassian.com/v2/mcp" and r.account == "atlassian-v2"
    assert accounts.ACCOUNTS["atlassian-v2"].oauth.resource == r.url
    assert m.pack.remote_mcp["linear"].url == "https://mcp.linear.app/mcp"
    assert set(m.accounts) == {"atlassian-v2", "github", "linear-mcp"}
    assert "api.github.com" in m.network.hosts and not m.notices
    assert sorted(upstream.read_record(e.source_dir)["paths"]) == ["LICENSE", "plugin"]


def test_sentry_skills_gives_its_agents_and_a_browser():
    e = registry.load_one("sentry-skills")
    m = e.manifest
    # Its two sub-agents, unmodified, whose front matter Claude Code itself ignores.
    assert m.pack.plugin.agents == "agents"
    agents = dict(packs.plugin_parts(e))["agents"]
    reads = {f.name: packs.frontmatter_read(f)[1] for f in agents.glob("*.md")}
    assert reads == {"code-simplifier.md": False, "senpai.md": False}
    assert packs.plugin_problems(e) == []
    # Chrome DevTools MCP 1.12.0 (browse-local-sentry's pin) on the pinned Chrome Headless Shell.
    s = m.pack.mcp["chrome-devtools"]
    assert "chrome-devtools-mcp-1.12.0.tgz" in m.install.data[0].url
    assert "--executablePath={install}/browser/chrome-headless-shell" in s.args
    assert {"list_pages", "new_page", "take_screenshot", "emulate"} <= set(s.tools)
    assert s.env["CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS"] == "1"
    for downloads in m.install.extra.values():
        assert any("chrome-headless-shell" in d.url and d.to == "browser" for d in downloads)
    # Only the dev-ui mode, on the person's own Chrome, stays out.
    assert len(m.notices) == 1 and "dev-ui" in m.notices[0]


def test_cloudflare_security_audit_runs_on_node_and_asks_before_osv():
    e = registry.load_one("cloudflare-security-audit")
    m = e.manifest
    assert m.pack.tools == {"node": "node/bin/node"} and m.install.method == "release"
    # Its benchmark folder is not imported; the skill, its README and licence are.
    assert sorted(upstream.read_record(e.source_dir)["paths"]) == ["LICENSE", "README.md",
                                                                    "skills"]
    assert not (e.source_dir / "bench").exists()
    assert m.network.web == "public" and any("OSV" in r for r in m.risk.reasons)
    assert "ask the person first" in (e.adapter_dir / m.pack.brief).read_text()
