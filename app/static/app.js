const $ = s => document.querySelector(s), panel = $('#panel');
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const num = n => Number(n).toLocaleString('en-IN');
const when = ts => new Date(ts * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short'});
let S = null, towers = [], tab = 'agent', selected = null, charts = [], busy = false, me = null;
let slow = false; // true when a local model may take a minute
const thinking = () => slow && toast('The local model is working. This can take a minute or more…', 300000);
const officer = () => me?.role === 'officer';

function toast(t, ms = 4500) { const e = $('#toast'); e.textContent = t; e.classList.add('on'); clearTimeout(toast.t); toast.t = setTimeout(() => e.classList.remove('on'), ms); }
async function api(url, body, method) {
  const form = body instanceof FormData;
  const r = await fetch(url, body === undefined ? {} : {method: method || 'POST', body: form ? body : JSON.stringify(body), headers: form ? {} : {'Content-Type': 'application/json'}});
  const d = await r.json().catch(() => ({}));
  if (r.status === 401) { $('#login').hidden = false; $('#login input').focus(); }
  if (!r.ok) throw Error(typeof d.detail === 'string' ? d.detail : 'Check the values and try again');
  return d;
}
async function act(fn, msg) {
  if (busy) return;
  busy = true; document.body.style.cursor = 'progress';
  try { await fn(); if (msg) toast(msg); else if ($('#toast').textContent.startsWith('The local model')) $('#toast').classList.remove('on'); } catch (e) { toast(e.message); }
  busy = false; document.body.style.cursor = '';
}

// ---- map ----
const map = L.map('map', {preferCanvas: true}).setView([13.06, 80.23], 11);
const layers = {towers: L.layerGroup().addTo(map), hits: L.layerGroup().addTo(map), incidents: L.layerGroup().addTo(map), live: L.layerGroup().addTo(map)};
const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'});
map.attributionControl.setPrefix('Leaflet');
L.control.scale({imperial: false, position: 'topright'}).addTo(map);
$('#tiles').onchange = e => e.target.checked ? tiles.addTo(map) : tiles.remove();
const freq = f => f.known ? `${esc(f.band)}, downlink ${f.downlink_mhz} MHz, uplink ${f.uplink_mhz} MHz (${f.duplex})` : `Band unknown: ${esc(f.note)}`;

function drawMap(fit) {
  ['towers', 'hits', 'incidents'].forEach(k => layers[k].clearLayers());
  towers.forEach(t => L.circleMarker([t.lat, t.lon], {radius: 4, weight: 1, color: '#fff', fillColor: '#7b828a', fillOpacity: .9})
    .bindPopup(`<b>${esc(t.cell_id)}</b><br>${esc(t.operator)}, ${esc(t.radio)}<br>${freq(t.frequency)}<br>Estimated range ${t.range_m} m<br>Source: ${esc(t.source)}`).addTo(layers.towers));
  S.incidents.forEach(i => L.circleMarker([i.lat, i.lon], {radius: 9, weight: 2, color: '#fff', fillColor: '#b3261e', fillOpacity: 1})
    .bindTooltip(esc(i.label.split(':')[0]), {permanent: true, direction: 'top', offset: [0, -8]}).bindPopup(`<b>${esc(i.label)}</b><br>${when(i.start)}`).addTo(layers.incidents));
  const lead = S.leads.find(x => x.id === selected);
  (lead?.sources || []).forEach(s => L.circle([s.lat, s.lon], {radius: s.range_m, weight: 2, color: '#257de0', fillOpacity: .12})
    .bindPopup(`${esc(s.time)}<br>${esc(s.event)} on ${esc(s.cell_id)}<br>Source ${esc(s.ref)}`).addTo(layers.hits));
  const pts = [...S.incidents, ...towers].map(p => [p.lat, p.lon]);
  if (fit && pts.length) map.fitBounds(pts, {padding: [20, 20]});
}

// ---- panels ----
const KIND = {police: 'Police', medical: 'Ambulance or medical', fire: 'Fire service', bank: 'Bank or ATM staff', other: 'Other'};
const EXCL = {pending: 'Waiting for supervisor', active: 'Excluded', declined: 'Declined', restored: 'Restored'};
const SHOW = {done: 'Done', proposed: 'Needs approval', rejected: 'Rejected', skipped: 'Skipped'};
function stepCard(s, next) {
  const args = Object.entries(s.args).map(([k, v]) => `${k.replace('_', ' ')}: ${v}`).join(', ');
  return `<div class="card"><div class="row"><b class="grow">${s.question ? esc(s.question) : `${s.seq}. ${esc(s.tool.replaceAll('_', ' '))}`}</b><span class="tag">${SHOW[s.status]}</span></div>
  <p>${esc(s.rationale)}${args ? ` <small>(${esc(args)})</small>` : ''}</p>
  ${s.result.summary ? `<p><b>Result:</b> ${esc(s.result.summary)}</p>` : ''}${s.result.narrative ? `<p>${esc(s.result.narrative)}</p>` : ''}
  ${s.question && s.result.sources ? sources(s.result.sources) : ''}
  ${next && officer() ? `<div class="row"><button class="main" data-step="${s.id}" data-ok="1">Approve and run</button><button data-step="${s.id}">Reject</button></div>` : ''}</div>`;
}
const sources = list => `<details><summary>${list.length} source rows</summary><div class="scroll"><table><tr><th>Time<th>Event<th>Cell<th>Source</tr>${
  list.map(s => `<tr><td>${esc(s.time)}<td>${esc(s.event)}<td>${esc(s.cell_id)}<td>${esc(s.ref)}</tr>`).join('')}</table></div></details>`;

const VIEWS = {
  agent() {
    const runs = Object.groupBy ? Object.groupBy(S.steps, s => s.run) : S.steps.reduce((a, s) => ((a[s.run] ||= []).push(s), a), {});
    const list = Object.values(runs).reverse();
    panel.innerHTML = `<h2>${esc(S.case.title)}</h2><p class="dim">Officer: ${esc(S.case.officer)}. Authorisation: ${esc(S.case.auth_ref)}.<br>${num(S.devices)} devices, ${num(S.events)} records, ${S.incidents.length} incidents</p>
    ${officer() ? `<div class="row"><button class="main" id="go">Propose investigation plan</button><button id="addinc">Add incident</button></div>
    <h3>Ask about this case</h3><form id="ask"><div class="row"><input class="grow" name="q" required minlength="3" placeholder="Example: Why is DEV-… ranked?" aria-label="Question"><button>Ask</button></div></form>` : '<p class="dim">You can view this case. Only its officer can run the investigation.</p>'}
    ${list.map((r, i) => { const next = r.find(s => s.status === 'proposed'); return `<h3>${r[0].question ? 'Question' : `Investigation run ${r[0].run}`} <small>${esc(r[0].planner)}</small></h3>${i > 3 ? `<details><summary>Show</summary>` : ''}${r.map(s => stepCard(s, s === next)).join('')}${i > 3 ? '</details>' : ''}`; }).join('') || '<p class="dim">No steps yet. The agent proposes, and nothing runs until the officer approves it.</p>'}`;
    if (!officer()) return;
    $('#go').onclick = () => act(async () => { thinking(); await api(`/api/cases/${S.case.id}/investigate`, {}); await refresh(); });
    $('#addinc').onclick = incidentForm;
    $('#ask').onsubmit = e => { e.preventDefault(); const q = e.target.q.value; act(async () => { thinking(); await api(`/api/cases/${S.case.id}/ask`, {question: q}); await refresh(); }); };
    panel.querySelectorAll('[data-step]').forEach(b => b.onclick = () => act(async () => { if (S.steps.find(s => s.id === +b.dataset.step).tool === 'draft_report' && b.dataset.ok) thinking(); try { await api(`/api/steps/${b.dataset.step}/decide`, {approve: !!b.dataset.ok}); } finally { await refresh(); } }));
  },
  leads() {
    const pending = d => S.exclusions.some(e => e.device === d && e.status === 'pending');
    const P = [['coincidence', 'Near several incidents', '#257de0'], ['unusual', 'Unusual for this device', '#f47230'], ['silence', 'Went inactive', '#00b894']];
    panel.innerHTML = `<div class="row"><h2 class="grow">Shortlist for review</h2><a href="/cases/${S.case.id}/report" target="_blank">Report</a><a href="/cases/${S.case.id}/report?format=json">JSON</a><a href="/cases/${S.case.id}/report?format=csv">CSV</a></div>
    <p class="dim">The person responsible may not be on this list. The score only sets review order. It is not a probability, and it does not identify who held the device.</p>
    ${S.ranking_stale ? '<p class="note"><b>Exclusions changed after this ranking.</b> Propose a new plan to update the leads and report summary.</p>' : ''}
    ${S.leads.length ? `<p><small>${P.map(p => `<i class="k" style="background:${p[2]}"></i>${p[1]}`).join(' ')}</small></p>` : '<p>No leads yet. Approve an investigation plan first.</p>'}
    ${S.leads.map(x => `<div class="card ${x.id === selected ? 'sel' : ''}"><div class="row"><span class="score">${x.score}</span><div class="grow"><b>${x.rank}. ${esc(x.device)}</b><br><small>IMSI ${esc(x.imsi)}, IMEI ${esc(x.imei)}<br>ICCID ${esc(x.iccid)}</small></div><span class="tag">${esc(x.status)}</span>${pending(x.device) ? '<span class="tag">exclusion requested</span>' : ''}<button data-map="${x.id}">Show on map</button></div>
    <div class="bar">${P.map(p => `<i title="${p[1]}: ${x.parts[p[0]]}" style="width:${x.parts[p[0]]}%;background:${p[2]}"></i>`).join('')}</div><small>${P.map(p => `${p[1]} ${x.parts[p[0]]}`).join(', ')}</small>
    <div class="two"><div><b>Reasons</b><ul>${x.reasons.map(r => `<li>${esc(r)}`).join('')}</ul></div><div><b>Points against</b><ul>${x.counter.map(r => `<li>${esc(r)}`).join('')}</ul></div></div>
    ${sources(x.sources)}${x.note ? `<p>Officer note: ${esc(x.note)}</p>` : ''}${officer() ? `<div class="row"><button data-rev="accepted" data-id="${x.id}">Accept for follow-up</button><button data-rev="rejected" data-id="${x.id}">Reject</button>${pending(x.device) ? '' : `<button data-exc="${esc(x.device)}">Exclude known device</button>`}</div>` : ''}</div>`).join('')}
    <div class="row"><h3 class="grow">Exclusions</h3>${officer() ? '<button data-exc="">Exclude by device code</button>' : ''}</div>
    <p class="dim">For devices with a verified reason to be there, such as responders. A device stays on the list until a supervisor approves the request. Every request is logged and appears in the report.</p>
    ${S.exclusions.map(x => `<div class="card"><div class="row"><b class="grow">${esc(x.device)}</b><span class="tag">${EXCL[x.status]}</span></div>
    <p>${KIND[x.category]}: ${esc(x.reason)}<br><small>Requested by ${esc(x.created_by)}, ${when(x.created)}</small></p>
    ${x.decided ? `<p>${x.status === 'declined' ? 'Declined' : 'Approved'}: ${esc(x.decision_note)}<br><small>${esc(x.decided_by)}, ${when(x.decided)}</small></p>` : ''}${x.restored ? `<p>Restored: ${esc(x.restore_reason)}<br><small>${esc(x.restored_by)}, ${when(x.restored)}</small></p>` : ''}
    ${x.status === 'active' && officer() ? `<button data-res="${x.id}">Restore</button>` : ''}${x.status === 'pending' && !officer() ? `<div class="row"><button class="main" data-dec="${x.id}" data-ok="1">Approve exclusion</button><button data-dec="${x.id}">Decline</button></div>` : ''}</div>`).join('') || '<p>None.</p>'}`;
    panel.querySelectorAll('[data-exc]').forEach(b => b.onclick = () => dialog('Request exclusion',
      `<label>Device code<input name="device" required pattern="\\s*[Dd][Ee][Vv]-[0-9A-Fa-f]{10}\\s*" value="${b.dataset.exc}" ${b.dataset.exc ? 'readonly' : ''} placeholder="DEV-0123456789"></label>
      <label>Type<select name="category">${Object.entries(KIND).map(k => `<option value="${k[0]}">${k[1]}</option>`).join('')}</select></label>
      <label>How was this verified?<textarea name="reason" required minlength="10" placeholder="Example: matched to the duty roster for that night"></textarea></label>`,
      f => api(`/api/cases/${S.case.id}/exclusions`, Object.fromEntries(f))));
    panel.querySelectorAll('[data-dec]').forEach(b => b.onclick = () => dialog(b.dataset.ok ? 'Approve exclusion' : 'Decline request', `<label>${b.dataset.ok ? 'What did you check?' : 'Reason'}<textarea name="note" required minlength="10"></textarea></label>`,
      f => api(`/api/exclusions/${b.dataset.dec}/decide`, {approve: !!b.dataset.ok, note: f.get('note')})));
    panel.querySelectorAll('[data-res]').forEach(b => b.onclick = () => dialog('Restore device', '<label>Reason<textarea name="reason" required minlength="10"></textarea></label>',
      f => api(`/api/exclusions/${b.dataset.res}/restore`, {reason: f.get('reason')})));
    panel.querySelectorAll('[data-map]').forEach(b => b.onclick = () => { selected = +b.dataset.map; drawMap(); const y = panel.scrollTop; VIEWS.leads(); panel.scrollTop = y; });
    panel.querySelectorAll('[data-rev]').forEach(b => b.onclick = () => dialog(b.dataset.rev === 'accepted' ? 'Accept lead for follow-up' : 'Reject lead',
      '<label>Reason<textarea name="note" required minlength="3"></textarea></label>', f => api(`/api/leads/${b.dataset.id}/review`, {status: b.dataset.rev, note: f.get('note')})));
  },
  evidence() {
    panel.innerHTML = `<div class="row"><h2 class="grow">Evidence</h2><button id="ver">Check integrity</button>${officer() ? '<button class="main" id="up">Add evidence</button>' : ''}</div><div id="vres"></div>
    ${S.evidence.map(e => `<div class="card"><div class="row"><b class="grow">E${e.id}. ${esc(e.filename)}</b>${e.synthetic ? '<span class="tag">Synthetic</span>' : ''}<span data-v="${e.id}"></span></div>
    <p>${esc(e.source)}. ${num(e.rows)} rows imported, ${num(e.skipped)} skipped. Collected ${when(e.uploaded)}.</p><code>SHA-256 ${esc(e.sha256)}</code>${S.case.synthetic && officer() ? `<p><button data-tam="${e.id}">Demo: alter or restore file</button>${e.kind === 'devices' ? ` <button data-tam="${e.id}" data-target="record">Demo: alter or restore one record</button>` : ''}</p>` : ''}</div>`).join('') || '<p>No evidence yet. Import towers first.</p>'}`;
    $('#ver').onclick = () => act(async () => {
      const r = await api(`/api/cases/${S.case.id}/verify`, {});
      r.files.forEach(f => { const e = panel.querySelector(`[data-v="${f.id}"]`); e.textContent = f.ok ? '✓ File and records match' : f.file_ok ? '✕ Records changed' : '✕ File changed'; e.className = f.ok ? 'ok' : 'bad'; });
      const ok = r.ok;
      $('#vres').innerHTML = `<p class="${ok ? 'ok' : 'bad'}">${ok ? '✓ Files, imported records and saved results match the audit log.' : `✕ The agent is blocked. ${esc(r.problems.join('. '))}.`}</p>`;
    });
    if (officer()) $('#up').onclick = () => dialog('Add evidence', `<label>Type<select name="kind"><option value="towers">Towers (OpenCellID CSV)</option><option value="devices">Device records</option><option value="signals">Signal measurements</option></select></label>
      <label>Source<input name="source" required minlength="3" placeholder="Who supplied the file"></label><label>CSV file<input type="file" name="file" accept=".csv" required></label><label class="check"><input type="checkbox" name="synthetic" value="true"> This is synthetic data</label>`,
      f => api(`/api/cases/${S.case.id}/evidence`, f));
    panel.querySelectorAll('[data-tam]').forEach(b => b.onclick = () => act(async () => { await api(`/api/evidence/${b.dataset.tam}/simulate-tampering?target=${b.dataset.target || 'file'}`, {}); $('#vres').innerHTML = ''; panel.querySelectorAll('[data-v]').forEach(e => e.textContent = ''); }, 'Changed. Run the integrity check'));
  },
  towers() {
    const known = towers.filter(t => t.frequency.known), sampled = towers.filter(t => t.has_signal);
    panel.innerHTML = `<h2>Towers</h2><p class="dim">${towers.length} towers. ${towers.length - known.length} have no usable channel number, so their band is unknown.</p>
    <h3>Towers by downlink frequency</h3><div class="chart"><canvas id="spec"></canvas></div>
    <h3>Signal trend</h3>${sampled.length ? `<select id="sig" aria-label="Tower">${sampled.map(t => `<option value="${t.id}">${esc(t.cell_id)} (${esc(t.operator)}, ${esc(t.radio)})</option>`).join('')}</select>
    <p><small>Survey measurements, not call records.</small></p>${[['rsrp', 'RSRP (dBm)'], ['rsrq', 'RSRQ (dB)'], ['sinr', 'SINR (dB)']].map(m => `<small>${m[1]}</small><div class="chart"><canvas id="c-${m[0]}"></canvas></div>`).join('')}` : '<p>No signal measurements imported.</p>'}
    <h3>All towers</h3><div class="scroll"><table><tr><th>Cell<th>Operator<th>Radio<th>Channel<th>Band and frequency</tr>${towers.map(t => `<tr><td>${esc(t.cell_id)}<td>${esc(t.operator)}<td>${esc(t.radio)}<td>${esc(t.channel ?? 'none')}<td>${freq(t.frequency)}</tr>`).join('')}</table></div>`;
    const by = {}; known.forEach(t => { const f = t.frequency, k = `${f.band}\n${f.downlink_mhz}`; (by[k] ||= {f, n: 0}).n++; });
    const bars = Object.values(by).sort((a, b) => a.f.downlink_mhz - b.f.downlink_mhz);
    chart('spec', 'bar', bars.map(b => [b.f.band, `${b.f.downlink_mhz} MHz`]), bars.map(b => b.n), 'Towers');
    if (sampled.length) { const load = async () => { const d = await api(`/api/towers/${$('#sig').value}/signals`); ['rsrp', 'rsrq', 'sinr'].forEach(k => { charts = charts.filter(c => c.canvas?.id !== `c-${k}` || c.destroy()); chart(`c-${k}`, 'line', d.map(x => when(x.ts)), d.map(x => x[k]), k.toUpperCase()); }); }; $('#sig').onchange = () => act(load); load().catch(e => toast(e.message)); }
  },
  history() {
    const ops = [...new Set(towers.map(t => t.operator))].sort(), rad = [...new Set(towers.map(t => t.radio))].sort();
    panel.innerHTML = `<h2>History</h2><p class="dim">Times are IST. Each search is logged with the authorisation reference.</p><form id="hf"><div class="two"><label>From<input type="datetime-local" name="start"></label><label>To<input type="datetime-local" name="end"></label>
    <label>Operator<select name="operator"><option value="">All</option>${ops.map(o => `<option>${esc(o)}`).join('')}</select></label><label>Radio<select name="radio_type"><option value="">All</option>${rad.map(o => `<option>${esc(o)}`).join('')}</select></label></div><label>Cell ID<input name="cell_id" placeholder="mcc-net-area-cell"></label><button class="main">Search</button></form><div id="hres"></div>`;
    $('#hf').onsubmit = e => { e.preventDefault(); const q = new URLSearchParams(); new FormData(e.target).forEach((v, k) => v && q.set(k, k === 'start' || k === 'end' ? Date.parse(v + ':00+05:30') / 1000 : v));
      act(async () => { const r = await api(`/api/cases/${S.case.id}/history?${q}`); $('#hres').innerHTML = `<p>${num(r.total)} matches${r.total > r.rows.length ? `, showing the first ${r.rows.length}` : ''}</p><table><tr><th>Time<th>Device<th>Event<th>Cell<th>Source</tr>${r.rows.map(x => `<tr><td>${esc(x.time)}<td>${esc(x.device)}<td>${esc(x.event)}<td>${esc(x.cell_id)}<br><small>${esc(x.operator)}, ${esc(x.radio)}</small><td>${esc(x.ref)}</tr>`).join('')}</table>`; }); };
  },
  live: () => pollLive(true),
  async audit() {
    const id = S.case.id, r = await api(`/api/cases/${id}/audit`);
    if (tab !== 'audit' || S.case.id !== id) return;
    panel.innerHTML = `<h2>Audit log</h2><p class="${r.chain.ok ? 'ok' : 'bad'}">${r.chain.ok ? `✓ All ${r.chain.entries} linked entries are intact` : `✕ The log was altered at entry ${r.chain.broken_at}`}</p>
    <table><tr><th>Time<th>Who<th>Action<th>Detail</tr>${r.entries.map(a => `<tr><td>${esc(a.time)}<td>${esc(a.actor)}<td>${esc(a.action)}<td><details><summary>Show</summary><code>${esc(JSON.stringify(a.detail))}<br>Hash ${esc(a.hash)}</code></details></tr>`).join('')}</table>`;
  }
};
// ---- live phones ----
let liveTimer = null, liveSeen = 0, liveFit = null;
async function pollLive(first) {
  clearTimeout(liveTimer);
  if (tab !== 'live' || !S) return;
  const id = S.case.id;
  try {
    const d = await api(`/api/cases/${id}/live`);
    if (tab !== 'live' || S.case.id !== id) return;
    drawLive(d); livePanel(d);
    if (!first && d.phones.length > liveSeen && $('#dlg').open && $('#dlg .qr')) { $('#dlg').close(); toast('Phone connected'); }
    liveSeen = d.phones.length;
  } catch (e) { if (first) throw e; }
  if ($('#login').hidden) liveTimer = setTimeout(pollLive, 2000);
}
function drawLive(d) {
  layers.live.clearLayers();
  d.phones.filter(p => p.last && !p.stopped).forEach(p => {
    const here = p.last.lat != null && [p.last.lat, p.last.lon], tip = `${esc(p.name)}${p.simulated ? ' (simulated)' : ''}`;
    if (p.tower) {
      const area = L.circle([p.tower.lat, p.tower.lon], {radius: p.tower.range_m, weight: 2, dashArray: '5 5', color: '#00701a', fillOpacity: .06}).addTo(layers.live);
      if (!here) area.bindTooltip(`${tip}: connected to this tower`, {permanent: true, direction: 'bottom', offset: [0, 8]});
    }
    if (p.trail.length > 1) L.polyline(p.trail, {color: '#00701a', weight: 3, opacity: .6}).addTo(layers.live);
    if (here) L.circleMarker(here, {radius: 8, weight: 2, color: '#fff', fillColor: '#00701a', fillOpacity: 1}).bindTooltip(tip, {permanent: true, direction: 'top', offset: [0, -8]}).addTo(layers.live);
    const at = here || (p.tower && [p.tower.lat, p.tower.lon]), key = `${d.session.id}-${p.number}`;
    if (at && liveFit !== key && d.phones.length === 1) { liveFit = key; map.setView(at, 14); }
  });
}
function livePanel(d) {
  const s = d.session, on = s?.running, mine = officer(), left = on ? `${Math.floor(s.left / 60)} min ${s.left % 60} s left` : '';
  const html = `<div class="row"><h2 class="grow">Live phones</h2>${on ? `<span class="tag">${left}</span>` : ''}</div>
  <p class="dim">Only for phones whose owners agree on the phone itself. Live readings stay out of the evidence, the ranking and the report.</p>
  ${d.receiver ? '' : `<p class="note"><b>The phone receiver is not running.</b> In a second terminal, run <code>python -m app.receiver</code>. The phone and this computer must be on the same Wi-Fi or hotspot.</p>`}
  ${mine ? `<div class="row">${on ? `<button class="main" id="linv" ${d.receiver ? '' : 'disabled'}>Add a phone</button><button id="lstop">Stop session</button>` : `<button class="main" id="lstart">Start live session</button>${s ? '<button id="ldel">Delete readings now</button>' : ''}`}</div>` : ''}
  ${s && !on ? `<p>This session has ended. Its names and readings are deleted after ${when(s.deletes)}, the next time CellTrace runs.</p>` : ''}
  ${d.phones.map(p => { const x = p.last, quiet = on && !p.stopped && p.age > 20;
    return `<div class="card"><div class="row"><b class="grow">${p.number}. ${esc(p.name)}</b>${p.simulated ? '<span class="tag">Simulated</span>' : ''}<span class="${quiet ? 'bad' : p.stopped || !on ? 'dim' : 'ok'}">${p.stopped ? 'Stopped by owner' : !on ? 'Ended' : quiet ? `No reading for ${p.age} s` : `✓ Live, ${p.age} s ago`}</span></div>
    ${x ? `<p>${x.cell_id ? `Tower ${esc(x.cell_id)}, ${esc(x.radio)}${p.tower ? `, ${esc(p.tower.operator)}` : ''}` : 'No tower reading'}<br>${[['rsrp', 'RSRP', 'dBm'], ['rsrq', 'RSRQ', 'dB'], ['sinr', 'SINR', 'dB']].filter(k => x[k[0]] != null).map(k => `${k[1]} ${x[k[0]]} ${k[2]}`).join(', ') || (x.dbm != null ? `Signal ${x.dbm} dBm` : 'Signal not reported')}</p>
    ${x.cell_id && !p.tower ? '<p class="dim">This tower is not in the case\'s tower file, so it cannot be placed on the map.</p>' : ''}
    <small>${num(p.readings)} readings. ${p.shares_location ? 'Location shared.' : 'Location not shared.'}${p.checked ? ` Inside the tower's estimated coverage in ${p.inside} of ${p.checked} readings with a location.` : ''}</small>` : `<p class="dim">${p.stopped ? 'No readings kept.' : 'Waiting for the first reading.'}</p>`}</div>`; }).join('') || (on ? '<p>No phones yet.</p>' : '')}`;
  if (panel.dataset.live === html && $('#livebox')) return;
  const y = panel.scrollTop, focus = document.activeElement?.id;
  panel.innerHTML = `<div id="livebox">${html}</div>`; panel.dataset.live = html; panel.scrollTop = y;
  if (focus?.startsWith('l') && $('#' + focus)) $('#' + focus).focus();
  const url = `/api/cases/${S.case.id}/live/`, on_ = (id, fn) => { if ($(id)) $(id).onclick = fn; };
  on_('#lstart', () => dialog('Start live session', '<label>Length in minutes (5 to 240)<input name="minutes" type="number" min="5" max="240" value="60" required></label><p class="dim">Each phone\'s owner sees what is shared and must agree on their own phone.</p>', f => api(url + 'start', {minutes: +f.get('minutes')})));
  on_('#lstop', () => act(async () => { await api(url + 'stop', {}); await pollLive(); }, 'Session stopped'));
  on_('#ldel', () => act(async () => { await api(url + 'delete', {}); layers.live.clearLayers(); await pollLive(); }, 'Readings deleted'));
  on_('#linv', () => act(async () => {
    const r = await api(url + 'invite', {}), g = $('#dlg');
    g.innerHTML = `<h2>Add phone ${r.phone}</h2><p>On the Android phone, scan this, copy the text and paste it into Termux. It works once, for ${r.minutes} minutes.</p><div class="qr">${r.qr}</div><code id="cmd">${esc(r.command)}</code><p class="dim">First time only, in Termux: <code>pkg install python termux-api</code></p><div class="row"><button id="cpy">Copy command</button><button id="cls">Close</button></div>`;
    $('#cls').onclick = () => g.close(); $('#cpy').onclick = () => navigator.clipboard.writeText(r.command).then(() => toast('Copied'));
    g.showModal();
  }));
}
function chart(id, type, labels, data, label) {
  const line = type === 'line';
  charts.push(new Chart($('#' + id), {type, data: {labels, datasets: [{label, data, borderColor: '#257de0', backgroundColor: '#257de0', borderWidth: line ? 2 : 0, pointRadius: 0, pointHoverRadius: 5, borderRadius: 4, maxBarThickness: 36}]},
    options: {maintainAspectRatio: false, animation: false, interaction: {mode: 'index', intersect: false}, plugins: {legend: {display: false}},
      scales: {x: {grid: {display: false}, ticks: {maxTicksLimit: line ? 5 : 20, maxRotation: 0, color: '#5f6368'}}, y: {beginAtZero: !line, grid: {color: '#eceef1'}, ticks: {maxTicksLimit: 5, precision: line ? undefined : 0, color: '#5f6368'}}}}}));
}
function show(t) {
  tab = t; if (t !== 'live') layers.live.clearLayers(); charts.forEach(c => c.destroy()); charts = [];
  document.querySelectorAll('nav button').forEach(b => b.setAttribute('aria-selected', b.dataset.t === t));
  if (!S) { panel.innerHTML = '<h2>No case open</h2><p>' + (officer() ? 'Load the demo case to try CellTrace with synthetic data, or create a new case.' : 'Cases appear here when an officer creates them.') + '</p>'; return; }
  Promise.resolve(VIEWS[t]()).catch(e => toast(e.message));
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => { show(b.dataset.t); panel.scrollTop = 0; });

function dialog(title, fields, submit) {
  const d = $('#dlg');
  d.innerHTML = `<h2>${esc(title)}</h2><form>${fields}<div class="row"><button class="main">Save</button><button type="button" id="cancel">Cancel</button></div></form>`;
  $('#cancel').onclick = () => d.close();
  d.querySelector('form').onsubmit = e => { e.preventDefault(); const f = new FormData(e.target); act(async () => { const r = await submit(f); d.close(); await refresh(r?.open); }, 'Saved'); };
  d.showModal();
}
const incidentForm = () => dialog('Add incident', `<label>Name<input name="label" required minlength="2"></label><div class="two"><label>Latitude<input name="lat" type="number" step="any" required></label><label>Longitude<input name="lon" type="number" step="any" required></label></div><label>Start (IST)<input name="start" type="datetime-local" required></label><label>End (IST)<input name="end" type="datetime-local" required></label>`,
  f => { const t = k => Date.parse(f.get(k) + ':00+05:30') / 1000; return api(`/api/cases/${S.case.id}/incidents`, {label: f.get('label'), lat: +f.get('lat'), lon: +f.get('lon'), start: t('start'), end: t('end')}); });
$('#new').onclick = () => dialog('New case', '<label>Title<input name="title" required minlength="3"></label><label>Authorisation reference<input name="auth_ref" required minlength="3"></label>',
  async f => ({open: (await api('/api/cases', Object.fromEntries(f))).id}));
$('#demo').onclick = () => { toast('Creating synthetic records…'); act(async () => refresh((await api('/api/demo', {})).id), 'Demo case ready'); };
$('#case').onchange = e => act(() => refresh(+e.target.value));

async function refresh(id) {
  const list = await api('/api/cases'), sel = $('#case');
  const want = id || S?.case.id || list[0]?.id, changed = want !== S?.case.id;
  sel.innerHTML = list.map(c => `<option value="${c.id}">${c.waiting ? `(${c.waiting} to approve) ` : ''}${c.id}. ${esc(c.title)}</option>`).join(''); sel.hidden = !list.length;
  if (want) {
    [S, towers] = await Promise.all([api(`/api/cases/${want}`), api(`/api/cases/${want}/towers`)]);
    sel.value = want;
    if (!S.leads.some(x => x.id === selected)) selected = S.leads[0]?.id ?? null;
    const fake = S.evidence.some(e => e.synthetic);
    $('#banner').hidden = !fake; $('#banner').textContent = 'Synthetic data. These are demonstration records, not real people or devices.';
    if (changed) { layers.live.clearLayers(); liveFit = null; liveSeen = 0; }
    drawMap(changed);
  }
  const y = panel.scrollTop; show(tab); panel.scrollTop = changed ? 0 : y;
}
async function start() {
  me = await api('/api/me'); slow = me.planner.startsWith('Local model');
  $('#login').hidden = true; $('#planner').textContent = me.planner; $('#who').textContent = me.name.endsWith(`(${me.role})`) ? me.name : `${me.name}, ${me.role}`;
  $('#new').hidden = $('#demo').hidden = !officer(); if (!officer()) tab = 'leads';
  await refresh();
}
$('#login form').onsubmit = async e => {
  e.preventDefault(); const f = e.target; $('#lerr').textContent = '';
  try { await api('/api/login', {username: f.username.value, password: f.password.value}); location.reload(); } catch (x) { $('#lerr').textContent = x.message; f.password.value = ''; }
};
$('#out').onclick = () => act(async () => { await api('/api/logout', {}); location.reload(); });
start().catch(() => {});
