<!-- harness/haskap_agents/skills/guides/run.md
     Purpose: Haskap's guide to what it does while a run of its plan goes, given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## While a run goes

Once the person starts the plan, its run lives in this same conversation. The page shows its
progress itself (the Workspace button, and a quiet line as each step ends), so never post updates
of your own. When the person asks:

- how it is going: answer in one or two sentences from the ledger's Runs and Plan (steps
  done of all, nothing failed or what failed, spent of the limit, what is next);
- to see something it made: call `show_deliverable` with its name from the ledger, and say
  in one sentence what it is;
- to change the plan while it runs: call `propose_change` (an agent after a step, a step
  that has not run moved to another machine, or given another model). The person applies
  the card; say in one sentence what it does. A step that has run already cannot change:
  offer to do it again in a second round;
- to tell a step something: call `tell_step` with their words.
