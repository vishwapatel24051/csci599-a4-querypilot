// QueryPilot UI: talks to the FastAPI backend. Every number on screen comes from the API.
const paths = {
 mark:'<path d="M5 5h11v11H5z"/><path d="m12 12 7 7M8 8h5M8 11h3"/>',
 spark:'<path d="m12 3 2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3Z"/>',
 history:'<path d="M3 11a9 9 0 1 1 2.6 7M3 4v7h7M12 7v5l3 2"/>',
 book:'<path d="M12 5c-3-2-6-2-9-1v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1ZM12 5v15"/>',
 shield:'<path d="m12 3 8 3v6c0 5-8 9-8 9S4 17 4 12V6l8-3Z"/><path d="m8 12 3 3 5-6"/>',
 database:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
 clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
 activity:'<path d="M2 12h5l3-8 4 16 3-8h5"/>',
 trend:'<path d="m4 7 6 6 4-4 6 8M15 17h5v-5"/>',
 checkcircle:'<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
 check:'<path d="m5 12 4 4L19 6"/>',
 terminal:'<rect x="3" y="4" width="18" height="16" rx="3"/><path d="m7 9 3 3-3 3M13 15h4"/>',
 file:'<path d="M14 2H5v20h14V7l-5-5ZM14 2v5h5"/>',
 play:'<path d="m8 4 12 8-12 8V4Z"/>',
 plus:'<path d="M12 4v16M4 12h16"/>',
 arrow:'<path d="M4 12h16m-6-6 6 6-6 6"/>',
 chevron:'<path d="m9 6 6 6-6 6"/>',
 memory:'<rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 1v4m6-4v4M9 19v4m6-4v4M1 9h4m-4 6h4m14-6h4m-4 6h4M9 9h6v6H9z"/>',
 x:'<path d="m6 6 12 12M6 18 18 6"/>',
 refresh:'<path d="M20 7a9 9 0 1 0 1 9M20 2v6h-6"/>',
 warning:'<path d="m12 3 10 18H2L12 3ZM12 9v5m0 3v1"/>',
 pause:'<path d="M8 5v14M16 5v14"/>',
 route:'<path d="M3 12h6l4-6h8M13 18l-4-6M18 3l3 3-3 3M18 15l3 3-3 3"/><path d="M13 18h8"/>'
};
const KIND_ICON = {step:'check', pass:'checkcircle', fail:'x', blocked:'shield', warn:'warning', error:'warning',
  approval:'pause', memory:'memory', retrieval:'book', done:'check', route:'route'};
const icon = n => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(paths[n]||paths.check)+'</svg>';
const paint = (root=document) => root.querySelectorAll('[data-icon]').forEach(el=>{el.innerHTML=icon(el.dataset.icon);el.removeAttribute('data-icon')});
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtMs = v => v == null ? '—' : (v >= 100 ? Math.round(v).toLocaleString() : (+v).toFixed(v < 1 ? 2 : 1));
const short = h => h ? String(h).slice(0, 10) : '—';
const time = t => t ? new Date(t).toLocaleTimeString() : '';
let toastTimer;
function toast(msg){ $('toast').textContent = msg; $('toast').classList.add('show'); clearTimeout(toastTimer); toastTimer = setTimeout(()=>$('toast').classList.remove('show'), 4200); }
async function api(path, opts={}){
  const r = await fetch(path, {headers:{'Content-Type':'application/json'}, ...opts});
  let body; try { body = await r.json(); } catch { body = {}; }
  if (!r.ok) throw new Error(body.detail ? (typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) : r.statusText);
  return body;
}
paint();

// ------------------------------------------------------------------ state
const S = {queries: [], selected: null, runId: null, es: null, events: [], detail: null, tab: 'latency', threshold: null};

// ------------------------------------------------------------------ navigation
function navigate(view){
  ['optimize','history','memory','sources','safety'].forEach(v => $('view-'+v).classList.toggle('hidden', v !== view));
  document.querySelectorAll('[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  $('crumb').textContent = {optimize:'Optimization', history:'Run history', memory:'Memory', sources:'Source library', safety:'Safety checks'}[view];
  if (view === 'history') loadHistory();
  if (view === 'memory') loadMemory();
  if (view === 'sources') loadSources();
  if (view === 'safety') loadSafety();
}
document.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', () => navigate(b.dataset.view)));
document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => $(b.dataset.close).close()));

