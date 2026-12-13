// adapters/gstack_adapter/shim/capy.ts: Haskap's Capy bridge for gstack's captain (and
// runaway-stopper), copied into gstack's installation at install (bin/capy.ts). Capy's in-thread
// tools (tools.thread.*, tools.subagent.*, tools.capy.*) exist only inside a Capy thread; here the
// run's agent is the controller (the Captain) and its lanes are Capy threads, so this gives the
// same tools, by the same names, on Capy's public REST API (https://api.capy.ai/api/v1, the
// person's organization API key in CAPY_API_KEY, made in Capy under Settings, API) and on this
// machine: tools.capy.bash, write, read and edit act on the run's own jail, as Capy's act on the
// thread's own machine. Its Drive is gstack's kept state ($GSTACK_STATE_ROOT/captain), which
// Capy's API does not expose. The key is sent to Capy's API alone (apiBase: never another host,
// no redirect followed), never printed.
// Used by: shim/capy-run.ts (upstream's execute programs), shim/gstack-mcp.ts (the same tools
// as MCP tools), tests/entries/test_gstack_capy.py.
import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export const API = "https://api.capy.ai/api/v1";
// The longest a 429's retry-after is waited, and how many times one request is tried.
const RETRY_MAX_S = 60;
const TRIES = 5;
// A thread's messages page: Capy's own limit.
const PAGE_MAX = 200;

// An error a tool answers with: what Capy answered (its _tag, the contract) or why a call is
// not offered here, in words a program can show.
export class CapyError extends Error {
  tag: string;
  status: number;
  constructor(message: string, tag = "", status = 0) {
    super(message);
    this.tag = tag;
    this.status = status;
  }
}

type Env = Record<string, string | undefined>;

// Returns: The API base requests go to: Capy's own, or (a stand-in for tests) a server on this
//   jail's loopback named by CAPY_API_BASE. Errors: CapyError for any other host, so the key
//   never leaves for one.
export function apiBase(env: Env = process.env): string {
  const asked = (env.CAPY_API_BASE || "").replace(/\/+$/, "");
  if (!asked || asked === API) return API;
  let u: URL;
  try {
    u = new URL(asked);
  } catch {
    throw new CapyError(`CAPY_API_BASE ${JSON.stringify(asked)} is not a URL`);
  }
  const loopback = ["127.0.0.1", "localhost", "[::1]", "::1"].includes(u.hostname);
  if (!loopback || !["http:", "https:"].includes(u.protocol)) {
    throw new CapyError(`the Capy key is sent only to ${API} (or a stand-in on this machine's ` +
      `loopback), not to ${u.host}`);
  }
  return asked;
}

// Returns: The key, or a CapyError saying how to connect the account.
function key(env: Env): string {
  const k = (env.CAPY_API_KEY || "").trim();
  if (!k) {
    throw new CapyError("no Capy account is connected: the person adds their Capy organization " +
      "API key (Capy, Settings, API) in gstack's Setup, then runs again", "haskap/NoAccount");
  }
  return k;
}

// Returns: A promise settled after ``ms`` milliseconds.
export const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, Math.max(0, ms)));

