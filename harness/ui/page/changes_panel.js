// harness/ui/page/changes_panel.js
// Purpose: Two tabs of the Workspace panel (page/workspace_panel.js). Changes: what changed in the code, the run's
//   change so far file by file (harness.host.deliverables.change_of), each file with who changed it and its first
//   lines, the rest a press away; then what Haskap wrote, changed and deleted in its own workspace, newest
//   first (harness.haskap_agents.activity). Terminal: what was run, oldest first as a terminal reads: each
//   step of the run's commands, the ones Haskap's safety check refused with why, and the chat's commands
//   with what they printed; last, what an interrupted run printed. A run's commands are recorded without
//   their output, and it says so.
// Used by: page/workspace_panel.js (chChanges, chTerminal). A file's lines are drawn by page/entry_run.js
//   (erDiffFile, erTouched), the chat's commands and diffs by page/new_planner.js (npTerm, npTlDiff), the
//   run's steps come from page/activity_panel.js (paRounds).

const CH_CSS = `
.ch-sum .add{color:var(--st-completed)}.ch-sum .del{color:var(--st-failed)}
.ws-change{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;min-width:0}.ws-change-when{font-size:12px;color:var(--dim)}
.ws-change[data-picked=true] .er-diff-file,.ch-cmd[data-picked=true] .np-term{border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
[data-part=run-changes],[data-part=own-changes],.ch-group{grid-template-columns:minmax(0,1fr)}.ch-group{display:grid;gap:8px;min-width:0}.ch-group .np-term{margin:0}.ch-group [data-part=np-term-open]{display:none}
.ws-h.ch-head{align-items:center}.ch-head .st-ic{width:16px;height:16px;flex:none}.ch-head .np-here-mark{width:18px;height:18px;color:var(--agent-color,var(--st-warning));font-weight:700}.ch-head b{font-weight:600;overflow-wrap:anywhere}.ch-head time{margin-inline-start:auto;color:var(--dim);font-weight:400;font-size:12.5px}
.ch-why{margin:0;padding:8px 12px;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
`;
(() => { const s = document.createElement('style'); s.id = 'changes-panel-css'; s.textContent = CH_CSS; document.head.append(s); })();

// How many files of a change show before "N more files", how many lines of each before "Show more", and how many
// commands of one step or turn before "N earlier".
const CH_FILES = 20, CH_LINES = 30, CH_CMDS = 30;
// Each list that was asked for whole, by key (a run's id, or a step's or turn's group).
const chAll = new Set();

// Draws Changes in box for on ({cid, v, run, pick}: page/workspace_panel.js), again only when what it shows
// changed; a file whose lines are the same keeps its element, and what is open in it.
function chChanges(box, on){
  const run = on.run, rv = run && run.v, dv = run && run.dv, change = dv && dv.change, files = (change && change.files) || [];
  const mine = wsActions(on.v).filter(a => a.diff && a.state === 'done').reverse();
  const touched = rv && dv ? erTouched(run) : new Map();
  const who = f => [...new Set([...(touched.get(f.path) || []), ...(touched.get(f.old_path) || [])])].map(n => chStep(rv, n));
  const all = run && chAll.has(run.rid), sig = JSON.stringify([run && run.rid, !!dv, rv && rv.state, files.map(f => [f.path, f.added, f.removed, who(f)]), change && [change.why, change.source], mine.map(a => a.id), on.pick, all]);
  // (The lines can change while their number stays: the change is another object once it is read again.)
  if (box.chSig === sig && box.chOf === change) return;
  box.chSig = sig; box.chOf = change;
  const kept = box.chKept || new Map(), keep = box.chKept = new Map();
  box.textContent = '';
  if (run) {
    const sec = el('section', 'ws-sec'); sec.dataset.part = 'run-changes';
    if (files.length) { const h = wsHead(T('Code change')), s = el('span', 'ch-sum'); s.append(plural(files.length, T('{n} file', {n: files.length}), T('{n} files', {n: files.length})) + ' ', el('span', 'add', '+' + change.added), ' ', el('span', 'del', '−' + change.removed)); h.append(s); sec.append(h); }
    sec.append(el('p', 'ws-facts', !dv ? T('Reading the run…') : files.length ? T('In the run’s own copy. Your repository changes only after you approve.')
      : ['running', 'starting', 'waiting', 'paused'].includes(rv.state) ? T('No code changed yet.') : T('The run changed no code.')));
    for (const f of all ? files : files.slice(0, CH_FILES)) {
      const key = run.rid + ':' + f.path, same = JSON.stringify([f, who(f)]), old = kept.get(key);
      const e = old && old.same === same ? old.e : erDiffFile(f, {fold: CH_LINES, by: who(f).join(', ')});
      keep.set(key, {same, e}); sec.append(e);
    }
    if (!all && files.length > CH_FILES) { const n = files.length - CH_FILES, b = el('button', 'link small', plural(n, T('{n} more file', {n}), T('{n} more files', {n}))); b.type = 'button'; b.style.justifySelf = 'start'; b.dataset.part = 'changes-more';
      b.onclick = () => { chAll.add(run.rid); box.chSig = ''; chChanges(box, on); }; sec.append(b); }
    if (change && change.truncated) sec.append(el('p', 'ws-facts', T('The change is longer than Haskap shows here; the rest is in the run’s patch.')));
    box.append(sec);
  }
  if (on.cid && (mine.length || !run)) {
    const sec = el('section', 'ws-sec'); sec.dataset.part = 'own-changes';
    if (run) sec.append(wsHead(T('Haskap’s notes'), mine.length));
    sec.append(el('p', 'ws-facts', mine.length ? T('What Haskap wrote, changed and deleted in its workspace, newest first. Your own files and repository are changed only by a run, after you approve.') : T('Nothing changed yet.')));
    for (const a of mine) sec.append(chChange(on.cid, a, on.pick));
    box.append(sec);
  }
}

