// harness/ui/page/activity_panel.js
// Purpose: The Workspace panel's Activity tab (page/workspace_panel.js): everything that happened in a
//   conversation and its run: The run, then The chat, each newest first, in groups: each step of the run (every model
//   request, tool call, command, file, Haskap check and note: its live signals, harness.entries.signals),
//   with the state's mark, its time and, when it failed, why; the run's key moments (started, stopped, checked,
//   decided: harness.ui.host_runs.events_of); and each turn of Haskap's or a guest's in the chat
//   (harness.haskap_agents.activity), its steps as in the chat's Timeline. A group shows its newest few,
//   with the rest a press away. Filters: Commands (the chat's with their output), Changes (the chat's as
//   diffs), Searches (with their results, what they cost, and the pages a browser opened), Model requests
//   and Problems, each with how many, and a search; one step of the run can be shown alone.
// Used by: page/workspace_panel.js (paDraw, paAsk), page/conversation_run.js (paReader: a run's live
//   signals, GET /api/entry-runs/<id>/live); the chat's steps are drawn by page/new_planner.js (npTlStep,
//   npTerm, npTlDiff), searches and pages by page/entry_run.js (erSearches, erPages).

const PA_CSS = `
.pa-bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.pa-bar[hidden],.pa-find[hidden]{display:none}
.pa-chip{min-height:30px;padding:0 12px;border:1px solid var(--line);border-radius:min(999px,var(--r-cap));background:transparent;color:var(--dim);font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.pa-chip:hover{color:var(--ink)}
.pa-chip[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent-ring);color:var(--ink);font-weight:600}
.pa-chip[data-filter=problems]{color:var(--st-failed);border-color:color-mix(in srgb,var(--st-failed) 45%,var(--line))}
.pa-bar .pa-find:not([hidden]){margin-inline-start:auto;width:32px;min-height:30px;padding:0;display:grid;place-items:center}
.pa-find svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round}
.pa-bar input[type=search]{flex:1 1 100%;min-width:0}.pa-bar input[hidden]{display:none}
.pa-only{margin:0;font-size:13px}.pa-only[hidden]{display:none}
.pa-list{display:grid;min-width:0}
.pa-part{margin:0;padding:0 0 12px;font-size:15px;font-weight:650}.pa-group + .pa-part{padding-top:18px;border-top:1px solid var(--line)}.pa-part + .pa-group{padding-top:0}
.pa-group{display:grid;gap:8px;min-width:0;padding:14px 0}.pa-group + .pa-group{border-top:1px solid var(--line-soft)}.pa-group:first-child{padding-top:0}
.pa-head{display:flex;align-items:center;gap:10px;min-width:0}.pa-group .pa-head .st-ic{width:18px;height:18px;flex:none}
.pa-head h3{margin:0;font-size:14px;font-weight:600;min-width:0;overflow-wrap:anywhere;flex:1}.pa-head .dim{font-size:13px;white-space:nowrap;font-variant-numeric:tabular-nums}
.pa-why{margin:0;padding-inline-start:28px;color:var(--st-failed);font-size:13px;overflow-wrap:anywhere}
.pa-rows{list-style:none;margin:0;padding:0;padding-inline-start:28px;display:grid;gap:7px;font-size:13px}
.pa-rows li{display:grid;grid-template-columns:44px 84px minmax(0,1fr);gap:10px;align-items:baseline}
.pa-rows time{color:var(--dim);font-variant-numeric:tabular-nums;font-size:12.5px}.pa-kind{color:var(--dim);overflow-wrap:anywhere}
.pa-text{font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere;min-width:0}.pa-text{display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden}.pa-text .add{color:var(--st-completed)}.pa-text .del{color:var(--st-failed)}
.pa-rows li[data-bad] .pa-text{color:var(--st-failed)}
.pa-rows li[data-kind=run]{grid-template-columns:44px minmax(0,1fr)}.pa-rows li[data-kind=run] .pa-text{font-family:inherit;font-size:13px}
.pa-in{padding-inline-start:28px;display:grid;gap:8px;min-width:0}.pa-in .np-rail{margin:0}.pa-in [data-part=np-term-open]{display:none}
.pa-more{justify-self:start;margin-inline-start:28px}
.ws-change{display:grid;gap:4px;min-width:0}.ws-change-when{font-size:12px;color:var(--dim)}
.ws-change[data-picked=true] .er-diff-file{border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
.pa-in .np-tl-refused p{margin:0}.pa-in .np-tl-refused code{font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere}
@media (max-width:560px){.pa-rows,.pa-in,.pa-why{padding-inline-start:0}.pa-more{margin-inline-start:0}.pa-rows li{grid-template-columns:44px minmax(0,1fr)}.pa-kind{display:none}.pa-chip{min-height:38px}.pa-bar .pa-find{width:38px;min-height:38px}}
`;
(() => { const s = document.createElement('style'); s.id = 'activity-panel-css'; s.textContent = PA_CSS; document.head.append(s); })();

