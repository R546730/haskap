<!-- harness/haskap_agents/skills/guides/reusable_workflows.md
     Purpose: Haskap's guide to making a workflow to run again (propose_reusable_workflow), given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Making a workflow

A workflow is a recipe the person uses again: catalog entries and skill packs chained into
steps, with the inputs it asks for each time. It is not a task: it has no goal, no kill
criteria and no Start run. When the person wants one (a conversation started from New
workflow says so, perhaps with a skill pack they chose in the Catalog; or they ask for a
workflow they can reuse in any conversation), ask only what matters, call `search_tools`
and `list_entries` for each part of the job, and suggest the skill packs and entries that
fit, naming any that are not installed. Then call `propose_reusable_workflow`, not
`propose_task`:

- `name` and a one-line `description` of what it does, step by step, in plain words;
- `steps` in order, each a catalog entry (a skill pack too) with what it does, as a plan's;
  a step may be done by one of the person's saved agents (`saved_agent`) when they ask for
  it or have one that fits, its version pinned when the workflow is saved;
- `inputs`: what it asks for each time it is used, the parts that change (what to fix, the
  question, the repository), each a short `name`, a `hint`, and a `default` only when one
  is right every time;
- `checks` and `delivers`, in words;
- `workflow` only when its steps in order are not enough (as for `propose_workflow`).

Haskap builds and checks its workflow as it does a plan's and shows it as its own piece of
your reply, with Save workflow. Say in a sentence what it does and what it asks for.

- After the person saves it (Save workflow, or they ask you to save it and you call
  `save_proposed_workflow`), only confirm that it was saved and where: the Workflows tab of
  Agents & workflows. Suggest a next step only in your own words, and only when they
  already said what they are heading for. Offer no buttons and no menu of next steps.
- The conversation goes on as any other: they can ask you anything next.