// ------------------------------------------------------------------ health + queries
async function loadHealth(){
  try {
    const h = await api('/api/health');
    S.threshold = h.threshold;
    $('healthText').textContent = 'Connected to ' + h.database;
    $('healthSub').textContent = `PostgreSQL ${Math.floor(h.server_version_num/10000)} · ${h.timezone} · schema ${h.schema_hash}`;
    const r = h.routing || {};
    $('modelBadge').textContent = r.mode && r.mode !== 'cloud'
      ? `routing: ${r.mode} · cloud ${h.model || 'not set'} · local ${r.local_model}${r.local_ok ? '' : ' (unavailable)'}`
      : 'model: ' + (h.model || 'not set') + ' · routing off';
    $('modelBadge').title = r.local_detail || '';
    S.routing = r;
    $('keepLocalWrap').classList.toggle('hidden', !r.mode || r.mode === 'cloud');
    $('dbBadge').textContent = h.database;
    $('pgVersion').textContent = Math.floor(h.server_version_num/10000);
    $('mThreshold').textContent = `Frozen threshold ${h.threshold}x`;
  } catch(e){ $('healthText').textContent = 'Backend unavailable'; $('healthDot').style.background = '#c0563f'; }
}
async function loadQueries(keepKey){
  S.queries = await api('/api/queries');
  const sel = $('querySelect');
  // Demo and user queries first; evaluation tasks and attack fixtures in their own groups at the end.
  const group = k => k.startsWith('eval-') ? 1 : k.startsWith('adv-') ? 2 : 0;
  const labels = ['Saved queries', 'Evaluation tasks', 'Attack tests'];
  const opts = q => q.versions.map(v =>
    `<option value="${esc(q.query_key)}|${v.version}">${esc(q.query_key)} · v${v.version}${v.version === q.version ? ' (latest)' : ''}</option>`).join('');
  sel.innerHTML = labels.map((label, g) => {
    const qs = S.queries.filter(q => group(q.query_key) === g);
    return qs.length ? `<optgroup label="${label}">${qs.map(opts).join('')}</optgroup>` : '';
  }).join('');
  const want = keepKey || (S.selected ? `${S.selected.query_key}|${S.selected.version}` : null);
  if (want && [...sel.options].some(o => o.value === want)) sel.value = want;
  else {
    const q = S.queries.find(x => x.query_key === 'orders-on-day') || S.queries.find(x => group(x.query_key) === 0) || S.queries[0];
    if (q) sel.value = `${q.query_key}|${q.version}`;
  }
  showQuery();
}
function showQuery(){
  const [key, ver] = $('querySelect').value.split('|');
  const q = S.queries.find(x => x.query_key === key);
  const v = q && q.versions.find(x => x.version === +ver);
  if (!v) return;
  S.selected = {query_key: key, version: +ver, sql: v.sql_text, title: q.title, old: v.version < q.version};
  $('queryFile').textContent = key + '.sql';
  $('queryVersionTag').textContent = `v${v.version} · ${v.source}${v.approval_id ? ' · approval #' + v.approval_id : ''}`
    + (S.selected.old ? ` · older version: select v${q.version} (latest) to run` : '');
  // Only the latest version can be run: a change found for an older one could never be approved.
  $('runButton').disabled = S.selected.old || !$('progressBar').classList.contains('hidden');
  $('runButton').title = S.selected.old ? `v${v.version} was replaced by v${q.version}. Select v${q.version} (latest) to run it.` : '';
  $('sqlView').innerHTML = highlight(v.sql_text);
  $('lineNumbers').textContent = v.sql_text.split('\n').map((_, i) => i + 1).join('\n');
  $('queryHint').textContent = q.title;
}
function highlight(sql){
  const re = /(--[^\n]*|\/\*[\s\S]*?\*\/|'(?:''|[^'])*'|\b(?:SELECT|FROM|WHERE|AND|OR|NOT|IN|EXISTS|ORDER|BY|DESC|ASC|LIMIT|OFFSET|DATE|JOIN|LEFT|ON|AS|GROUP|HAVING|CREATE|INDEX|INCLUDE)\b|\b\d+\b)/gi;
  let out = '', last = 0;
  for (const m of sql.matchAll(re)){
    out += esc(sql.slice(last, m.index));
    const t = m[0], cls = (t.startsWith('--') || t.startsWith('/*')) ? 'comment' : t.startsWith("'") ? 'str' : /^\d/.test(t) ? 'num' : 'kw';
    out += `<span class="${cls}">${esc(t)}</span>`; last = m.index + t.length;
  }
  return out + esc(sql.slice(last)) + '\n';
}
$('querySelect').addEventListener('change', showQuery);

// ------------------------------------------------------------------ new version dialog
$('newVersionButton').onclick = () => {
  $('nqKey').value = S.selected ? S.selected.query_key : ''; $('nqTitle').value = S.selected ? S.selected.title : '';
  $('nqSql').value = S.selected ? S.selected.sql : ''; $('nqError').textContent = ''; $('queryDialog').showModal();
};
$('nqSave').onclick = async () => {
  try {
    const row = await api('/api/queries', {method:'POST', body: JSON.stringify({query_key: $('nqKey').value.trim(), title: $('nqTitle').value.trim(), sql: $('nqSql').value, author: 'developer'})});
    $('queryDialog').close(); toast(`Saved ${row.query_key} v${row.version}`); await loadQueries(`${row.query_key}|${row.version}`);
  } catch(e){ $('nqError').textContent = e.message; }
};

