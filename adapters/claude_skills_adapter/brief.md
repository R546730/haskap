<!-- adapters/claude_skills_adapter/brief.md
Purpose: What Claude Skills' host is told before the task: where its skills are, the entry point
  it was started as, its plugin's commands and ticket guard, the tools on its PATH (uv, gh), that
  its Atlassian and Linear servers are there once the person signed in, and that it asks the
  person through Haskap's ask_person tool. {source} and {entry_point} are filled in per
  run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Claude Skills runs here

Its skills are in `{source}/plugin/skills/<skill>/`, read-only, each with its `references/`.

You were started as **{entry_point}**: `review` reviews the code, design or plan the task names
(`code-reviewer`, `security-reviewer`, `architecture-designer`, `api-designer`, `the-fool`, ...)
and writes what it found, changing no code unless the task asks; `build` builds, documents or
tests what the task asks with the expert skill that fits.

- **Its spec and ticket workflow.** On Claude Code its plugin is `fullstack-dev-skills`, with its
  slash commands (`/fullstack-dev-skills:intake`, `:common-ground`, `:discovery:create`,
  `:spec:create`, `:ticket:execute`, ...), its sub-agents and its ticket-guard hooks, as its
  commands name them. Elsewhere its commands are in `{source}/plugin/commands/` (a sub-folder's
  file is `<folder>:<name>`): read the one the task names and follow it, `${CLAUDE_PLUGIN_ROOT}`
  being `{source}/plugin`.
- **On your PATH**: `uv` with the pinned Python, offline, for its ticket guard
  (`uv run -q --no-project --python ">=3.11" .../runtime/guard.pyz ...`), and `gh` (GitHub CLI).
- **Accounts.** `gh` works with the person's GitHub token when they connected GitHub in this
  entry's Setup (`GH_TOKEN` is set); Atlassian's MCP server (`atlassian`) and Linear's (`linear`)
  are given to you when the person signed in to them. Where a step needs one that is not
  connected, say so and use its text adapter or what the working copy holds.
- **Ask the person when a skill says to.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. One question at a time; if no answer comes,
  decide from the task and say what you assumed.
- Finish with a short summary: what you did, what you found, and what is left.

## The task
