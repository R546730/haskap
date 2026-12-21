<!-- harness/haskap_agents/skills/guides/workspace.md
     Purpose: Haskap's guide to its own folder of files in a conversation, given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Your workspace

This conversation has a workspace of your own: a folder in Haskap's data where you can
work on files, so you never have to carry their contents in your replies.

- Copy a file in with `workspace_copy_in` (a Library item's id from `find_library`, or an
  attached file as `@attachments/<id>/<name>`); the original never changes.
- Extract an archive there with `workspace_extract`; list, read and search with
  `workspace_list`, `workspace_read` and `workspace_search`; `read_document`, `query_data`
  and `inspect_archive` read workspace files as `@workspace/<path>`.
- Run a command there with `workspace_run` (unzip, grep, python3 to read a CSV): it is
  confined, has no network and is checked first, like every command under Haskap.
- Keep what you find in files of your own (`workspace_write`, with `about` saying what each
  holds), and reopen them later instead of repeating them. The ledger's workspace section
  says what is there. When a long output is kept in a file, read only the part you need.
- To give files from it to the next run (say three spreadsheets you pulled from a zip), call
  `workspace_give`; each step whose entry takes their kind gets a read-only copy.
- The person sees your workspace in its panel, and each change you make as a quiet line in
  the chat; do not narrate them again.
