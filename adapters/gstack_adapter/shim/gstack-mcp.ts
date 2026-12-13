// adapters/gstack_adapter/shim/gstack-mcp.ts: gstack's MCP server in a Haskap run (copied into its
// installation at install, bin/gstack-mcp.ts; pack.mcp "gstack", on the pinned Bun), over stdio:
//   * allow_github_writes: the person's approval, on the run page, of the GitHub writes a
//     command will make (a merge, a push, a workflow run: captain's trains and merges). Its
//     question waits with the run held (Haskap's ask socket, HASKAP_ASK_SOCKET); on the person's
//     yes, writes to that repository are let through for the minutes asked (a grant file the
//     gh and git gates read: shim/gh, shim/git). Without it they refuse.
//   * Capy's in-thread tools by their own names (thread_list, thread_get, thread_create,
//     thread_message, thread_interrupt, thread_archive, subagent_list, subagent_get,
//     subagent_stop, captain_list, captain_get, captain_crew, captain_digest, crew_add,
//     crew_remove, automation_*, project_list) on Capy's API with the person's Capy account
//     (capy.ts), offered by Haskap only when that account is connected (pack.mcp by_account).
// Used by: harness.entries.packs.mcp_servers (manifest pack.mcp), tests/entries/test_gstack_capy.py.
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";
import { CapyError, makeTools } from "./capy.ts";

const tools = makeTools();
// The longest window of GitHub writes one approval opens, and the usual one, in minutes.
const GRANT_MAX_MIN = 240;
const GRANT_MIN = 60;
// The most text one tool result carries.
const RESULT_MAX = 200_000;

type Schema = Record<string, unknown>;
const str = (description: string): Schema => ({ type: "string", description });
const num = (description: string): Schema => ({ type: "number", description });
const obj = (properties: Record<string, Schema>, required: string[] = []): Schema => ({ type: "object", properties, required, additionalProperties: true });
const THREAD = { thread_id: str("The thread's id (jam_...); Capy's API has no thread codes, so its id is its code here.") };