// How many rows a group shows before "N more", and how many more each press shows.
const PA_ROWS = 5, PA_MORE = 100;
// What is shown: {filter (all, commands, changes, searches, model or problems), q (the search), find
// (whether its box shows), node and name (one step of the run alone), pick (the action whose change is
// shown first), more (group key -> rows shown)}; whose it is in paOf.
let paSt = {filter: 'all', q: '', find: false, node: '', name: '', pick: '', more: {}}, paOf = '';
const PA_FILTERS = [['all', T('All')], ['commands', T('Commands')], ['changes', T('Changes')], ['searches', T('Searches')], ['model', T('Model')], ['problems', T('Problems')]];
// A run's row by its signal's kind.
const PA_KIND = {model: T('Model'), tool: T('Tool'), command: T('Command'), file: T('File'), check: T('Check'), note: T('Note'), control: T('Control')};

// Sets what Activity shows as it is opened (o: {filter, pick, node, name}; what is not given is as it
// opens by itself).
function paAsk(o){
  if (o.filter || o.pick || o.node || paSt.node || paSt.pick) paSt = {...paSt, filter: o.filter || (o.node || o.pick ? 'all' : paSt.filter), pick: o.pick || '', node: o.node || '', name: o.name || ''};
}

// The live signals of run id, read with a cursor so only what is new is fetched. Returns {read()
// (resolves to {count, files, notes}), all (every event, oldest first), steps, notes}.
function paReader(id){
  const me = {all: [], steps: {}, notes: [], cursor: ''};
  me.read = async () => {
    let got;
    do {
      got = await api('/api/entry-runs/' + encodeURIComponent(id) + '/live' + (me.cursor ? '?after=' + encodeURIComponent(me.cursor) : ''));
      me.cursor = got.next; me.steps = got.steps || {}; me.notes = got.notes || [];
      me.all.push(...(got.events || []));
    } while (got.more);
    return {count: me.all.length, files: me.all.filter(e => e.kind === 'file').length, notes: me.notes};
  };
  return me;
}