// Returns: step node of run view rv as it is named beside what it did ("Claude Code · Home page").
function chStep(rv, node){
  const s = (rv.stages || []).find(x => x.id === node); if (!s) return crStepName(rv, node);
  const label = crStageFor(rv, s); return crStageName(rv, s) + (label ? ' · ' + label : '');
}

// A change of Haskap's in its workspace (action a of conversation cid; pick: the one asked for): what it did and
// when, and its diff.
function chChange(cid, a, pick){
  const box = el('div', 'ws-change'); box.dataset.part = 'ws-change'; box.dataset.action = a.id;
  if (pick === a.id) box.dataset.picked = 'true';
  // (Its kind's words once done, with no target: page/new_planner.js NP_TL_WORDS.)
  const w = (NP_TL_WORDS[a.kind] || [])[4] || T('Changed');
  const at = new Date(Number(a.t1 || a.t0 || 0) * 1000).toLocaleTimeString(viewerLocale(), {hour: 'numeric', minute: '2-digit'});
  box.append(el('span', 'ws-change-when', T('{action} by {name} at {time}', {action: w, name: a.name || 'Haskap', time: at})));
  const d = npTlDiff(cid, a); if (d) box.append(d);
  return box;
}

// Draws Terminal in box for on ({cid, v, run, pick}), again only when what it shows changed.
function chTerminal(box, on){
  const rv = on.run && on.run.v, groups = [];
  // (A step whose commands Haskap checked lists those; any other the programs it started.)
  if (rv) for (const g of paRounds(on.run).steps) {
    const checked = g.rows.filter(r => r.kind === 'command'), rows = checked.length ? checked : g.rows.filter(r => r.kind === 'tool' && r.command);
    if (rows.length) groups.push({...g, rows});
  }
  for (const t of (on.v.activity || {}).turns || []) { const rows = (t.actions || []).filter(a => a.kind === 'run'); if (rows.length) groups.push({key: 'turn:' + (t.id || t.t0), turn: t, at: Number(rows[0].t0 || t.t0 || 0), rows}); }
  groups.sort((a, b) => a.at - b.at);
  const out = (rv && rv.output) || '', sig = JSON.stringify([on.run && on.run.rid, groups.map(g => [g.key, g.state, g.turn ? g.rows : g.rows.length]), out, on.pick, [...chAll]]);
  if (box.chSig === sig) return;
  box.chSig = sig; box.textContent = '';
  box.append(el('p', 'ws-facts', !groups.length && !out ? T('No command yet.') : groups.some(g => g.node) ? T('Every command runs in a sandbox, after Haskap’s safety check. A run’s commands are listed without what they printed.')
    : groups.length ? T('Every command Haskap ran here: confined, no network, writing only the workspace, after the safety check.') : T('What the run printed before it ended.')));
  for (const g of groups) {
    const sec = el('section', 'ch-group'), h = el('h3', 'ws-h ch-head'), t = el('time', null, paTime(g.at)); sec.dataset.part = 'terminal-group'; sec.dataset.group = g.key;
    const name = g.turn ? g.turn.name || 'Haskap' : g.name;
    h.append(g.turn ? npHereMark({id: g.turn.who || 'haskap', name}, on.v) : window.HaskapStatus.icon(g.state), el('b', null, name)); if (g.label) h.append(el('span', null, g.label));
    h.append(t); sec.append(h);
    const left = chAll.has(g.key) ? 0 : Math.max(0, g.rows.length - CH_CMDS);
    if (left) { const b = el('button', 'link small', T('{n} earlier', {n: left})); b.type = 'button'; b.style.justifySelf = 'start'; b.dataset.part = 'terminal-more'; b.onclick = () => { chAll.add(g.key); chTerminal(box, on); }; sec.append(b); }
    for (const r of g.rows.slice(left)) sec.append(g.turn ? chTurnCommand(on, r) : chRunCommand(r));
    box.append(sec);
  }
  if (out) { const sec = el('section', 'ch-group'); sec.dataset.part = 'entry-run-output'; sec.append(wsHead(T('What it printed')), el('pre', 'er-output', out)); box.append(sec); }
}

// A command of the chat's (action a of on's conversation) with its output, or that it was refused and why.
function chTurnCommand(on, a){
  const box = el('div', 'ch-cmd'); box.dataset.action = a.id; if (on.pick === a.id) box.dataset.picked = 'true';
  if (a.state === 'refused') { box.dataset.part = 'ws-refused'; box.append(chCommand(a.target, a.why)); } else box.append(npTerm(on.cid, a));
  return box;
}
// A command of a run's step (signal r): that it ran, or that it was refused and why.
function chRunCommand(r){
  const box = el('div', 'ch-cmd'); box.dataset.part = 'run-command'; if (r.allowed === false) box.dataset.refused = '1';
  box.append(chCommand(r.command, r.allowed === false ? r.reason || T('Haskap’s controls said no.') : '')); return box;
}
// A command's box (command: its line; why: why it was refused, '' when it ran), drawn as page/new_planner.js npTerm.
function chCommand(command, why){
  const t = el('div', 'np-term'), head = el('div', 'np-term-head'); head.append(el('span', 'np-term-cmd', '$ ' + (command || '')));
  if (why) { const x = el('span', 'np-exit', T('Refused')); x.dataset.ok = 'false'; head.append(x); }
  t.append(head); if (why) t.append(el('p', 'ch-why', sentence(why))); return t;
}