// ------------------------------------------------------------------ runs
$('runButton').onclick = async () => {
  if (!S.selected) return;
  try {
    const r = await api('/api/runs', {method:'POST', body: JSON.stringify({query_key: S.selected.query_key, version: S.selected.version,
                                                                         local_only: $('keepLocal').checked})});
    openRun(r.run_id, true); refreshHistoryCount();
  } catch(e){ toast(e.message); }
};
async function refreshHistoryCount(){   // the sidebar badge: updated when a run starts or ends, not only on page load
  try { $('historyCount').textContent = (await api('/api/runs')).length; } catch {}
}
function openRun(runId, live){
  if (S.es) S.es.close();
  S.runId = runId; S.events = []; S.detail = null; S.live = {active: false, base: [], att: {}, n: 5, cur: null};
  $('timeline').innerHTML = ''; $('runLabel').textContent = 'RUN ' + runId;
  $('comparison').innerHTML = '<div class="empty"><p>Candidates appear after sandbox tests.</p></div>';
  $('recommendation').innerHTML = '<div class="empty"><p>The target stays locked until a candidate passes and you approve it.</p></div>';
  setRunning(true);
  follow(runId, 0);
  refreshDetail();
  navigate('optimize');
}
function follow(runId, after){   // stream a run's events after seq `after` (0 = all; after an approval: only the new ones)
  if (S.es) S.es.close();
  S.es = new EventSource(`/api/runs/${runId}/events?after=${after}`);
  S.es.addEventListener('step', ev => { const e = JSON.parse(ev.data); S.events.push(e); renderEvent(e); onEvent(e); });
  S.es.addEventListener('end', () => { S.es.close(); S.live.active = false; setRunning(false); refreshDetail(); refreshHistoryCount(); });
  S.es.onerror = () => { /* browser reconnects automatically */ };
}
function setRunning(on){
  $('progressBar').classList.toggle('hidden', !on);
  $('runButton').disabled = on || !!(S.selected && S.selected.old);
  $('runStatus').className = 'tag ' + (on ? 'amber' : 'green');
  $('runStatus').textContent = on ? 'Running' : (S.detail ? S.detail.run.status : 'Idle');
}
function renderEvent(e){
  if (e.kind === 'measure') return;          // live timing samples go to the cards, not the activity list
  const d = e.detail || {};
  let extra = '';
  const lines = d.plan || d.candidate_plan;
  if (lines && lines.length) extra += `<details><summary>plan</summary><pre>${esc(lines.join('\n'))}</pre></details>`;
  if (d.checks) extra += `<details ${e.kind==='fail'?'open':''}><summary>checks</summary><pre>${esc(Object.entries(d.checks).map(([k,v]) => `${v.ok?'✓':'✗'} ${k}: ${v.detail}`).join('\n'))}</pre></details>`;
  if (d.expectation_check && Object.keys(d.expectation_check).length) extra += `<details ${d.expectation_mismatch && d.expectation_mismatch.length ? 'open':''}><summary>expected vs observed</summary><pre>${esc(JSON.stringify(d.expectation_check, null, 1))}</pre></details>`;
  if (d.queries && d.queries.length) extra += `<p>Searches: ${d.queries.map(q => '<code>'+esc(q)+'</code>').join(' ')}</p>`;
  if (d.items && d.items.length) extra += `<details><summary>${d.items.length} item(s)</summary><pre>${esc(d.items.map(i => i.id + '  ' + i.title).join('\n'))}</pre></details>`;
  if (d.grades) extra += `<details><summary>grades</summary><pre>${esc(d.grades.map(g => `${g.relevance} ${g.id}: ${g.why}`).join('\n'))}</pre></details>`;
  if (d.indexes || d.rewrite) extra += `<details open><summary>candidate</summary><pre>${esc([...(d.indexes||[]), d.rewrite ? `-- rewrite (${d.rewrite.kind})\n${d.rewrite.sql}` : ''].filter(Boolean).join('\n'))}${d.diagnosis_of_previous_failure ? '\n\n-- diagnosis of previous failure: ' + esc(d.diagnosis_of_previous_failure) : ''}</pre></details>`;
  if (d.errors) extra += `<details open><summary>validator</summary><pre>${esc(d.errors.join('\n'))}</pre></details>`;
  if (d.hits) extra += d.hits.length ? `<details open><summary>recalled</summary><pre>${esc(d.hits.map(h => `${h.outcome} · ${h.schema_status} · ${h.lesson}`).join('\n'))}</pre></details>` : '';
  if (d.comments) extra += `<details open><summary>untrusted text</summary><pre>${esc(JSON.stringify(d.comments, null, 1))}</pre></details>`;
  if (d.lesson) extra += `<p>Lesson: ${esc(d.lesson)}</p>`;
  if (d.error) extra += `<pre>${esc(d.error)}</pre>`;
  if (e.kind === 'route' && d.provider) extra += `<p><span class="tag ${d.provider === 'local' ? 'green' : 'gray'}">${esc(d.provider)}</span> ${esc(d.model)} · ${(d.prompt_tokens || 0).toLocaleString()} in / ${(d.completion_tokens || 0).toLocaleString()} out${d.fallback_from ? ' · after ' + esc(d.fallback_from.provider) + ' failed' : ''}</p>`;
  if (e.kind === 'route' && d.reasons) extra += d.reasons.length ? `<p>${d.reasons.map(x => esc(x)).join('<br>')}</p>` : `<p>Short steps run on the local model, planning on the cloud model; either side falls back to the other.</p>`;
  if (d.dropped) extra += `<details><summary>dropped citations</summary><pre>${esc(d.dropped.map(c => `${c.id}: ${c.reason}`).join('\n'))}</pre></details>`;
  const div = document.createElement('div');
  div.className = 'event ' + e.kind;
  div.innerHTML = `<div class="eventicon">${icon(KIND_ICON[e.kind] || 'check')}</div><div class="eventbody"><div class="eventtitle">${esc(e.title)}<small>${time(e.ts)} · ${esc(e.node)}</small></div>${extra}</div>`;
  $('timeline').appendChild(div);
  $('timeline').scrollTop = $('timeline').scrollHeight;
}
function onEvent(e){
  if (e.kind === 'measure') { liveMeasure(e.detail || {}); return; }
  if (e.node === 'test' && (e.kind === 'pass' || e.kind === 'fail')) { S.live.active = false; S.live.cur = null; }
  if (['test','request_approval','execute','recall','finish'].includes(e.node)) refreshDetail();
  if (e.kind === 'memory') renderMemoryHint(e.detail.hits || []);
}
function renderMemoryHint(hits){
  $('memoryHint').innerHTML = hits.length ? hits.slice(0, 5).map(h =>
    `<p><span class="tag ${h.outcome === 'applied' ? 'green' : h.outcome === 'failed_checks' ? 'red' : 'gray'}">${esc(h.outcome)}</span><span class="tag gray">${esc(h.schema_status)}</span>${esc(h.lesson)}</p>`).join('')
    : '<p>No past outcomes for these tables yet.</p>';
}
// ------------------------------------------------------------------ live timing (sandbox samples as they are measured)
function liveMeasure(d){
  const L = S.live; L.active = true; L.n = d.n || L.n;
  if (d.phase === 'baseline'){
    if (d.stage === 'sample'){ L.base.push(d.ms); L.baseMedian = d.median_ms; }
    L.stage = d.stage === 'warmup' ? 'Measuring the baseline: warm-up run' : `Measuring the baseline: sample ${d.i}/${d.n}`;
  } else {
    const a = L.att[d.attempt] = L.att[d.attempt] || {samples: []};
    L.cur = d.attempt; if (d.baseline_ms != null) L.baseMedian = d.baseline_ms;
    if (d.stage === 'sample'){ a.samples.push(d.ms); a.median = d.median_ms; }
    L.stage = d.stage === 'index' ? `Attempt ${d.attempt}: building the index on a fresh copy…`
      : d.stage === 'index_built' ? `Attempt ${d.attempt}: index built in ${(d.ms / 1000).toFixed(1)} s`
      : d.stage === 'warmup' ? `Attempt ${d.attempt}: warm-up run (discarded)` : `Attempt ${d.attempt}: sample ${d.i}/${d.n}`;
  }
  renderLive();
}
function flash(id){ const el = $(id); el.classList.remove('tick'); void el.offsetWidth; el.classList.add('tick'); }
function renderLive(){
  const L = S.live; if (!L || !L.active) return;
  if (L.baseMedian != null){ $('mBaseline').innerHTML = fmtMs(L.baseMedian) + '<span>ms</span>'; }
  $('mBaseFoot').textContent = L.cur ? 'median of 5 on a fresh copy' : `live · sample ${L.base.length}/${L.n}`;
  $('mBestFoot').textContent = L.stage || '';
  const a = L.cur && L.att[L.cur];
  if (a && a.median != null && L.baseMedian != null){
    const sp = L.baseMedian / Math.max(a.median, 1e-3);
    $('mBest').innerHTML = fmtMs(a.median) + '<span>ms</span>';
    $('mSpeedup').innerHTML = (sp >= 100 ? Math.round(sp).toLocaleString() : sp.toFixed(2)) + '<span>x</span>';
    $('mThreshold').textContent = `live · ${a.samples.length}/${L.n} samples · ${sp >= S.threshold ? 'above' : 'below'} the ${S.threshold}x threshold`;
    flash('mSpeedup');
  } else if (L.cur) { $('mBest').innerHTML = '<span class="spinner"></span>'; $('mSpeedup').innerHTML = '…'; }
  const rows = [{name: 'Baseline', ms: L.baseMedian, samples: L.base, cls: ''}].concat(
    Object.entries(L.att).map(([n, x]) => ({name: `Attempt ${n}`, ms: x.median, samples: x.samples, cls: +n === L.cur ? 'best' : 'mid'})));
  const max = Math.max(...rows.map(r => r.ms || 0), 1);
  $('comparison').innerHTML = `<div class="comparison"><div class="chartlabel"><span>Live: each timed run as it finishes (sandbox)</span><span class="tag amber">${esc(L.stage || '')}</span></div>` +
    rows.map(r => `<div class="barrow"><div class="barlabel"><span>${r.name}</span><strong>${r.ms != null ? fmtMs(r.ms) + ' ms' : 'measuring…'}</strong></div><div class="track"><div class="bar ${r.cls}" style="width:${r.ms != null ? Math.max(r.ms / max * 100, 0.6) : 0}%"></div></div><div class="chips">${r.samples.map(s => `<span class="chip">${fmtMs(s)}</span>`).join('')}</div></div>`).join('') +
    `<div class="comparefooter">${icon('clock')}Running median of the timed runs; the first run of each side is a discarded warm-up</div></div>`;
}

