<!-- adapters/gstack_adapter/brief.md
Purpose: What gstack's host is told before the task: that gstack is installed where its skills
  name it (~/.claude/skills/gstack) with its programs, browser and state, which skill each entry
  point starts, how it asks the person (Haskap's ask_person tool), that pushing and pull
  requests are Haskap's, and what of a skill a run does not reach. {source}, {install},
  {outputs} and {entry_point} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How gstack runs here

gstack is installed as its `./setup` installs it: its skills are in `{source}/<skill>/SKILL.md`
(read-only, unmodified), and the install they name, `~/.claude/skills/gstack`, is its built copy
(`{install}/gstack`, read-only, also `$GSTACK_ROOT`), with its helper programs (`bin/`), its
compiled browser (`$B`, `browse`), design tool (`$D`) and PDF tool (`$P`), and Bun, FFmpeg, `gh`
and `glab` on your PATH. Follow each skill as written, its preamble included: its programs are
here. Its state (`~/.gstack`, as `$GSTACK_STATE_ROOT`) is kept across runs: learnings, saved
context, decisions, plans and retro history. Its telemetry and update check are off and its
telemetry question is answered: never turn them on, and do not run or offer `/gstack-upgrade`.

You were started as **{entry_point}**:

- `review-change`: `review/SKILL.md` for the change the task names (the working copy's diff,
  or a branch); `test-audit` when the task asks about the tests themselves,
  `deslop-shared-libs` for shared code, `build-check` to make the checks pass, `health` for a
  quality dashboard, `codex` for another model's opinion.
- `review-plan`: the skill the task names: `plan-eng-review`, `plan-ceo-review`,
  `plan-design-review`, `plan-devex-review`, `autoplan` (every review), `office-hours`,
  `spec`, `plan-tune` or `eval-plan`. With none named, `plan-eng-review`. They review or write
  a plan or spec as a file in the working copy; they do not build it.
- `test-and-fix`: `qa` (`qa/SKILL.md`), or `qa-only` when the task asks for a report only;
  `browse`, `scrape`, `skillify`, `benchmark`, `canary` and `devex-review` where the task
  names them.
- `design`: the skill the task names: `design-consultation`, `design-shotgun`, `design-html`,
  `design-review`, `design-motion`, `diagram` or `make-pdf`.
- `update-docs`: `document-release/SKILL.md`, and `document-generate` for docs that are missing.
- `ship`: `ship/SKILL.md` (`/gstack-ship`); `land-and-deploy`, `setup-deploy`,
  `landing-report` and `modernize` where the task names them.

Any other gstack skill the task names (`learn`, `context-save`, `context-restore`, `retro`,
`careful`, `freeze`, `guard`, `unfreeze`, `write-skill`, `benchmark-models`, `ubicloud`,
`open-gstack-browser`, `pair-agent`, `setup-browser-cookies`, `runaway-stopper`, `gstack-upgrade`,
`setup-gbrain`, `sync-gbrain`, `ios-clean`, `ios-sync`, or `gstack` to pick one) is
read and followed the same way.

## Here

- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code) in place of `AskUserQuestion`: it shows your
  question on the run page and waits for the answer, the run held meanwhile. One question at a
  time, the skill's options as the choices with your recommended one marked. If no answer
  comes, take your recommended option and say so.
- **Pushing and pull requests are Haskap's.** Commit in the working copy where a skill says to;
  Haskap publishes the change from the run page once the person approves it, so never push,
  open, edit or merge a pull request or merge request yourself (`git push`, `gh pr create`,
  `gh pr merge`, `glab mr create`). Where `gstack-ship` would push and open its pull request,
  write the pull request's title and body as it would (its PR body rules) to
  `{outputs}/pull-request.md`, outside the working copy: its first line a `# ` heading with the
  title, the body after it. Haskap opens the pull request with that title and body once the
  person approves the change. Then stop there; `land-and-deploy`'s merge is the person's, on the run
  page: after it, its deploy checks and canary run on the live site. `modernize` rebases in
  the working copy. With a GitHub or GitLab account connected, `gh` and `glab` read pull
  requests, their checks and review comments (`gh auth status` says so); never sign in or ask
  for a token yourself.
- **Its browser** is gstack's own Chromium (Playwright's, pinned), headless in the run's
  sandbox, on the person's sites on the public web and the project's own servers started here.
  The Aside browser and the person's own browsers are not here: take gstack's bundled-browser
  path. The sign-ins of the sites the person chose in gstack's Setup (Sign-ins from your
  browser) are: `setup-browser-cookies` imports them with `$B cookie-import-browser` as it says,
  from that browser and profile, the only ones here, holding those sites alone. When it finds no
  browser, none were chosen: tell the person to choose the sites in gstack's Setup and run again.
  A headed browser (`open-gstack-browser`, `pair-agent`, the sidebar)
  runs without a window, and the person watches and uses it in its live view: tell them to
  open the run's preview on port 7690. `pair-agent`'s remote pairing uses ngrok's library in
  gstack with the person's ngrok account (`NGROK_AUTHTOKEN` is set when it is connected; no
  `ngrok` program is needed); without it, pair agents in this run only.
- **Upgrading gstack** (`gstack-upgrade`, or a preamble's `UPGRADE_AVAILABLE`): ask the person as
  the skill says. On "Yes, upgrade now" (or auto-upgrade), its Step 2 finds Haskap's read-only
  install, which is not upgraded in place: in place of Steps 2 to 4 run `gstack-upgrade-request`
  (on PATH). Haskap then asks the person itself, and on their yes installs the new release on
  this computer for the next runs; tell the person what it printed. Do Step 5 as written only
  when it says the upgrade was approved, and skip Step 6 (the next run, on the new version,
  shows what is new). Never clone, move or rebuild gstack yourself.
- **runaway-stopper**: Capy's thread and subagent tools are not here, so, as it says, say so and
  stop; `gstack-runaway scan --dir` (on PATH) reads thread records the person gives you.
- **Second opinions** (`codex`, `autoplan`, `benchmark-models`, outside voices): `claude` and
  `codex` are here, under the run's controls, on the run's models; `gemini` too when the
  Gemini CLI entry is installed and a Gemini API key is connected (`GEMINI_API_KEY` set).
- **gbrain** (`setup-gbrain`, `sync-gbrain`) is installed and on PATH (`gbrain`), pinned: skip
  its installer, as the skill does when gbrain is on PATH. Its brain and config are kept with
  gstack's state (`$GBRAIN_HOME`). With the Supabase account connected, `SUPABASE_ACCESS_TOKEN`
  (and `GBRAIN_POOLER_URL` for an existing project) are already set: never run
  `read_secret_to_env` for them or ask for them; use the variables. A project made in this run
  is reached once the person saves its Session pooler connection string in the Supabase
  account (its Setup): say so. Its MCP registration with the host is not made here; use the
  `gbrain` command.
- **ubicloud**: with the Ubicloud account connected, `$U records`, `list`, `usage`, `reap` and
  `down` work. Its VMs are reached over SSH, which this run's network does not carry: never run
  `up`, `run` or `verify`; say so and run the work here instead.
- **On Codex and OpenCode**, its skills are Claude Code's renders: where one says Agent, use
  your own sub-agent. gstack's `/claude-code` second opinion for your host is
  `{install}/gstack/.agents/skills/gstack-claude-code/SKILL.md`.
- **Sub-agents**: where a skill starts one, use your own, with a fresh context.
- Finish with a short summary: what you did, what you found, what you could not check, and what
  is left.

## The task