// Returns: The JSON Capy answered for ``method`` ``route`` (with ``query`` and a JSON ``body``),
//   after waiting out a 429's retry-after. Errors: CapyError with Capy's _tag and status.
export async function call(method: string, route: string, opts: { query?: Record<string, unknown>; body?: unknown; env?: Env } = {}): Promise<any> {
  const env = opts.env ?? process.env;
  const url = new URL(apiBase(env) + route);
  for (const [k, v] of Object.entries(opts.query ?? {})) {
    if (v === undefined || v === null || v === "") continue;
    for (const one of Array.isArray(v) ? v : [v]) url.searchParams.append(k, String(one));
  }
  const headers: Record<string, string> = {
    Authorization: `Bearer ${key(env)}`,
    Accept: "application/json",
    "User-Agent": "haskap-gstack-capy-bridge",
  };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  for (let n = 1; ; n++) {
    let res: Response;
    try {
      res = await fetch(url, {
        method,
        headers,
        body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
        redirect: "error",
      });
    } catch (e) {
      throw new CapyError(`Capy's API could not be reached (${method} ${route}): ` +
        String((e as Error)?.message ?? e).split("\n")[0]);
    }
    const text = await res.text();
    let doc: any = null;
    try {
      doc = text ? JSON.parse(text) : null;
    } catch {
      doc = null;
    }
    if (res.status === 429 && n < TRIES) {
      const wait = Number(res.headers.get("retry-after") ?? doc?.retryAfterSeconds ?? 5);
      await sleep(Math.min(RETRY_MAX_S, Number.isFinite(wait) ? wait : 5) * 1000);
      continue;
    }
    if (!res.ok) {
      const tag = String(doc?._tag ?? "");
      const said = doc?.message ? `: ${String(doc.message).slice(0, 300)}` : "";
      throw new CapyError(`Capy answered ${res.status} ${tag || "(no tag)"} to ${method} ` +
        `${route}${said}`, tag, res.status);
    }
    return doc;
  }
}

const enc = encodeURIComponent;
const get = (route: string, query?: Record<string, unknown>, env?: Env) => call("GET", route, { query, env });
const post = (route: string, body?: unknown, env?: Env) => call("POST", route, { body: body ?? {}, env });

// ---------------------------------------------------------------- the crew this controller runs

// Returns: The folder of the controller's Drive: gstack's kept state's captain/ (made).
export function driveDir(env: Env = process.env): string {
  const root = env.GSTACK_STATE_ROOT || path.join(env.HOME || os.homedir(), ".gstack");
  const dir = path.join(root, "captain");
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

interface Crew { project?: string; threads: Array<{ id: string; title?: string | null; project?: string | null; added_at: string }> }

// Returns: The crew this controller runs (the lanes it created or added), kept in its Drive.
export function readCrew(env: Env = process.env): Crew {
  try {
    const doc = JSON.parse(fs.readFileSync(path.join(driveDir(env), "capy-crew.json"), "utf8"));
    if (doc && Array.isArray(doc.threads)) return doc;
  } catch {
    // none yet, or unreadable: an empty crew
  }
  return { threads: [] };
}

// Writes ``crew`` to the Drive (a temporary file, then renamed over it).
function writeCrew(crew: Crew, env: Env): void {
  const file = path.join(driveDir(env), "capy-crew.json");
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(crew, null, 1) + "\n", { mode: 0o600 });
  fs.renameSync(tmp, file);
}

// Changes the crew by ``edit`` (read fresh, then written).
function changeCrew(env: Env, edit: (c: Crew) => void): Crew {
  const crew = readCrew(env);
  edit(crew);
  writeCrew(crew, env);
  return crew;
}

// ---------------------------------------------------------------- shapes

// Returns: A thread record as the in-thread tools give it: Capy's own fields, with its code
//   (Capy's API has no thread codes: here a thread's code is its id) and snake-case times.
function thread(t: any): any {
  if (!t || typeof t !== "object") return t;
  return { ...t, code: t.id, created_at: t.createdAt, updated_at: t.updatedAt };
}

// Returns: A subagent row as tools.subagent.list gives it (path, title, status), with its spend
//   in credits: Capy's API gives a subagent's spend in credits, not tokens.
function subagentRow(s: any): any {
  return {
    id: s.id, path: s.subagentPath ?? s.taskPath, label: `Subagent ${s.subagentPath ?? s.taskPath}`,
    title: s.title, status: s.status, archived: s.archived, parent_id: s.parentId,
    cost: { credits: s.usage?.totalCredits ?? 0 }, created_at: s.createdAt, updated_at: s.updatedAt,
    last_activity_at: s.lastActivityAt,
  };
}