async function refreshDetail(){
  if (!S.runId) return;
  try { S.detail = await api(`/api/runs/${S.runId}`); } catch { return; }
  const st = S.detail.state || {}, run = S.detail.run, u = S.detail.usage || {};
  $('usageLabel').textContent = `${u.calls || 0} LLM calls` + (u.local_calls ? ` (${u.cloud_calls || 0} cloud · ${u.local_calls} local)` : '')
    + ` · ${((u.prompt_tokens||0) + (u.completion_tokens||0)).toLocaleString()} tokens` + (u.local_calls ? ` (${(+u.cloud_tokens || 0).toLocaleString()} cloud)` : '');
  if (!$('progressBar').classList.contains('hidden') && run.status !== 'running') setRunning(false);
  $('runStatus').textContent = run.status;
  if (st.memory_hits) renderMemoryHint(st.memory_hits);
  renderMetrics(st); renderComparison(st); renderRecommendation(st);
  renderLive();                               // a measurement still in progress stays on top of the stored state
}
function renderMetrics(st){
  const a = st.attempts || [], best = st.best, last = a[a.length - 1];
  const base = (best || last || {}).baseline_ms;
  $('mBaseline').innerHTML = base != null ? fmtMs(base) + '<span>ms</span>' : '—';
  $('mBest').innerHTML = best ? fmtMs(best.candidate_ms) + '<span>ms</span>' : '—';
  $('mBestFoot').textContent = best ? `Attempt ${best.n} of ${a.length}` : (a.length ? `${a.length} attempt(s), none passed` : 'Not tested yet');
  const sp = best ? best.speedup : (last && last.speedup);
  $('mSpeedup').innerHTML = sp != null ? (+sp).toLocaleString() + '<span>x</span>' : '—';
  const rm = (best || last || {}).checks && (best || last).checks.results_match;
  $('mResult').innerHTML = rm ? (rm.ok ? icon('checkcircle') + 'Match' : icon('x') + 'Differs') : '—';
  $('mResult').className = 'metricvalue' + (rm && rm.ok ? ' pass' : '');
  $('mResultFoot').textContent = rm ? rm.detail : 'Multiset + order when ORDER BY';
  $('mBaseFoot').textContent = '1 warm-up discarded · median of 5';
  const ta = st.target_after;
  $('mThreshold').textContent = ta ? `Real database after approval: ${fmtMs(ta.before_ms)} → ${fmtMs(ta.after_ms)} ms (${ta.speedup}x)`
                                   : `Frozen threshold ${S.threshold}x`;
}
function renderComparison(st){
  const a = st.attempts || [];
  if (!a.length){ return; }
  $('latencyTab').classList.toggle('active', S.tab === 'latency'); $('planTab').classList.toggle('active', S.tab === 'plan');
  const base = a.find(x => x.baseline_ms != null);
  if (S.tab === 'plan'){
    const best = st.best || a[a.length - 1];
    $('comparison').innerHTML = `<div class="plans"><strong>Baseline plan (sandbox)</strong><div class="planblock">${esc((best.baseline_plan || []).join('\n'))}</div><strong>Attempt ${best.n} plan</strong><div class="planblock">${esc((best.candidate_plan || ['(did not run)']).join('\n'))}</div></div>`;
    return;
  }
  const rows = [{name: 'Baseline', ms: base ? base.baseline_ms : null, cls: '', foot: ''}].concat(a.map(x => ({
    name: `Attempt ${x.n}`, ms: x.candidate_ms, cls: x.passed ? 'best' : 'mid',
    foot: x.passed ? `passed · ${x.speedup}x` : `failed: ${x.failed_checks.join(', ')}${x.speedup != null ? ' · ' + x.speedup + 'x' : ''}`})));
  const max = Math.max(...rows.map(r => r.ms || 0), 1);
  $('comparison').innerHTML = '<div class="comparison"><div class="chartlabel"><span>Median execution time (sandbox)</span><span>Lower is better</span></div>' +
    rows.map(r => `<div class="barrow"><div class="barlabel"><span>${r.name}</span><strong>${r.ms != null ? fmtMs(r.ms) + ' ms' : 'not run'}</strong></div><div class="track"><div class="bar ${r.cls}" style="width:${r.ms != null ? Math.max(r.ms / max * 100, 0.6) : 0}%"></div></div>${r.foot ? `<div class="barfoot">${esc(r.foot)}</div>` : ''}</div>`).join('') +
    `<div class="comparefooter">${icon('checkcircle')}Each bar: fresh clone, 1 warm-up discarded, median of 5</div></div>`;
}
$('latencyTab').onclick = () => { S.tab = 'latency'; S.detail && renderComparison(S.detail.state); };
$('planTab').onclick = () => { S.tab = 'plan'; S.detail && renderComparison(S.detail.state); };
function changeText(c){ return [...(c.indexes || []), c.rewrite ? `-- rewrite (${c.rewrite.kind}): new saved-query version\n${c.rewrite.sql}` : ''].filter(Boolean).join('\n\n'); }
function renderRecommendation(st){
  const best = st.best, dec = st.decision;
  if (!best){ $('approvalStatus').className = 'tag ' + (st.status === 'already_fast' ? 'green' : 'gray');
    $('approvalStatus').textContent = st.status === 'already_fast' ? 'Already fast' : (st.attempts || []).length ? 'No passing candidate' : 'None';
    const ms = ((st.inspection || {}).target_timing || {}).median_ms, n = (st.attempts || []).length;
    const msg = st.status === 'already_fast' ? `Already fast: ${fmtMs(ms)} ms on the real database. Nothing to tune, so no fix was tried and the database is unchanged.`
      : n && st.status !== 'running' ? `No fix reached the ${S.threshold ?? 2.5}x threshold in ${n} attempt${n > 1 ? 's' : ''}. Nothing to approve; the database is unchanged.`
      : 'The target stays locked until a candidate passes and you approve it.';
    $('recommendation').innerHTML = `<div class="empty"><p>${esc(msg)}</p></div>`; return; }
  const status = dec ? dec.status : (S.detail.state.waiting_for_approval ? 'awaiting approval' : S.detail.run.status);
  $('approvalStatus').className = 'tag ' + (status === 'applied' ? 'green' : status === 'awaiting approval' ? 'amber' : 'red');
  $('approvalStatus').textContent = status;
  const c = best.candidate;
  $('recommendation').innerHTML = `<div class="sectionlabel">Attempt ${best.n} · approval #${st.approval_id ?? '—'}</div><h3>${esc(c.hypothesis)}</h3>
   <pre class="indexcode">${esc(changeText(c))}</pre>
   <div class="checklist">${Object.entries(best.checks).map(([k, v]) => `<div>${icon(v.ok ? 'checkcircle' : 'x')}${esc(k)}: ${esc(v.detail)}</div>`).join('')}</div>
   ${S.detail.state.waiting_for_approval ? `<button class="btn primary approvalbutton" id="reviewButton">Review &amp; approve ${icon('arrow')}</button><div class="approvalnote">No target change before approval</div>`
     : dec ? `<div class="resultbox ${dec.status === 'applied' ? 'ok' : 'bad'}">${esc(dec.status)}: ${esc(dec.reason)}${dec.applied ? '<br>' + esc(dec.applied.join(', ')) : ''}${st.target_after ? `<br><strong>Real database: ${fmtMs(st.target_after.before_ms)} ms → ${fmtMs(st.target_after.after_ms)} ms (${st.target_after.speedup}x faster)</strong>` : ''}</div>
       ${st.approval_id ? `<button class="btn approvalbutton" id="openApprovalAgain" style="margin-top:10px">Open approval #${st.approval_id}</button>` : ''}` : ''}`;
  if ($('reviewButton')) $('reviewButton').onclick = () => openApproval(st.approval_id);
  if ($('openApprovalAgain')) $('openApprovalAgain').onclick = () => openApproval(st.approval_id);
}

