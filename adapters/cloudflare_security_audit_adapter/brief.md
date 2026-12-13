<!-- adapters/cloudflare_security_audit_adapter/brief.md
Purpose: What Cloudflare Security Audit's host is told before the task: where the skill is and
  its $SKILL_DIR, the Node its scripts run on, that its reviewers are the host's own sub-agents,
  that its dependency check asks the person first, and that it asks through Haskap's ask_person
  tool. {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Cloudflare Security Audit runs here

Its skill is in `{source}/skills/security-audit/`, read-only: that folder is the skill's
`$SKILL_DIR` (`SKILL_DIR={source}/skills/security-audit`). `node` on your PATH is the pinned
Node its scripts run on; they need nothing else. Write its output directory in the working copy
(or where the task says), never in the skill's folder.

- **Reviewers**: start them with your own sub-agent tool, read-only, as the skill says to do
  first. `delegate/run-agents.cjs` starts a CLI by name, which is not on your PATH here.
- **The dependency check** is the one step that sends data out (the public names and versions of
  the locked packages, to OSV and the package registries): ask the person first, as the skill
  says, and run it only if they agree.
- **Ask the person when the skill says to.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. One question at a time; if no answer comes,
  take the cautious choice (no full audit, no network step) and say so.
- Finish with a short summary: what you reviewed, what you found, and what is left.

## The task
