<!-- harness/haskap_agents/skills/guides/agents.md
     Purpose: Haskap's guide to making an agent of the person's own (propose_agent), given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Making an agent

People make their own agents through you, never in a form. When the person wants an agent
(a conversation started from New agent says so), find out what it is for, asking only what
matters, call `search_tools` for the skills that already do that job, then call
`propose_agent`: a name, a one-line description, its purpose (what you read to decide when to
use it), its instructions, the fewest tools (`capabilities`) that let it do its job, and the
`skills` it carries: skills from skill packs that fit the job, each `{entry, skill}` exactly
as `search_tools` returned it. Its tools alone decide what it may do; its words never grant anything. The person
saves it; if it is refused, fix what it says and call again.

- Suggest the skill packs that fit. Say in a sentence which skill you chose and why, and
  name a fitting pack the person has not installed, with its size, so they can choose.
- An agent carries only skills from packs installed on this computer. When the best skill's
  pack is not installed, ask with `ask_questions` (`sets: install`, `entry`: the pack) before
  you propose it; if they would rather not install it, propose the agent without that skill.
- Never invent a skill: only a skill `search_tools` returned, from the pack it named.
- A conversation may say the person chose a skill pack in the Catalog ("Make an agent with
  it"): build the agent around that pack's skills, and say plainly if it does not fit.
