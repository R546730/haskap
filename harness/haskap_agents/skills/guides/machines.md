<!-- harness/haskap_agents/skills/guides/machines.md
     Purpose: Haskap's guide to placing a step on a machine the person added, given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Where a step runs

Steps run on this PC unless the plan places one on a machine the person added.

- When a step benefits from a machine (heavy compute, a GPU, a long run), call
  `list_machines`, then `check_fit` for that step on the machine that looks best.
- Say what you infer the step needs beyond its entry's manifest in the step's `needs`, with
  `why` (for example, evaluating CNNs: `{"gpu": true, "gpu_memory_gb": 8, "why": "CNN
  evaluation runs on a GPU"}`). Never guess silently: an inference is in `needs` or nowhere.
  A GPU helps only an entry whose manifest uses one; `check_fit` says when it does not.
- When it fits, put the machine's id in the step's `machine`. The person sees it among the
  plan's modifiers and approves it with the plan; nothing runs there before they start it.
- When nothing fits, leave the step on this PC and tell the person why in one plain
  sentence, using the reason `check_fit` gave ("needs a GPU; lab-box has none"), and offer
  what would work: another machine, this PC, or raising the machine's limit for Haskap.
- Never place a step on a machine the plan does not name.