// Each tool: what it does, its input, and the call it makes.
const TOOLS: Record<string, { description: string; inputSchema: Schema; run: (a: any) => Promise<unknown> }> = {
  allow_github_writes: {
    description: "Ask the person, on the run page, to allow the GitHub writes a command will make: merging pull requests, pushing branches or refs, dispatching or rerunning workflows (captain's trains and merges). Name the repository, say in plain words what will change and why, and list the exact commands. Only after their yes do gh and git let writes to that repository through, for the minutes asked (60 by default, 240 at most). Never for this run's own change, which Haskap publishes.",
    inputSchema: obj({ repo: str("owner/name of the GitHub repository the commands change."), what: str("In plain words: what will change and why (the PRs, the train, the workflow)."), commands: { type: "array", items: { type: "string" }, description: "The exact commands to be run." }, minutes: num("How long writes to this repository are allowed (default 60, at most 240).") }, ["repo", "what", "commands"]),
    run: allowGithubWrites,
  },
  thread_list: { description: "List the crew's threads (the lanes this controller created or added) with their live status; or a Capy Captain's crew (captain); or a project's threads (scope: \"all\", project). status keeps those statuses (working, waiting, idle, failed, archived).", inputSchema: obj({ scope: str("crew (default) or all"), captain: str("A Capy Captain's id: its crew."), project: str("A Capy project's id (scope all)."), status: { type: "array", items: { type: "string" } }, limit: num("Rows per page."), cursor: str("The previous page's cursor.") }), run: (a) => tools.thread.list(a) },
  thread_get: { description: "One thread: Capy's record, cost.tokens (Capy's usage series, its subagents included) and cost.credits, its subagents (credits only) and, with transcript, its newest messages (transcript.before for older ones; READY blocks and reports are its assistant entries).", inputSchema: obj({ ...THREAD, transcript: obj({ limit: num("Messages (at most 200)."), before: str("An older page's beforeCursor."), tools: { type: "boolean" } }) }, ["thread_id"]), run: (a) => tools.thread.get(a) },
  thread_create: { description: "Start a lane: a new Capy thread in the crew's project whose first message is its brief (the crew rules inline: lanes cannot read this controller's Drive), added to the crew. Billed to the person's Capy organization.", inputSchema: obj({ message: str("The lane's brief: its first message."), title: str("Its title."), project: str("A Capy project's id (the crew's, or the only one, by default)."), model: str("A Capy model id."), machine: str("small, medium, large, ultra, hyper or bigguy"), request_id: str("Reuse it when retrying the same create.") }, ["message"]), run: (a) => tools.thread.create(a) },
  thread_message: { description: "Send a thread a message: a slot call, the owner's words, a question (delivery: interrupt, the default, steer or queue).", inputSchema: obj({ ...THREAD, text: str("The message."), delivery: str("interrupt, steer or queue"), client_key: str("Deduplicates a resend.") }, ["thread_id", "text"]), run: (a) => tools.thread.message(a) },
  thread_interrupt: { description: "Interrupt a thread's current turn without a message.", inputSchema: obj(THREAD, ["thread_id"]), run: (a) => tools.thread.interrupt(a) },
  thread_archive: { description: "Archive crew threads (Capy stops their turns and subagents); each leaves the crew. Never one that holds an open pull request (R91): check its PRs with gh first.", inputSchema: obj({ threads: { type: "array", items: { type: "string" } }, ...THREAD }), run: (a) => tools.thread.archive(a) },
  subagent_list: { description: "A thread's whole subagent tree, parents first, each with its path, title, status and spend in credits (Capy's API gives no subagent tokens).", inputSchema: obj(THREAD, ["thread_id"]), run: (a) => tools.subagent.list(a) },
  subagent_get: { description: "One subagent (id, or thread_id and path), with its messages unless transcript is \"none\".", inputSchema: obj({ id: str("The subagent's id."), ...THREAD, path: str("Its dotted path, such as 1.2."), transcript: str("none to leave its messages out") }), run: (a) => tools.subagent.get(a) },
  subagent_stop: { description: "Stop a crew thread's subagents: Capy's API drives a subagent only through its thread, so each is asked of its thread (\"Stop Subagent <path>: <reason>.\").", inputSchema: obj({ ...THREAD, paths: { type: "array", items: { type: "string" } }, reason: str("Why, such as \"62M > 50M (R70)\".") }, ["thread_id", "paths"]), run: (a) => tools.subagent.stop(a) },
  captain_list: { description: "List the Capy Captains the key reaches.", inputSchema: obj({}), run: (a) => tools.captain.list(a) },
  captain_get: { description: "One Capy Captain.", inputSchema: obj({ captain: str("Its id.") }, ["captain"]), run: (a) => tools.captain.get(a) },
  captain_crew: { description: "A Capy Captain's crew.", inputSchema: obj({ captain: str("Its id.") }, ["captain"]), run: (a) => tools.captain.crew(a) },
  captain_digest: { description: "A Capy Captain's digest from its Drive (DIGEST.md, ONGOING.md or NOTES.md).", inputSchema: obj({ captain: str("Its id.") }, ["captain"]), run: (a) => tools.captain.digest(a) },
  crew_add: { description: "Add a thread to this controller's crew, or to a Capy Captain's (captain).", inputSchema: obj({ ...THREAD, captain: str("A Capy Captain's id.") }, ["thread_id"]), run: (a) => tools.crew.add(a) },
  crew_remove: { description: "Take a thread out of this controller's crew, or a Capy Captain's (captain), without archiving it.", inputSchema: obj({ ...THREAD, captain: str("A Capy Captain's id.") }, ["thread_id"]), run: (a) => tools.crew.remove(a) },
  automation_list: { description: "List Capy automations (project, enabled).", inputSchema: obj({ project: str("A project's id."), enabled: { type: "boolean" } }), run: (a) => tools.automation.list(a) },
  automation_get: { description: "One Capy automation.", inputSchema: obj({ id: str("Its id.") }, ["id"]), run: (a) => tools.automation.get(a) },
  automation_create: { description: "Create a Capy automation with Capy's own fields: name, prompt, triggers (such as [{\"type\": \"schedule\", \"cron\": \"0 2 * * *\", \"timezone\": \"America/Los_Angeles\"}]), and optionally model, repos, enabled. captain's daily flaky pass is one.", inputSchema: obj({ name: str("Its name."), prompt: str("The prompt each run starts a thread with."), triggers: { type: "array", items: { type: "object" } }, project: str("A project's id.") }, ["name", "prompt", "triggers"]), run: (a) => tools.automation.create(a) },
  automation_trigger: { description: "Run a Capy automation now (its run's thread is jamId).", inputSchema: obj({ id: str("Its id.") }, ["id"]), run: (a) => tools.automation.trigger(a) },
  automation_enable: { description: "Enable a Capy automation.", inputSchema: obj({ id: str("Its id.") }, ["id"]), run: (a) => tools.automation.enable(a) },
  automation_disable: { description: "Disable a Capy automation.", inputSchema: obj({ id: str("Its id.") }, ["id"]), run: (a) => tools.automation.disable(a) },
  automation_runs: { description: "A Capy automation's recent runs, each with its thread (jamId).", inputSchema: obj({ id: str("Its id."), limit: num("How many.") }, ["id"]), run: (a) => tools.automation.runs(a) },
  project_list: { description: "The Capy projects the key reaches, with their repositories.", inputSchema: obj({}), run: () => tools.project.list() },
};

// Returns: Where approved GitHub writes are recorded for the gh and git gates (made, private).
export function grantDir(): string {
  const dir = path.join(process.env.TMPDIR || "/tmp", "haskap-github-writes");
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  return dir;
}

