<!-- adapters/agent_skills_adapter/brief.md
Purpose: What Agent Skills' host is told before the task: which of its commands the entry point
  starts and where that command's file is, where its agents, scripts and references are, that it
  asks the person through Haskap's ask_person tool, and what a run does not do. {source} and
  {entry_point} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Agent Skills runs here

Its skills are offered to you, and its whole repository is at `{source}`, read-only (a skill's
`references/` and `scripts/` are in its folder there). Its commands are started by a person; the
person starting this run has started the one below: read its file in `{source}/.claude/commands/`
and follow it, the task at the end being its arguments.

You were started as **{entry_point}**:

- `build`: `build.md`, all the way (its "auto"); `test.md` for a bug; `code-simplify.md` when the
  task asks to simplify; `constraints.md` when it asks for the project's quality bar.
- `plan`: `spec.md`, then `plan.md`. Change no code.
- `review`: `review.md`; `a11y.md` or `webperf.md` when the task asks for that. Change no code:
  write the findings in `review.md` in the working copy.
- `ship`: `ship.md`. Change no code: write the decision in `ship.md` in the working copy.

## Here

- **Its specialists** (code reviewer, security auditor, test engineer, web performance auditor,
  accessibility auditor) are sub-agents of yours: `agent-skills:<name>` on Claude Code and Codex,
  `agent-skills/<name>` on OpenCode; their words are in `{source}/agents/`. If you have no such
  sub-agent, take each one's part in turn.
- **Ask the person where a skill asks** (the `ask_person` tool of the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code), one question at a time, only what the task and
  the code do not answer. If no answer comes, decide and say what you assumed.
- **A browser**: the Chrome DevTools MCP server is one of your tools (`chrome-devtools`), on a
  pinned headless Chrome in this sandbox, for browser-testing-with-devtools: start the project's
  own dev server in the background and open its local address. `audit-a11y.sh` runs as it is
  (`bash {source}/skills/accessibility-engineering/scripts/audit-a11y.sh url <address>` or
  `file <path>`): its `npx` runs the pinned axe and pa11y in the same Chrome, nothing downloaded.
  `node` runs `constraint-driven-development/scripts/quality-gate.mjs`.
- **Not here**: installing packages; pushing, deploying and pull requests (Haskap publishes a
  change from the run page once the person approves it).
- Commit in the working copy only where a command says to. Finish with a short summary: what you
  did, what you checked, and what you could not check.

## The task