// Returns: The id a call names (``thread_id``, ``id`` or ``code``). Errors: for "this", which
//   is a Capy thread's own name for itself: here the controller is this Haskap run.
function threadId(a: any): string {
  const id = String(a?.thread_id ?? a?.threadId ?? a?.id ?? a?.code ?? "").trim();
  if (!id) throw new CapyError("name the thread (thread_id: its id)");
  if (id === "this") {
    throw new CapyError('"this" is the thread running the program, and here that is this ' +
      "Haskap run, which is not a Capy thread: its spend is on its run page", "haskap/NotAThread");
  }
  return id;
}

// Returns: Every page of a list Capy pages with ``after``, up to ``max`` rows.
async function pagedAfter(route: string, env: Env, max = 2000): Promise<any[]> {
  const out: any[] = [];
  let after: string | undefined;
  while (out.length < max) {
    const page = await get(route, { after, limit: PAGE_MAX }, env);
    out.push(...(page?.items ?? []));
    if (!page?.cursor || page.cursor === after) break;
    after = page.cursor;
  }
  return out;
}

// Returns: The tokens Capy counted for thread ``t`` (its subagents' spend included, as Capy's
//   usage series counts it toward the thread), from its usage series since it was made (a year
//   at most, the series' reach). Errors: CapyError when the series cannot be read.
async function threadTokens(t: any, env: Env): Promise<number> {
  const now = Date.now();
  const made = Date.parse(t?.createdAt ?? "");
  const from = new Date(Math.max(Number.isFinite(made) ? made : now, now - 365 * 864e5));
  from.setUTCHours(0, 0, 0, 0);
  let tokens = 0;
  let cursor: string | undefined;
  for (let pages = 0; pages < 50; pages++) {
    const page = await get("/usage/series", {
      from: from.toISOString(), to: new Date(now).toISOString(), granularity: "day",
      groupBy: "thread", threadIds: t.id, limit: "1000", cursor,
    }, env);
    for (const row of page?.items ?? []) {
      if (row?.dimensions?.threadId && row.dimensions.threadId !== t.id) continue;
      tokens += Number(row?.tokens?.inputTokens ?? 0) + Number(row?.tokens?.outputTokens ?? 0);
    }
    if (!page?.cursor || page.cursor === cursor) break;
    cursor = page.cursor;
  }
  return tokens;
}

// Returns: A thread's transcript as tools.thread.get's ``transcript`` option gives it: with
//   ``before`` the page older than that cursor, else its newest messages (Capy's API pages from
//   the oldest, so it reads forward to the end, keeping the last pages whole so ``beforeCursor``
//   leaves no gap); ``tools: false`` leaves out tool entries.
async function transcript(id: string, o: any, env: Env): Promise<{ items: any[]; beforeCursor: string | null }> {
  const limit = Math.max(1, Math.min(PAGE_MAX, Number(o?.limit ?? 100) || 100));
  const keep = (items: any[]) => (o?.tools === false ? items.filter((i) => i?.source !== "tool") : items);
  if (o?.before) {
    const page = await get(`/threads/${enc(id)}/messages`, { before: o.before, limit }, env);
    return { items: keep(page?.items ?? []), beforeCursor: page?.beforeCursor ?? null };
  }
  let prev: any = null;
  let page = await get(`/threads/${enc(id)}/messages`, { limit }, env);
  let after: string | null = page?.cursor ?? null;
  for (let n = 0; after && n < 10000; n++) {
    const next = await get(`/threads/${enc(id)}/messages`, { after, limit }, env);
    if ((next?.items ?? []).length) {
      prev = page;
      page = next;
    }
    // A null cursor is the end; an unchanged one means messages not yet settled.
    if (!next?.cursor || next.cursor === after) break;
    after = next.cursor;
  }
  const items = page?.items ?? [];
  if (prev && items.length < limit) {
    return { items: keep([...(prev.items ?? []), ...items]), beforeCursor: prev.beforeCursor ?? null };
  }
  return { items: keep(items), beforeCursor: page?.beforeCursor ?? null };
}