// Returns: The person's answer to ``question`` with ``choices`` over Haskap's ask socket:
//   {answered, choice, answer} or {answered: false, why}.
function ask(question: string, choices: Array<{ label: string; detail: string }>): Promise<any> {
  const where = process.env.HASKAP_ASK_SOCKET || "/run/haskap-ask.sock";
  return new Promise((resolve) => {
    let got = "";
    const s = net.createConnection({ path: where }, () => {
      s.write(JSON.stringify({ op: "ask", question, choices, other: false }) + "\n");
    });
    s.on("data", (b) => { got += b.toString("utf8"); });
    s.on("end", () => {
      try {
        resolve(JSON.parse(got.split("\n")[0] || "{}"));
      } catch {
        resolve({ answered: false, why: "Haskap's answer could not be read" });
      }
    });
    s.on("error", (e) => resolve({ answered: false, why: `this run cannot ask the person (${e.message})` }));
  });
}

// Asks the person to allow the GitHub writes of ``a.commands`` on ``a.repo``; on their yes,
// records the grant for the gates. Returns: what happened, in words for the agent.
async function allowGithubWrites(a: any): Promise<string> {
  const repo = String(a?.repo ?? "").trim().replace(/^https?:\/\/github\.com\//i, "").replace(/\.git$/, "").toLowerCase();
  if (!/^[\w.-]+(\/[\w.-]+)+$/.test(repo)) throw new CapyError("repo is owner/name");
  const commands: string[] = [].concat(a?.commands ?? []).map(String).filter((c) => c.trim());
  const what = String(a?.what ?? "").trim();
  if (!what || !commands.length) throw new CapyError("say what will change (what) and list the commands");
  const minutes = Math.min(GRANT_MAX_MIN, Math.max(1, Math.round(Number(a?.minutes ?? GRANT_MIN) || GRANT_MIN)));
  const question = `${what}\n\nAllow these commands to change ${repo} on GitHub (merges, pushes, workflow runs) for the next ${minutes} minutes?\n\n${commands.map((c) => "  " + c).join("\n")}`;
  const got = await ask(question, [
    { label: "Allow", detail: `Writes to ${repo} only, for ${minutes} minutes` },
    { label: "Decline", detail: "Nothing is changed on GitHub" },
  ]);
  if (!got?.answered) return `Not allowed: no answer (${got?.why ?? "unanswered"}). Nothing was changed on GitHub; do not run the commands.`;
  if (got.choice !== 0) return `Declined by ${got.by ?? "the person"}${got.answer && got.answer !== "Decline" ? `: ${got.answer}` : ""}. Do not run the commands.`;
  const until = Math.floor(Date.now() / 1000) + minutes * 60;
  const file = path.join(grantDir(), `${until}-${crypto.randomUUID()}`);
  fs.writeFileSync(file, `${repo}\n${JSON.stringify({ repo, until, what, commands, by: got.by ?? "" })}\n`, { mode: 0o600 });
  return `Allowed by ${got.by ?? "the person"}: gh and git may change ${repo} for ${minutes} minutes. Run the commands now, as listed.`;
}

// Returns: The JSON-RPC answer to one request ``msg`` (null for a notification).
async function answer(msg: any): Promise<any> {
  const reply = (result: unknown) => ({ jsonrpc: "2.0", id: msg.id, result });
  switch (msg.method) {
    case "initialize":
      return reply({ protocolVersion: msg.params?.protocolVersion ?? "2025-06-18", capabilities: { tools: {} }, serverInfo: { name: "gstack", version: "1" } });
    case "ping":
      return reply({});
    case "tools/list":
      return reply({ tools: Object.entries(TOOLS).map(([name, t]) => ({ name, description: t.description, inputSchema: t.inputSchema })) });
    case "tools/call": {
      const tool = TOOLS[msg.params?.name];
      if (!tool) return reply({ content: [{ type: "text", text: `no tool ${msg.params?.name}` }], isError: true });
      try {
        const out = await tool.run(msg.params?.arguments ?? {});
        let text = typeof out === "string" ? out : JSON.stringify(out, null, 1);
        if (text.length > RESULT_MAX) text = text.slice(0, RESULT_MAX) + `\n(cut at ${RESULT_MAX} characters)`;
        return reply({ content: [{ type: "text", text }] });
      } catch (e) {
        return reply({ content: [{ type: "text", text: (e as Error)?.message ?? String(e) }], isError: true });
      }
    }
    default:
      if (msg.id === undefined || msg.id === null) return null;
      return { jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: `no method ${msg.method}` } };
  }
}

// Serves MCP over stdio: one JSON-RPC message per line, each answered as it finishes.
async function serve(): Promise<void> {
  let buffer = "";
  const decoder = new TextDecoder();
  for await (const chunk of Bun.stdin.stream()) {
    buffer += decoder.decode(chunk, { stream: true });
    let nl: number;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).trim();
      buffer = buffer.slice(nl + 1);
      if (!line) continue;
      let msg: any;
      try {
        msg = JSON.parse(line);
      } catch {
        process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } }) + "\n");
        continue;
      }
      answer(msg).then((out) => { if (out) process.stdout.write(JSON.stringify(out) + "\n"); });
    }
  }
}

if (import.meta.main) await serve();
