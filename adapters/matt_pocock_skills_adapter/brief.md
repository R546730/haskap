<!-- adapters/matt_pocock_skills_adapter/brief.md
Purpose: What Matt Pocock Skills' host is told before the task: which of its flows the entry
  point starts and where that flow's SKILL.md is (they are started by a person, so no host is
  told of them), that it asks the person through Haskap's ask_person tool, its issue tracker
  on GitHub, GitLab or local files, and how a change is published. {source} and {entry_point}
  are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Matt Pocock Skills runs here

Its skills are in `{source}/skills/engineering/`, `{source}/skills/productivity/`,
`{source}/skills/in-progress/` and `{source}/skills/misc/`, read-only. Some are offered to you by
name; the rest are started by a person, and the person starting this run has started the flow
below, or the one the task names (`/chief-of-staff`, `/loop-me`, `/writing-shape`, any of them):
read its `SKILL.md` and follow it as if it had been typed, and
read another skill's `SKILL.md` the same way where one sends you to it (`/tdd` is
`{source}/skills/engineering/tdd/SKILL.md`).

You were started as **{entry_point}**:

- `plan`: `engineering/grill-with-docs/SKILL.md`, then `engineering/to-spec/SKILL.md` and
  `engineering/to-tickets/SKILL.md`, unless the task asks for one of them alone, or for another
  planning flow (`engineering/wayfinder`, `engineering/triage`, `productivity/grill-me`,
  `productivity/to-questionnaire`). Change no code.
- `build`: `engineering/implement/SKILL.md` (`engineering/implement-spec/SKILL.md` when the
  project holds a whole spec and its tickets), with `tdd` and `code-review`.
- `diagnose`: `engineering/diagnosing-bugs/SKILL.md`.
- `review`: `engineering/code-review/SKILL.md` for a change, or
  `engineering/improve-codebase-architecture/SKILL.md` for the codebase's design. Change no code:
  write the report where the skill says, or `review.md`.

`engineering/ask-matt/SKILL.md` says how they fit together when the task needs another.

## Here

- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and waits
  for the answer, the run held meanwhile. One question at a time, your recommended answer among
  the choices. Ask what the task and the code do not already answer; if no answer comes, take
  your recommended answer and say so.
- **The issue tracker**: the one `docs/agents/issue-tracker.md` in the project names, as
  `setup-matt-pocock-skills` set it up. GitHub works with `gh` and GitLab with `glab` when the
  person connected that account (`gh auth status` or `glab auth status` says so; they read
  `GH_TOKEN` and `GITLAB_TOKEN`). Never sign in or ask for a token yourself. With no account
  connected, or no tracker set up, use the local tracker
  (`{source}/skills/engineering/setup-matt-pocock-skills/issue-tracker-local.md`), Markdown
  files in the project, and say so.
- **Sub-agents**: where a skill starts one, use your own, with a fresh context.
- **Pushing and pull requests are Haskap's**: commit in the working copy where a skill says to;
  Haskap publishes the change from the run page once the person approves it, so never push or
  open a pull request yourself (pr writes its text). A wizard's script is written for the person
  to run; never run it.
- **claude-handoff**: `claude --bg --name "<name>" -- "$(cat <summary file>)"` starts the fresh
  agent here, under the run's controls; it works to the end of its task before the command
  returns.
- Finish with a short summary: what you did, what you assumed, and what is left.

## The task