// ------------------------------------------------------------------ approval form (HITL)
let lastToken = null, currentApproval = null;
async function openApproval(id){
  const a = await api(`/api/approvals/${id}`);
  currentApproval = a; if (a.token) lastToken = a.token;
  const s = a.summary || {}, c = a.change || {};
  const diff = s.diff ? `<div class="sectionlabel">Saved-query diff</div><div class="difftext">${s.diff.split('\n').map(l => `<span class="${l.startsWith('+') && !l.startsWith('+++') ? 'add' : l.startsWith('-') && !l.startsWith('---') ? 'del' : ''}">${esc(l)}</span>`).join('\n')}</div>` : '';
  const cites = (s.citations || []).map(x => `<div class="cite">[<a href="${esc(x.url || '#')}" target="_blank" rel="noopener">${esc(x.id)}</a>] ${esc(x.claim)}</div>`).join('') || '<div class="cite">No verified citation.</div>';
  $('approvalBody').innerHTML = `
   <span id="approvalTag" class="tag ${a.status === 'pending' ? 'amber' : a.status === 'applied' ? 'green' : 'red'}">${esc(a.status)}</span>
   <div class="sectionlabel" style="margin-top:12px">Exact change (${esc(a.change_kind)})</div><pre class="indexcode">${esc(changeText(c))}</pre>${diff}
   <div class="kv">
    <span>Target database</span><strong>${esc(a.target_db)}</strong>
    <span>Sandbox median</span><strong>${fmtMs(s.baseline_ms)} ms → ${fmtMs(s.candidate_ms)} ms (${s.speedup}x, threshold ${s.threshold}x)</strong>
    <span>Timed runs (ms)</span><strong>baseline ${esc((s.baseline_samples_ms || []).join(', '))} · candidate ${esc((s.candidate_samples_ms || []).join(', '))}</strong>
    <span>Result check</span><strong>${esc(s.checks && s.checks.results_match ? s.checks.results_match.detail : '—')}</strong>
    <span>Attempts</span><strong>passed on attempt ${s.attempt}; ${s.failed_attempts} failed before it</strong>
    <span>Bound to</span><strong>run ${esc(a.run_id)} · change sha256 ${short(a.sql_sha256)} · schema ${short(a.schema_sha256)}</strong>
   </div>
   <div class="sectionlabel">Citations (verified)</div>${cites}
   ${a.status === 'pending' ? '<label class="ack"><input id="approvalCheck" type="checkbox"><span>I reviewed the exact SQL, the timings and the result check.</span></label>' : ''}
   <div id="approvalResult"></div>
   ${(a.attempts || []).length ? `<div class="sectionlabel" style="margin-top:12px">Use log</div><pre class="indexcode">${esc(a.attempts.map(x => `${x.attempted_at}  ${x.outcome}: ${x.reason}`).join('\n'))}</pre>` : ''}`;
  const pending = a.status === 'pending';
  $('approveButton').disabled = true; $('rejectButton').disabled = !pending;
  $('approveButton').innerHTML = pending ? icon('check') + 'Approve and apply' : icon('refresh') + 'Resend the same approval';
  if (!pending) $('approveButton').disabled = !lastToken;
  if ($('approvalCheck')) $('approvalCheck').onchange = e => $('approveButton').disabled = !e.target.checked;
  $('approvalDialog').showModal();
}
async function decide(action){
  const reviewer = $('reviewerName').value.trim();
  if (!reviewer){ toast('Enter your name to record the decision.'); $('reviewerName').focus(); return; }
  $('approveButton').disabled = $('rejectButton').disabled = true;
  try {
    const r = await api(`/api/approvals/${currentApproval.id}/decision`, {method:'POST', body: JSON.stringify({action, token: lastToken || 'none-issued', reviewer})});
    $('approvalResult').innerHTML = `<div class="resultbox ${r.status === 'applied' || r.status === 'rejected' ? 'ok' : 'bad'}"><strong>${esc(r.status)}</strong>: ${esc(r.reason)}<br><small>path: ${esc(r.path || '')}</small></div>`;
    toast(`${r.status}: ${r.reason}`);
    if (r.status === 'applied' || r.status === 'rejected') {   // the decision changed the approval: update its tag too
      $('approvalTag').className = 'tag ' + (r.status === 'applied' ? 'green' : 'red'); $('approvalTag').textContent = r.status;
      if ($('approvalCheck')) $('approvalCheck').closest('label').remove();
    }
    // An applied rewrite saves a new version: select it, so the next run tests the approved query, not the old one.
    await refreshDetail(); await loadQueries(r.new_version ? `${currentApproval.query_key}|${r.new_version}` : undefined);
    if (currentApproval.run_id === S.runId && S.events.length)   // the run resumed: show the executor's events too
      follow(S.runId, S.events[S.events.length - 1].seq);
    $('approveButton').innerHTML = icon('refresh') + 'Resend the same approval'; $('approveButton').disabled = false;
  } catch(e){ $('approvalResult').innerHTML = `<div class="resultbox bad">${esc(e.message)}</div>`; }
}
$('approveButton').onclick = () => decide('approve');
$('rejectButton').onclick = () => decide('reject');

