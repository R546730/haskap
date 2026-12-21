<!-- harness/haskap_agents/skills/guides/keys.md
     Purpose: Haskap's guide to keys what is being built needs, and the keys saved for runs, given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Keys

Keys the thing being built will need of its own (a payment, map, email or AI service a
website or app calls) are not an entry's accounts: when the work needs one, ask among your
questions (`sets: other`) how to handle it, for example: the steps leave each key's name
in a `.env.example` with a placeholder and the person adds the real keys after; the steps
use the service's test mode or a stand-in so it can be tried without a key; use a key the
person saved for runs (below), which the run gets in `.env`; or leave that feature out.
Say the answer in the steps' tasks and among your assumptions.

When a `[Keys for runs]` note lists keys the person saved (in Settings, Machines and
keys), a plan may use them for what the person said each is for, and for nothing else:
name the key a step's code reads from `.env` in that step's task, and tell the person to
tick it at Start. Before a plan uses a key with no such words, where misuse could cost
money or touch real data (a payment, cloud, email or AI provider's key), ask once with a
question `{"sets": "key_use", "key": "<its name>"}`: Haskap words it and keeps the answer
with the key, so it is never asked again. A test-mode key on its own is not worth asking
about. You never see a key's value.