// Returns: signal e of a run in a few words, as [words, class or ''] pieces: a file's path with its
// lines added and removed, a command that was let through as itself, anything else as it is said.
function paWords(e){
  if (e.kind === 'file' && e.path) return [[String(e.path).replace(/^(workspace|outputs)\//, ''), ''], ...(e.change === 'removed' ? [[T('Deleted'), 'del']] : []),
    ...(e.lines_added ? [['+' + e.lines_added, 'add']] : []), ...(e.lines_removed ? [['−' + e.lines_removed, 'del']] : [])];
  if (e.kind === 'command' && e.allowed !== false && e.command) return [[e.command, '']];
  return [[e.text || '', '']];
}

// Whether signal e of a run is a row of its own (a step's start and end are its group's, and what the
// person did is the run's) and went wrong.
const paRow = e => e.kind !== 'step' && (e.kind !== 'control' || e.control === 'model_moved');
const paBad = e => (e.kind === 'command' && e.allowed === false) || (e.kind === 'model' && Number(e.status) >= 400)
  || (e.kind === 'check' && ['failed', 'blocked'].includes(e.verdict)) || /^Refused/.test(e.text || '');
// The filters signal e of a run is under, besides All.
function paUnder(e){
  const out = e.kind === 'command' || (e.kind === 'tool' && e.command) ? ['commands'] : e.kind === 'file' ? ['changes'] : e.web ? ['searches'] : e.kind === 'model' ? ['model'] : [];
  if (paBad(e)) out.push('problems'); return out;
}
// The filters step a of a turn in the chat is under, besides All.
function paUnderChat(a){
  const out = a.kind === 'run' ? ['commands'] : a.diff && a.state === 'done' ? ['changes'] : a.group === 'web' || a.kind === 'deep_research' ? ['searches'] : [];
  if (a.state === 'failed' || a.state === 'refused') out.push('problems'); return out;
}

// Returns: the groups of on ({cid, v, run}: page/workspace_panel.js), newest first: a step of the run
// {key, node, name, state, began, ended, why, at, rows (its signals)}, the run {key, run: true, rows
// (its events)}, a turn of the chat {key, turn, at, rows (its steps)}.
function paGroups(on){
  const out = [], rv = on.run && on.run.v;
  if (rv) {
    const by = new Map();
    for (const e of on.run.act.all) if (paRow(e)) { const k = e.node || ''; if (!by.has(k)) by.set(k, []); by.get(k).push(e); }
    const stages = rv.stages || [];
    // (A step that failed before it did anything says why all the same.)
    for (const s of stages) if (s.state === 'failed' && !by.has(s.id)) by.set(s.id, []);
    for (const [node, rows] of by) {
      if (!node) continue;
      const s = stages.find(x => x.id === node) || {}, fl = rv.failure && rv.failure.node === node ? rv.failure : null;
      const label = s.id ? crStageFor(rv, s) : '', name = s.id ? crStageName(rv, s) : crStepName(rv, node);
      out.push({key: 'step:' + node, node, name: label ? name + ' · ' + label : name, state: s.state || 'completed', began: crSecs(s.began), ended: crSecs(s.ended),
        why: s.state === 'failed' ? sentence((fl && fl.reason) || s.detail) : '', at: Math.max(crSecs((rows[rows.length - 1] || {}).at), crSecs(s.ended), crSecs(s.began)), rows: rows.slice().reverse()});
    }
    const events = [...(rv.events || [])].reverse();
    if (events.length) out.push({key: 'run', run: true, state: crState(rv), at: crSecs(events[events.length - 1].at), rows: events.concat((by.get('') || []).slice().reverse())});
  }
  for (const t of (on.v.activity || {}).turns || []) if ((t.actions || []).length)
    out.push({key: 'turn:' + (t.id || t.t0), turn: t, at: Number(t.t0 || 0), rows: npTlCorrected(t.actions).slice().reverse()});
  return out.sort((a, b) => b.at - a.at);
}

// Draws Activity in box for on ({cid, v (the conversation's view), run (the run shown's crRun, or null)}),
// again only when what it shows changed; its scroll, its search and the keyboard's place are kept.
function paDraw(box, on){
  const of = (on.cid || '') + '|' + (on.run ? on.run.rid : '');
  if (paOf.split('|')[0] !== on.cid) { const keep = paSt; paSt = {filter: keep.filter, q: '', find: false, node: keep.node, name: keep.name, pick: keep.pick, more: {}}; }
  paOf = of;
  if (!box.pa) {
    const bar = el('div', 'pa-bar'); bar.dataset.part = 'activity-filters';
    const chips = el('span'); chips.style.display = 'contents';
    const find = el('button', 'pa-chip pa-find'); find.type = 'button'; find.dataset.part = 'activity-find'; find.setAttribute('aria-label', T('Search activity')); find.title = T('Search activity');
    find.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6"/><path d="m15 15 5 5"/></svg>';
    const q = el('input'); q.type = 'search'; q.placeholder = T('Search activity'); q.setAttribute('aria-label', T('Search activity')); q.dataset.part = 'activity-search';
    const only = el('p', 'pa-only'); only.dataset.part = 'activity-only';
    const est = el('p', 'dim er-totals'); est.dataset.part = 'estimate-actual'; est.hidden = true;
    const list = el('div', 'pa-list'); list.dataset.part = 'activity-list';
    bar.append(chips, find, q); box.append(bar, only, est, list);
    box.pa = {bar, chips, find, q, only, est, list, sig: ''};
  }
  const b = box.pa, st = paSt, rv = on.run && on.run.v;
  const again = () => { b.sig = ''; paDraw(box, on); };
  const groups = paGroups(on), n = {all: 0, commands: 0, changes: 0, searches: 0, model: 0, problems: 0};
  for (const g of groups) for (const r of g.rows) { n.all += 1; if (!g.run) for (const k of g.turn ? paUnderChat(r) : paUnder(r)) n[k] += 1; }
  if (rv) n.problems += groups.filter(g => g.why && !g.rows.some(paBad)).length;
  if (rv) n.searches += (rv.searches || []).length + (rv.browser || []).length - on.run.act.all.filter(e => e.web).length;
  const sig = JSON.stringify([of, st, groups.map(g => [g.key, g.state, g.rows.length, g.ended, g.why, g.turn]), n, rv && [rv.output, rv.searches, rv.browser, rv.estimate, rv.state]]);
  if (b.sig === sig) return;
  b.sig = sig;
  b.find.hidden = n.all <= PA_ROWS && !st.find; b.find.setAttribute('aria-expanded', String(st.find)); b.q.hidden = !st.find; if (b.q.value !== st.q) b.q.value = st.q;
  b.find.onclick = () => { st.find = !st.find; st.q = ''; again(); if (st.find) b.q.focus(); };
  b.q.oninput = () => { st.q = b.q.value; again(); };
  // The filters there is something under (the one chosen stays); none when there is only All.
  const kinds = PA_FILTERS.filter(([k]) => k === 'all' || n[k] || st.filter === k), had = document.activeElement, focus = had && box.contains(had) ? had.dataset.key : '';
  b.chips.textContent = '';
  if (kinds.length > 1) for (const [k, words] of kinds) {
    const c = el('button', 'pa-chip', k === 'all' ? words : words + ' ' + n[k]); c.type = 'button'; c.dataset.filter = k; c.dataset.key = 'f:' + k; c.setAttribute('aria-pressed', String(st.filter === k));
    c.onclick = () => { st.filter = k; st.pick = ''; again(); }; b.chips.append(c);
  }
  b.bar.hidden = b.find.hidden && !b.chips.childElementCount;
  b.only.textContent = ''; b.only.hidden = !st.node;
  if (st.node) { const all = el('button', 'link small', T('Show everything')); all.type = 'button'; all.dataset.part = 'activity-all'; all.dataset.key = 'all'; all.onclick = () => { st.node = st.name = ''; again(); };
    b.only.append((st.name ? T('Showing {name} only.', {name: st.name}) : T('Showing one step only.')) + ' ', all); }
  if (rv) entryRunEstimate(b.est, rv); else b.est.hidden = true;
  b.list.textContent = '';
  const text = st.q.trim().toLowerCase();
  if (st.filter === 'searches' && rv && !st.node) for (const x of [erSearches(rv), erPages(rv)]) if (x && (!text || x.textContent.toLowerCase().includes(text))) { const g = el('div', 'pa-group'); g.append(x); b.list.append(g); }
  const draw = (g, into) => {
    if (st.node && g.node !== st.node) return;
    // (The run's searches and pages are the lists above, with what they found.)
    if (st.filter === 'searches' && !g.turn && !st.node) return;
    const x = paGroup(g, on, text, again); if (x) into.append(x);
  };
  for (const g of groups) if (!g.turn) draw(g, b.list);
  if (rv && rv.output && st.filter === 'all' && !st.node && !text) { const g = el('section', 'pa-group'); g.dataset.part = 'entry-run-output'; g.append(el('h3', 'ws-h', T('What it printed')), el('pre', 'er-output', rv.output));
    // (A run that did not start did nothing else.)
    if (rv.state === 'not_started') b.list.prepend(g); else b.list.append(g); }
  // The run, then the chat, each under its name where there is both a run and a conversation.
  const parts = rv && on.cid, chat = document.createDocumentFragment();
  for (const g of groups) if (g.turn) draw(g, chat);
  const part = words => { const h = el('h2', 'pa-part', words); h.dataset.part = 'activity-part'; return h; };
  if (parts && b.list.childElementCount) b.list.prepend(part(T('The run')));
  if (parts && chat.childElementCount) b.list.append(part(T('The chat')));
  b.list.append(chat);
  if (!b.list.childElementCount) b.list.append(el('p', 'ws-facts', n.all ? T('Nothing here matches.') : T('Nothing yet. Each call Haskap or a guest makes is listed here as it runs.')));
  if (focus) { const f = [...box.querySelectorAll('[data-key]')].find(x => x.dataset.key === focus); if (f) f.focus({preventScroll: true}); }
  const picked = st.pick && b.list.querySelector('[data-picked=true]');
  if (picked && st.shown !== st.pick) { st.shown = st.pick; requestAnimationFrame(() => picked.scrollIntoView({block: 'start'})); }
}

// Returns: group g of on as it is shown under the filter and the search text, or null when none of it
// is; again() draws Activity anew.
function paGroup(g, on, text, again){
  const st = paSt, f = st.filter;
  let rows = g.rows;
  if (f !== 'all') rows = g.run ? [] : rows.filter(r => (g.turn ? paUnderChat(r) : paUnder(r)).includes(f));
  const words = r => g.turn ? [r.target, r.meta, r.why, r.kind, r.name].join(' ') : (r.text || '') + ' ' + (PA_KIND[r.kind] || '');
  const name = g.run ? T('Key moments') : g.turn ? g.turn.name || 'Haskap' : g.name;
  if (text && !name.toLowerCase().includes(text)) rows = rows.filter(r => words(r).toLowerCase().includes(text));
  const why = g.why && (f === 'all' || f === 'problems') && (!text || (name + ' ' + g.why).toLowerCase().includes(text));
  if (!rows.length && !why) return null;
  const sec = el('section', 'pa-group'); sec.dataset.part = 'activity-group'; sec.dataset.group = g.key; if (g.node) sec.dataset.node = g.node;
  const head = el('div', 'pa-head'), side = el('span', 'dim');
  const state = g.turn ? {working: 'running', failed: 'failed', stopped: 'stopped'}[g.turn.state] || 'completed' : g.state;
  if (g.turn) { const at = new Date(g.at * 1000); side.textContent = String(at.getHours()).padStart(2, '0') + ':' + String(at.getMinutes()).padStart(2, '0'); }
  else if (g.state === 'running' && g.began) side.append(npTimer(g.began));
  else if (g.began && g.ended) side.textContent = crDur(g.ended - g.began);
  head.append(window.HaskapStatus.icon(state), el('h3', null, name), side); sec.append(head);
  if (why) { const p = el('p', 'pa-why', g.why); p.dataset.part = 'activity-why'; sec.append(p); }
  // The newest few; the one asked for is always among them.
  const at = st.pick ? rows.findIndex(r => r.id === st.pick) : -1, most = Math.max(st.more[g.key] || PA_ROWS, at + 1), shown = rows.slice(0, most);
  if (g.turn) {
    const into = el('div', 'pa-in');
    if (f === 'commands') for (const a of shown) into.append(paTerm(on.cid, a));
    else if (f === 'changes') for (const a of shown) into.append(paChange(on.cid, a));
    else { const ol = el('ol', 'np-rail'); ol.setAttribute('aria-label', name); for (const a of shown) ol.append(npTlStep(a, {cid: on.cid, key: on.cid + ':ws:'})); into.append(ol); }
    sec.append(into);
  } else if (shown.length) {
    const ul = el('ul', 'pa-rows');
    for (const r of shown) {
      const li = el('li'), t = el('time', null, whenText(r.at).split(' ').pop()); t.dateTime = r.at; t.title = whenText(r.at);
      li.dataset.kind = r.event ? 'run' : r.kind; if (r.event) li.dataset.event = r.event; if (r.id) li.dataset.id = r.id; if (!r.event && paBad(r)) li.dataset.bad = '1';
      const text = el('span', 'pa-text'); text.title = r.text;
      for (const [w, cls] of r.event ? [[r.text, '']] : paWords(r)) text.append(...(text.childNodes.length ? [' '] : []), cls ? el('span', cls, w) : w);
      li.append(t, ...(r.event ? [] : [el('span', 'pa-kind', PA_KIND[r.kind] || r.kind)]), text); ul.append(li);
    }
    sec.append(ul);
  }
  const left = rows.length - shown.length;
  if (left > 0) { const b = el('button', 'link small pa-more', T('{n} more', {n: left})); b.type = 'button'; b.dataset.part = 'activity-more'; b.dataset.key = 'm:' + g.key;
    b.onclick = () => { st.more[g.key] = most + PA_MORE; again(); }; sec.append(b); }
  return sec;
}

// A command of the chat's (action a of conversation cid) with its output, or that it was refused and why.
function paTerm(cid, a){
  if (a.state === 'refused') { const r = el('div', 'np-tl-refused'); r.dataset.part = 'ws-refused';
    const w = el('p', null, T('Refused:') + ' '); w.append(el('code', null, a.target || ''));
    r.append(w, el('p', 'dim', a.why || '')); return r; }
  return npTerm(cid, a);
}

// A change of Haskap's in its workspace (action a of conversation cid): what it did and when, and its diff.
function paChange(cid, a){
  const box = el('div', 'ws-change'); box.dataset.part = 'ws-change'; box.dataset.action = a.id;
  if (paSt.pick === a.id) box.dataset.picked = 'true';
  // (Its kind's words once done, with no target: page/new_planner.js NP_TL_WORDS.)
  const w = (NP_TL_WORDS[a.kind] || [])[4] || T('Changed');
  const at = new Date(Number(a.t1 || a.t0 || 0) * 1000).toLocaleTimeString(viewerLocale(), {hour: 'numeric', minute: '2-digit'});
  box.append(el('span', 'ws-change-when', T('{action} by {name} at {time}', {action: w, name: a.name || 'Haskap', time: at})));
  const d = npTlDiff(cid, a); if (d) box.append(d);
  return box;
}