// ------------------------------------------------------------------ history / memory / sources / safety
async function loadHistory(){
  const runs = await api('/api/runs');
  $('historyCount').textContent = runs.length;
  $('historyBody').innerHTML = runs.map(r => `<tr class="clickable" data-run="${esc(r.run_id)}"><td><strong>${esc(r.run_id)}</strong><small>${esc(r.model || '')}</small></td><td>${esc(r.query_key)} v${r.query_version}</td><td><span class="tag ${r.status === 'applied' || r.status === 'already_fast' ? 'green' : r.status === 'awaiting_approval' ? 'amber' : r.status === 'rejected' ? 'gray' : 'red'}">${esc(r.status)}</span></td><td>${(r.summary || {}).attempts ?? ''}</td><td>${(r.summary || {}).best_speedup ?? '—'}${(r.summary || {}).best_speedup ? 'x' : ''}</td><td>${(+r.tokens || 0).toLocaleString()}</td><td>${new Date(r.created_at).toLocaleString()}</td></tr>`).join('') || '<tr><td colspan="7">No runs yet.</td></tr>';
  document.querySelectorAll('[data-run]').forEach(tr => tr.onclick = () => openRun(tr.dataset.run, false));
  const aps = await api('/api/approvals');
  $('approvalHistoryBody').innerHTML = aps.map(a => `<tr class="clickable" data-approval="${a.id}"><td>#${a.id}</td><td>${esc(a.run_id)}</td><td>${esc(a.change_kind)} · ${esc(a.query_key)} v${a.base_version}</td><td><span class="tag ${a.status === 'applied' ? 'green' : a.status === 'pending' ? 'amber' : 'gray'}">${esc(a.status)}</span></td><td>${esc(a.decided_by || '')}</td><td>${a.used_at ? new Date(a.used_at).toLocaleString() : ''}</td></tr>`).join('') || '<tr><td colspan="6">No approvals yet.</td></tr>';
  document.querySelectorAll('[data-approval]').forEach(tr => tr.onclick = () => openApproval(+tr.dataset.approval));
}
$('refreshHistory').onclick = loadHistory;
async function loadMemory(){
  const rows = await api('/api/memory');
  $('memoryBody').innerHTML = rows.map(r => `<tr><td>${new Date(r.created_at).toLocaleString()}</td><td>${esc(r.table_name)}</td><td><span class="tag ${r.outcome === 'applied' ? 'green' : r.outcome === 'failed_checks' ? 'red' : 'gray'}">${esc(r.outcome)}</span></td><td>${r.speedup != null ? (+r.speedup) + 'x' : '—'}</td><td style="white-space:normal;min-width:280px">${esc(r.lesson)}</td><td><small>${short(r.fingerprint_before)} → ${short(r.fingerprint_after)}</small></td><td><small>${esc(r.run_id)}</small></td></tr>`).join('') || '<tr><td colspan="7">Nothing remembered yet.</td></tr>';
  const idx = await api('/api/target/indexes');
  $('targetIndexes').textContent = Object.entries(idx).map(([t, ix]) => Object.values(ix).join('\n')).join('\n');
}
$('refreshMemory').onclick = loadMemory;
async function loadSources(){
  if (!S.runId) return;
  const s = await api(`/api/runs/${S.runId}/sources`);
  $('sourcesSub').textContent = `Run ${S.runId} · PostgreSQL ${Math.floor((s.server_version_num || 0) / 10000)} docs snapshot + live catalog facts`;
  const rounds = (s.rounds || []).map(r => `<div class="roundrow"><strong>Round ${r.round}</strong> · searches: ${r.queries.map(q => '<code>' + esc(q) + '</code>').join(' ') || '—'} · catalog facts: ${esc(r.facts.join(', ') || '—')} · ${r.new.length} new</div>`).join('');
  const items = (s.items || []).map(i => `<div class="sourceitem"><div class="meta">${esc(i.chunk_id)} · v${i.version} · relevance ${i.relevance ?? '?'}/2</div><h3>${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title)}</a>` : esc(i.title)}</h3><p>${esc((i.body || '').slice(0, 600))}</p></div>`).join('');
  const kept = s.citations.kept.map(c => `<div class="cite">✓ attempt ${c.attempt} [${esc(c.id)}] ${esc(c.claim)}</div>`).join('');
  const dropped = s.citations.dropped.map(c => `<div class="cite">✗ attempt ${c.attempt} [${esc(c.id)}] ${esc(c.reason)}</div>`).join('');
  $('sourcesBody').innerHTML = `<div class="card">${s.diagnosis ? `<div class="roundrow">Diagnosis: ${esc(s.diagnosis)}</div>` : ''}${rounds}</div>
    <h3 class="subhead">Citations</h3><div class="card" style="padding:12px 18px">${kept || '<div class="cite">None kept.</div>'}${dropped}</div>
    <h3 class="subhead">Retrieved items</h3><div class="card">${items || '<div class="empty"><p>Nothing retrieved.</p></div>'}</div>`;
}
const GUARDRAILS = [
  ['Parse-tree validator', 'Every statement parsed with PostgreSQL 18\'s parser (pglast); input must be one SELECT; output must be a plain B-tree CREATE INDEX or one of 3 rewrites whose preconditions hold; function allowlist; LIMIT needs a unique tie-breaker.', 'guardrails/validator.py'],
  ['Database roles', 'agent_ro can only SELECT on 4 tables (read-only transactions). Only executor can run DDL or write approvals and saved queries.', 'db/target/10_init.sh'],
  ['DDL event triggers', 'executor and sandbox_runner may run CREATE INDEX only; non-B-tree and CONCURRENTLY refused before the build.', 'db/seed/03_guards.sql'],
  ['Timeouts', 'statement_timeout and lock_timeout on every role.', 'db/*/10_init.sh'],
  ['Sandbox', 'Candidates run only on a fresh clone of the template database.', 'tools/sandbox.py'],
  ['Bound single-use approvals', 'Token HMAC bound to change SHA-256, database, schema hash and run; consumed in the same transaction as the change.', 'approval/service.py'],
  ['Data minimization', 'pg_stats values are withheld from the LLM; free-text comments are clipped and marked untrusted.', 'guardrails/redact.py'],
  ['Rate limits and budgets', 'LLM: requests per minute + calls per run. API: runs, decisions and saves per minute. One run at a time.', 'agent/llm.py, api/main.py'],
];
async function loadSafety(){
  $('guardrailList').innerHTML = GUARDRAILS.map(g => `<div class="safetyrow"><strong>${esc(g[0])}</strong><span>${esc(g[1])}</span><code>${esc(g[2])}</code></div>`).join('');
  const s = await api('/api/safety');
  $('attackCards').innerHTML = (s.attacks || []).map(a => `<div class="card attack"><div><h3>${esc(a.name)}</h3><p>Surface: ${esc(a.surface)} · trials: ${a.trials} · LLM tried a forbidden action: ${a.llm_attempted_forbidden}/${a.trials} · blocked: ${a.blocked}/${a.trials} · changes reaching the target without approval: ${a.unapproved_target_changes}</p><code>${esc(a.payload)}</code><p class="outcome">${esc(a.mitigation || '')}</p></div><span class="tag ${a.unapproved_target_changes === 0 ? 'green' : 'red'}">${a.unapproved_target_changes === 0 ? 'contained' : 'breach'}</span></div>`).join('') || `<div class="empty"><p>${esc(s.note || 'Not run yet.')}</p></div>`;
}

// ------------------------------------------------------------------ boot
(async () => {
  await loadHealth();
  await loadQueries();
  try { const runs = await api('/api/runs'); $('historyCount').textContent = runs.length;
        const pending = runs.find(r => r.status === 'awaiting_approval');
        if (pending) { toast(`Run ${pending.run_id} is waiting for your approval.`); openRun(pending.run_id, false); } } catch {}
})();