// Returns: The project new lanes are made in: ``asked``, else the crew's, else the only one
//   the key reaches. Errors: CapyError naming the projects when there are several.
async function projectFor(asked: unknown, env: Env): Promise<string> {
  if (asked) return String(asked);
  const crew = readCrew(env);
  if (crew.project) return crew.project;
  const all = (await get("/projects", undefined, env))?.items ?? [];
  if (all.length === 1) return all[0].id;
  const names = all.map((p: any) => `${p.id} (${p.name}: ${(p.repos ?? []).map((r: any) => r.repoFullName).join(", ")})`);
  throw new CapyError(`name the Capy project (project: its id); the key reaches ${all.length ? names.join("; ") : "none"}`);
}

// Returns: Rows ``items`` from ``cursor`` ("offset:<n>"), ``limit`` of them, and the next cursor.
function pageOf(items: any[], cursor: unknown, limit: unknown): { items: any[]; cursor: string | null } {
  const start = Math.max(0, Number(String(cursor ?? "").replace(/^offset:/, "")) || 0);
  const n = Math.max(1, Number(limit ?? 100) || 100);
  return { items: items.slice(start, start + n), cursor: start + n < items.length ? `offset:${start + n}` : null };
}

// ---------------------------------------------------------------- this machine

// gstack's checkout on a Capy machine ($HOME/.local/share/gstack, GSTACK_CAPY_ROOT's default), as
// a path or a command names it.
const CAPY_CHECKOUT = /(\$\{HOME\}|\$HOME|~|\/home\/user)\/\.local\/share\/gstack(?=[\/\s'"]|$)/g;

// Returns: ``text`` (a path or a command) with a Capy machine's places named as this jail's:
//   gstack's checkout there is its installation here ($GSTACK_ROOT), and its home (/home/user)
//   is this jail's home.
function onThisMachine(text: string, env: Env): string {
  const home = env.HOME || os.homedir();
  const out = env.GSTACK_ROOT ? text.replace(CAPY_CHECKOUT, () => env.GSTACK_ROOT!) : text;
  return home === "/home/user" ? out : out.replace(/(^|[\s'"=:(])\/home\/user(?=\/|$)/g, (_m, b) => b + home);
}

// Returns: ``p`` on this machine (onThisMachine; ~ is the home).
function here(p: string, env: Env): string {
  return onThisMachine(p, env).replace(/^~(?=\/|$)/, env.HOME || os.homedir());
}

// Returns: {output, exit_code} of ``command`` run by bash on this machine (stdout and stderr
//   together), ended after ``timeout`` seconds (600 by default).
function bash(a: any, env: Env): Promise<{ output: string; exit_code: number }> {
  const command = onThisMachine(String(a?.command ?? ""), env);
  const limit = Math.max(1, Number(a?.timeout ?? 600) || 600) * 1000;
  return new Promise((resolve) => {
    const child = spawn("bash", ["-c", command], { cwd: a?.cwd ? here(String(a.cwd), env) : process.cwd(), env: env as NodeJS.ProcessEnv, stdio: ["ignore", "pipe", "pipe"] });
    const parts: Buffer[] = [];
    child.stdout.on("data", (b) => parts.push(b));
    child.stderr.on("data", (b) => parts.push(b));
    const timer = setTimeout(() => child.kill("SIGTERM"), limit);
    child.on("close", (code, signal) => {
      clearTimeout(timer);
      resolve({ output: Buffer.concat(parts).toString("utf8"), exit_code: code ?? (signal ? 124 : 1) });
    });
    child.on("error", (e) => {
      clearTimeout(timer);
      resolve({ output: String(e.message), exit_code: 127 });
    });
  });
}

// ---------------------------------------------------------------- the tools

// Returns: Capy's in-thread tools, by their own names, on Capy's API and this machine. A tool
//   Capy's API has no route for (tools.drive.*, tools.pr.*, tools.issue.*) answers with why.
export function makeTools(env: Env = process.env): any {
  const t = {
    thread: {
      // A crew's threads (its live status from Capy), a Capy Captain's crew (``captain``) or a
      // project's threads (``scope: "all"``), with ``status`` kept.
      async list(a: any = {}) {
        const wanted = a.status ? new Set([].concat(a.status)) : null;
        const ok = (x: any) => !wanted || wanted.has(x?.status);
        if (a.captain) {
          const all = ((await get(`/captains/${enc(String(a.captain))}/crew`, undefined, env))?.items ?? []).filter(ok);
          return pageOf(all.map(thread), a.cursor, a.limit);
        }
        if (a.scope === "all") {
          const page = await get("/threads", { projectId: await projectFor(a.project ?? a.projectId, env), limit: a.limit, cursor: a.cursor }, env);
          return { items: (page?.items ?? []).filter(ok).map(thread), cursor: page?.cursor ?? null };
        }
        const crew = readCrew(env);
        const live = await Promise.all(crew.threads.map(async (c) => {
          try {
            return thread(await get(`/threads/${enc(c.id)}`, undefined, env));
          } catch (e) {
            return { id: c.id, code: c.id, title: c.title ?? null, status: "unreadable", error: (e as Error).message };
          }
        }));
        return pageOf(live.filter((x) => x.status === "unreadable" || ok(x)), a.cursor, a.limit);
      },
      // One thread: Capy's record, its code, its spend (cost.tokens from Capy's usage series,
      // cost.credits), its subagents (in credits: Capy gives no subagent tokens, so ``tasks`` is
      // empty and ``tasks_total`` counts them) and, asked for, its transcript.
      async get(a: any = {}) {
        const id = threadId(a);
        const rec = await get(`/threads/${enc(id)}`, undefined, env);
        const [subs, tokens] = await Promise.all([
          pagedAfter(`/threads/${enc(id)}/subagents`, env),
          threadTokens(rec, env).catch((e) => e as Error),
        ]);
        const doc: any = {
          ...thread(rec),
          cost: { credits: rec?.usage?.totalCredits ?? 0, ...(typeof tokens === "number" ? { tokens } : { tokens_unreadable: String(tokens.message) }) },
          tasks: [], tasks_total: subs.length, subagents: subs.map(subagentRow),
        };
        if (typeof rec?.crewCount === "number") doc.crew = rec.crewCount;
        if (a.transcript) doc.transcript = await transcript(id, a.transcript === true ? {} : a.transcript, env);
        return doc;
      },
      // A new lane: a thread in the crew's project with its first message (its brief), added to
      // this controller's crew. Capy dedupes a retried create by its request id.
      async create(a: any = {}) {
        const message = String(a.message ?? a.prompt ?? "").trim();
        if (!message) throw new CapyError("a new thread needs its first message (message: the lane's brief)");
        const projectId = await projectFor(a.project ?? a.projectId, env);
        const body: any = { requestId: String(a.request_id ?? a.requestId ?? crypto.randomUUID()), projectId, message };
        if (a.title) body.title = String(a.title);
        if (a.model) body.model = typeof a.model === "string" ? { modelId: a.model } : a.model;
        if (a.machine ?? a.machineSize) body.machineSize = a.machine ?? a.machineSize;
        if (a.captain ?? a.captainId) body.captainId = a.captain ?? a.captainId;
        const made = await post("/threads", body, env);
        changeCrew(env, (c) => {
          c.project ??= projectId;
          if (!c.threads.some((x) => x.id === made.id)) c.threads.push({ id: made.id, title: made.title ?? body.title ?? null, project: projectId, added_at: new Date().toISOString() });
        });
        return thread(made);
      },
      // Sends a thread a message (``delivery``: interrupt, the default, steer or queue).
      async message(a: any = {}) {
        const id = threadId(a);
        const text = String(a.text ?? a.message ?? "").trim();
        if (!text) throw new CapyError("say what to send (text)");
        const body: any = { text };
        if (a.delivery) body.delivery = a.delivery;
        if (a.client_key ?? a.clientKey) body.clientKey = a.client_key ?? a.clientKey;
        return { thread_id: id, ...(await post(`/threads/${enc(id)}/message`, body, env)) };
      },
      // Interrupts a thread's turn without a message.
      async interrupt(a: any = {}) {
        const id = threadId(a);
        return { thread_id: id, ...(await post(`/threads/${enc(id)}/interrupt`, undefined, env)) };
      },
      // Archives threads (``threads``, or ``thread_id``): Capy stops their turns and their
      // subagents'; each leaves the crew.
      async archive(a: any = {}) {
        const ids = (a.threads ?? [threadId(a)]).map((x: unknown) => threadId({ thread_id: x }));
        const out = [];
        for (const id of ids) {
          const done = await post(`/threads/${enc(id)}/archive`, undefined, env);
          changeCrew(env, (c) => { c.threads = c.threads.filter((x) => x.id !== id); });
          out.push(thread(done));
        }
        return { items: out };
      },
    },
    subagent: {
      // A thread's whole subagent tree, parents first.
      async list(a: any = {}) {
        const id = threadId(a);
        return { thread_id: id, tasks: (await pagedAfter(`/threads/${enc(id)}/subagents`, env)).map(subagentRow), truncated: false };
      },
      // One subagent (by ``id``, or ``thread_id`` and ``path``), with its messages unless
      // ``transcript`` is "none".
      async get(a: any = {}) {
        let sid = a.id ?? a.subagent_id;
        if (!sid) {
          const id = threadId(a);
          const row = (await pagedAfter(`/threads/${enc(id)}/subagents`, env)).find((s) => (s.subagentPath ?? s.taskPath) === String(a.path));
          if (!row) throw new CapyError(`no subagent ${a.path} in thread ${id}`);
          sid = row.id;
        }
        const out: any = subagentRow(await get(`/subagents/${enc(sid)}`, undefined, env));
        if (a.transcript !== "none") out.transcript = { items: await pagedAfter(`/subagents/${enc(sid)}/messages`, env, Number(a.limit ?? 400) || 400) };
        return out;
      },
      // Capy's API drives a subagent only through its thread: each path is sent to its thread
      // as runaway-stopper's own words for a crew thread's subagent ("Stop Subagent <path>: ...").
      async stop(a: any = {}) {
        const id = threadId(a);
        const paths: string[] = [].concat(a.paths ?? a.path ?? []).map(String);
        if (!paths.length) throw new CapyError("name the subagents to stop (paths)");
        const why = String(a.reason ?? "past its limit");
        const sent = [];
        for (const p of paths) sent.push({ path: p, ...(await post(`/threads/${enc(id)}/message`, { text: `Stop Subagent ${p}: ${why}.`, delivery: "steer" }, env)) });
        return { thread_id: id, sent, note: "Capy's API has no subagent stop: each was asked of its thread, which stops it" };
      },
    },
    captain: {
      async list(a: any = {}) { return get("/captains", { limit: a.limit, cursor: a.cursor }, env); },
      async get(a: any = {}) { return thread(await get(`/captains/${enc(String(a.captain ?? a.id))}`, undefined, env)); },
      async crew(a: any = {}) { return { items: ((await get(`/captains/${enc(String(a.captain ?? a.id))}/crew`, undefined, env))?.items ?? []).map(thread) }; },
      async digest(a: any = {}) { return get(`/captains/${enc(String(a.captain ?? a.id))}/digest`, undefined, env); },
    },
    crew: {
      // Adds a thread to a crew: a Capy Captain's (``captain``) or this controller's.
      async add(a: any = {}) {
        const id = threadId(a);
        if (a.captain) return thread(await post(`/captains/${enc(String(a.captain))}/crew`, { threadId: id, ...(a.confirm_access ? { confirmAccess: true } : {}) }, env));
        const rec = await get(`/threads/${enc(id)}`, undefined, env);
        changeCrew(env, (c) => { if (!c.threads.some((x) => x.id === id)) c.threads.push({ id, title: rec?.title ?? null, project: rec?.projectId ?? null, added_at: new Date().toISOString() }); });
        return thread(rec);
      },
      // Takes a thread out of a crew (a Capy Captain's, or this controller's) without archiving it.
      async remove(a: any = {}) {
        const id = threadId(a);
        if (a.captain) return thread(await call("DELETE", `/captains/${enc(String(a.captain))}/crew/${enc(id)}`, { env }));
        changeCrew(env, (c) => { c.threads = c.threads.filter((x) => x.id !== id); });
        return { id, code: id, removed: true };
      },
    },
    automation: {
      async list(a: any = {}) { return get("/automations", { projectId: a.project ?? a.projectId, enabled: a.enabled, limit: a.limit, cursor: a.cursor }, env); },
      async get(a: any = {}) { return get(`/automations/${enc(String(a.id))}`, undefined, env); },
      // A new automation, with Capy's own fields (name, prompt, triggers, ...).
      async create(a: any = {}) {
        const { request_id, project, ...rest } = a;
        return post("/automations", { requestId: String(request_id ?? rest.requestId ?? crypto.randomUUID()), ...rest, projectId: await projectFor(project ?? rest.projectId, env) }, env);
      },
      async trigger(a: any = {}) { return post(`/automations/${enc(String(a.id))}/trigger`, { requestId: String(a.request_id ?? crypto.randomUUID()) }, env); },
      async enable(a: any = {}) { return post(`/automations/${enc(String(a.id))}/enable`, undefined, env); },
      async disable(a: any = {}) { return post(`/automations/${enc(String(a.id))}/disable`, undefined, env); },
      async runs(a: any = {}) { return get(`/automations/${enc(String(a.id))}/runs`, { limit: a.limit }, env); },
    },
    project: {
      async list() { return get("/projects", undefined, env); },
    },
    capy: {
      bash: (a: any = {}) => bash(a, env),
      async write(a: any = {}) {
        const p = here(String(a.path ?? ""), env);
        fs.mkdirSync(path.dirname(p), { recursive: true });
        fs.writeFileSync(p, String(a.content ?? ""));
        return { path: p, bytes: Buffer.byteLength(String(a.content ?? "")) };
      },
      async read(a: any = {}) {
        const p = here(String(a.path ?? ""), env);
        return { path: p, content: fs.readFileSync(p, "utf8") };
      },
      async edit(a: any = {}) {
        const p = here(String(a.path ?? ""), env);
        const text = fs.readFileSync(p, "utf8");
        const old = String(a.old_string ?? a.old ?? "");
        const n = old ? text.split(old).length - 1 : 0;
        if (n === 0 || (n > 1 && !a.replace_all)) throw new CapyError(n ? `${n} matches in ${p}; pass replace_all` : `no match in ${p}`);
        fs.writeFileSync(p, a.replace_all ? text.split(old).join(String(a.new_string ?? "")) : text.replace(old, () => String(a.new_string ?? "")));
        return { path: p, replaced: a.replace_all ? n : 1 };
      },
    },
  };
  const missing: Record<string, string> = {
    drive: `Capy's API does not expose the Drive: the controller's Drive is ${path.join(env.GSTACK_STATE_ROOT || "~/.gstack", "captain")}, kept across runs`,
    pr: "pull requests are not opened or changed through Capy here: lanes open theirs in Capy, and Haskap publishes this run's change",
    issue: "Capy's issue tools are not offered here",
  };
  // Any other namespace or name answers with why it is not here.
  return new Proxy(t, {
    get(target: any, ns: string | symbol) {
      if (typeof ns !== "string" || ns === "then") return undefined;
      const tools = target[ns];
      if (!tools) {
        return new Proxy({}, { get: (_o, name) => typeof name === "string" && name !== "then" ? () => Promise.reject(new CapyError(`tools.${ns}.${name} is not offered here: ${missing[ns] ?? "Capy's API has no route for it"}`)) : undefined });
      }
      return new Proxy(tools, { get: (o, name) => typeof name !== "string" || name === "then" ? undefined : o[name] ?? (() => Promise.reject(new CapyError(`tools.${ns}.${name} is not offered here: Capy's API has no route for it`))) });
    },
  });
}
