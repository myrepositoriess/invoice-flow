// Invoice Flow reviewer UI. A thin client over the Python REST API (invoiceflow/api.py + ui_routes.py):
// every number, route, reason code and lineage layer shown here is read from the engine; every action is a
// call to the same review endpoints the CLI uses, authenticated with the X-User header.
(() => {
'use strict';

// ---------------- state ----------------
const ui = {
  route: 'workspace', caseId: null, tab: 'fields', user: localStorage.getItem('if-user') || 'alice',
  cfg: null, summary: [], events: [], notifications: [], corpus: [], rules: [], evals: [], evalName: null,
  ent: { suppliers: [], pos: [], registry: [], p2p: [], faults: [] }, entTab: 'suppliers',
  kase: null, steps: [], caseEvents: [], text: null, sel: null, trace: null,
  form: null, drafts: {}, busy: null, toast: null, chat: [], filters: [], audit: { caseId: '', actor: '', q: '' },
  disc: { tab: 'queue', scope: 'review', week: null, queue: null, summary: null, opps: [], insights: null, preview: null, queueReview: null, badge: 0 },
  caseDisc: null, queueMode: false,
};

// ---------------- helpers ----------------
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const num = (v) => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? null : Number(v));
const money = (v, c) => (num(v) === null ? '—' : `${num(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${c ? ` ${esc(c)}` : ''}`);
const time = (iso) => { try { return new Date(iso).toLocaleTimeString('en-GB', { hour12: false }); } catch { return ''; } };
const dt = (iso) => { try { const d = new Date(iso); return `${d.toISOString().slice(0, 10)} ${d.toLocaleTimeString('en-GB', { hour12: false }).slice(0, 5)}`; } catch { return ''; } };
const fmt = (v) => (v === null || v === undefined || v === '' ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v));
const me = () => (ui.cfg?.users || []).find((u) => u.user_id === ui.user) || { user_id: ui.user, name: ui.user, role: 'viewer' };
const rank = (role) => ui.cfg?.role_rank?.[role] ?? -1;
const canEdit = () => ['ap_specialist', 'ap_manager'].includes(me().role);
const draft = (k, d = '') => (k in ui.drafts ? ui.drafts[k] : d);
const ROLE = { viewer: 'Viewer', ap_specialist: 'AP Specialist', ap_manager: 'AP Manager' };

async function api(path, opts = {}) {
  const res = await fetch(path, { ...opts, headers: { 'content-type': 'application/json', 'X-User': ui.user, ...(opts.headers || {}) } });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail ? (typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) : `HTTP ${res.status}`);
  return body;
}
const post = (path, data) => api(path, { method: 'POST', body: JSON.stringify(data) });

const I = {
  home: '<path d="M3 10.5 12 4l9 6.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z"/>', inbox: '<path d="M3 13h5l2 3h4l2-3h5"/><path d="M5.5 5h13L21 13v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-6z"/>',
  list: '<path d="M9 6h12M9 12h12M9 18h12M4 6h.01M4 12h.01M4 18h.01"/>', shield: '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/><path d="m9 12 2 2 4-4"/>',
  db: '<ellipse cx="12" cy="5.5" rx="7" ry="2.5"/><path d="M5 5.5v13c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5v-13M5 12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', chart: '<path d="M4 20V10M10 20V4M16 20v-7M21 20H3"/>',
  palette: '<path d="M12 3a9 9 0 1 0 0 18c1 0 1.5-.7 1.5-1.5 0-1.2-1-1.5-1-2.5 0-.8.7-1.5 1.5-1.5H16a5 5 0 0 0 5-5c0-4.1-4-7.5-9-7.5z"/><circle cx="7.5" cy="11" r="1"/><circle cx="10.5" cy="7.5" r="1"/><circle cx="15" cy="8" r="1"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>', alert: '<path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4M12 17h.01"/>',
  pause: '<path d="M9 7v10M15 7v10"/>', reuse: '<path d="M4 12a8 8 0 0 1 13.7-5.6L20 8.5M20 4v4.5h-4.5M20 12a8 8 0 0 1-13.7 5.6L4 15.5M4 20v-4.5h4.5"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', back: '<path d="M15 18 9 12l6-6"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6 8.5 7 8.5-7"/>', send: '<path d="M4 12 20 4l-5 16-3-7z"/><path d="m12 13 8-9"/>',
  dot: '<circle cx="12" cy="12" r="3"/>', spark: '<path d="M12 4v4M12 16v4M4 12h4M16 12h4M7 7l2 2M15 15l2 2M7 17l2-2M15 9l2-2"/>', info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5h.01"/>',
  coin: '<circle cx="12" cy="12" r="9"/><path d="M14.5 9.2c-.5-.8-1.4-1.2-2.5-1.2-1.4 0-2.5.7-2.5 1.8 0 2.6 5 1.2 5 3.8 0 1.1-1.1 1.9-2.5 1.9-1.2 0-2.2-.5-2.7-1.4M12 6.5V8m0 8v1.5"/>',
  play: '<path d="M8 5v14l11-7z"/>', doc: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/>', refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/>',
};
const icon = (n, s = 18) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${I[n] || ''}</svg>`;

function pattern(seed) {
  let s = seed * 9301 + 49297; const rnd = () => ((s = (s * 16807) % 2147483647) / 2147483647);
  const cols = ['var(--band-ochre)', 'var(--band-pine)', 'var(--band-sienna)']; let out = '';
  for (let c = 0; c < 13; c++) for (let r = 0; r < 4; r++) {
    const x = 20 + c * 40, y = 18 + r * 34, col = cols[Math.floor(rnd() * 3)], t = rnd();
    if (t < 0.28) out += `<path d="M${x - 12} ${y + 8} a12 12 0 0 1 24 0" stroke="${col}" stroke-width="3" fill="none"/>`;
    else if (t < 0.5) out += `<path d="M${x - 9} ${y - 6}v14M${x} ${y - 6}v14M${x + 9} ${y - 6}v14" stroke="${col}" stroke-width="2.4"/>`;
    else if (t < 0.68) out += `<path d="M${x} ${y - 11} L${x + 10} ${y} L${x} ${y + 11} L${x - 10} ${y}z" fill="${col}" opacity=".75"/>`;
    else if (t < 0.86) out += `<circle cx="${x - 6}" cy="${y}" r="3.2" fill="${col}"/><circle cx="${x + 6}" cy="${y}" r="3.2" fill="${col}"/><circle cx="${x}" cy="${y - 8}" r="3.2" fill="${col}"/>`;
    else out += `<path d="M${x - 12} ${y} q6 -10 12 0 t12 0" stroke="${col}" stroke-width="2.6" fill="none"/>`;
  }
  return `<svg class="pat" viewBox="0 0 540 150" preserveAspectRatio="xMaxYMid slice" aria-hidden="true"><defs><linearGradient id="fade${seed}" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".55" stop-color="#fff" stop-opacity=".9"/></linearGradient><mask id="m${seed}"><rect width="540" height="150" fill="url(#fade${seed})"/></mask></defs><g mask="url(#m${seed})">${out}</g></svg>`;
}
const band = (seed, title, sub, right = '') => `<section class="band">${pattern(seed)}<div class="in"><div><h1>${title}</h1>${sub ? `<p>${sub}</p>` : ''}</div>${right ? `<div class="row">${right}</div>` : ''}</div></section>`;

// ---------------- vocabulary of the Python engine ----------------
const ROUTE = {
  AUTO_SUBMIT: ['Auto-submit', 'b-ok'], SUBMIT_AFTER_REVIEW: ['Submit after review', 'b-ok'], NEEDS_CORRECTION: ['Needs correction', 'b-warn'],
  SUPPLIER_RESOLUTION: ['Supplier resolution', 'b-warn'], SUPPLIER_ISSUE: ['Supplier issue', 'b-err'], PO_DISCREPANCY: ['PO discrepancy', 'b-warn'],
  NONPO_APPROVAL: ['Non-PO approval', 'b-warn'], DUPLICATE: ['Duplicate', ''], NOT_INVOICE: ['Not an invoice', ''], DOWNSTREAM_REJECTED: ['Rejected by P2P', 'b-err'],
};
const STATE = {
  QUEUED: ['Queued', 'b-info'], PROCESSING: ['Processing', 'b-run'], AWAITING_REVIEW: ['Awaiting review', 'b-warn'], READY_TO_SUBMIT: ['Ready to submit', 'b-info'],
  SUBMITTED: ['Submitted', 'b-ok'], DUPLICATE: ['Duplicate', ''], NOT_INVOICE: ['Not an invoice', ''], REJECTED: ['Rejected', 'b-err'], FAILED: ['Failed', 'b-err'],
  P2P_ERROR: ['P2P error', 'b-err'], SUBMISSION_UNKNOWN: ['Outcome unknown', 'b-err'], MANUAL_RECONCILIATION: ['Manual reconciliation', 'b-err'],
};
const badge = (map, k) => `<span class="badge ${map[k]?.[1] || ''}">${esc(map[k]?.[0] || k || '—')}</span>`;
const routeBadge = (r) => badge(ROUTE, r);
const stateBadge = (s) => badge(STATE, s);
const codeChip = (c) => `<span class="hold ${['SUPPLIER_INACTIVE', 'SUPPLIER_BLOCKED', 'DUPLICATE_INVOICE'].includes(c) ? 'fatal' : ''}">${esc(c)}</span>`;
const OUT = { pass: ['Pass', 'b-ok'], info: ['Info', 'b-info'], review: ['Review', 'b-warn'], fail: ['Fail', 'b-err'], overridden: ['Approved', 'b-info'] };
const outcome = (o) => badge(OUT, o);
const PROV = { document: ['Document', 'src-doc'], enterprise: ['Enterprise', 'src-ent'], human: ['Human', 'src-hum'], missing: ['Missing', 'src-doc'] };
const prov = (p, extra) => `<span class="chip ${PROV[p]?.[1] || 'src-doc'}">${PROV[p]?.[0] || esc(p)}${extra ? ` · ${esc(extra)}` : ''}</span>`;
const confCls = (c) => (c >= 0.9 ? 'hi' : c >= (ui.cfg?.thresholds?.confidence ?? 0.85) ? 'mid' : 'lo');
const conf = (c) => (c === null || c === undefined ? '' : `<span class="conf ${confCls(c)}">${Number(c).toFixed(2)}</span>`);
const actorChip = (e) => (e.actor_type === 'human' ? prov('human', e.actor) : `<span class="chip src-det">${esc(e.actor || 'system')}</span>`);
const FIELDS = ['supplier_name', 'supplier_tax_id', 'supplier_id', 'invoice_number', 'invoice_date', 'due_date', 'po_number', 'bill_to', 'legal_entity', 'currency', 'payment_terms', 'early_payment_terms', 'subtotal', 'discount', 'shipping', 'tax', 'total'];
const STEPS = [['read_document', 'Read', 'Text layer / OCR'], ['classify', 'Classify', 'Deterministic'], ['extract', 'Extract', 'Extractor'], ['normalize', 'Normalize', 'Deterministic'], ['enrich', 'Enrich', 'Enterprise data'], ['validate', 'Validate', 'Rules'], ['decide', 'Decide', 'Routing'], ['submit', 'Submit', 'P2P']];

// ---------------- loading ----------------
async function loadBase() {
  const [summary, events, notifications, open] = await Promise.all([api('/cases-summary'), api('/events?limit=400'), api('/notifications').catch(() => []), api('/discounts/queue?scope=all').catch(() => null)]);
  Object.assign(ui, { summary, events, notifications });
  ui.disc.badge = open ? open.items.filter((i) => i.days_left <= 0).length : 0;
}
async function loadCase(id) {
  const [kase, steps, caseEvents] = await Promise.all([api(`/cases/${id}`), api(`/cases/${id}/steps`), api(`/cases/${id}/events`)]);
  const text = await api(`/cases/${id}/text`).catch(() => null);
  Object.assign(ui, { kase, steps, caseEvents, text });
}
async function loadPage() {
  try {
    if (!ui.cfg) { ui.cfg = await api('/ui-config'); ui.rules = await api('/rules'); }
    await loadBase();
    if (ui.route === 'case' && ui.caseId) {
      await loadCase(ui.caseId);
      ui.caseDisc = await api(`/cases/${ui.caseId}/discount`).catch(() => null);
      if (ui.queueMode) ui.disc.queueReview = await api('/discounts/queue?scope=review').catch(() => null);
    }
    if (ui.route === 'early-payment') await loadDisc();
    if (ui.route === 'intake') { ui.corpus = await api('/corpus'); ui.ent.faults = await api('/p2p/faults'); }
    if (ui.route === 'enterprise') {
      const [suppliers, pos, registry, p2p, faults] = await Promise.all(['/enterprise/suppliers', '/enterprise/purchase-orders', '/enterprise/registry', '/p2p/invoices', '/p2p/faults'].map((p) => api(p)));
      ui.ent = { suppliers, pos, registry, p2p, faults };
    }
    if (ui.route === 'evaluation') { ui.evals = await api('/evaluation'); if (!ui.evalName && ui.evals.length) ui.evalName = (ui.evals.find((e) => e.corpus === 'sample_inv') || ui.evals[0]).name; }
  } catch (e) { toast(`Could not reach the API: ${e.message}`, 'err'); }
  render();
}

function toast(msg, kind = 'ok') { ui.toast = { msg, kind, id: Date.now() }; const id = ui.toast.id; setTimeout(() => { if (ui.toast?.id === id) { ui.toast = null; render(); } }, 7000); render(); }

// ---------------- render ----------------
function render() {
  const app = document.getElementById('app');
  const active = document.activeElement; const fid = active?.id; const ss = active?.selectionStart, se = active?.selectionEnd;
  const waiting = ui.summary.filter((c) => c.state === 'AWAITING_REVIEW').length;
  const nav = [['workspace', 'Workspace', 'home', waiting], ['intake', 'Intake', 'inbox'], ['invoices', 'Invoices', 'list'], ['early-payment', 'Early payment', 'coin', ui.disc.badge],
    ['grp', 'Configuration'], ['evaluation', 'Evaluation', 'chart'], ['controls', 'Rules and routing', 'shield'], ['grp', 'Systems'], ['enterprise', 'Enterprise data', 'db'], ['audit', 'Audit trail', 'clock']];
  const cur = ui.route === 'case' ? 'invoices' : ui.route;
  const u = me();
  app.innerHTML = `
  <header class="hdr">
    <span class="mark"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"><path d="M5 7h14M5 12h9M5 17h11"/></svg></span>
    <span class="prod">Invoice Flow</span><span class="crumb">Payables agent · Python engine</span><span class="sp"></span>
    <span class="env" title="Extractor in use">${esc(ui.cfg?.extractor || '…')} · ${esc(ui.cfg?.ruleset_version || '')}</span>
    <label for="user-select" style="position:absolute;left:-9999px">Acting as</label>
    <select id="user-select" data-act="user">${(ui.cfg?.users || [u]).map((x) => `<option value="${esc(x.user_id)}" ${x.user_id === ui.user ? 'selected' : ''}>${esc(x.name)} — ${ROLE[x.role] || esc(x.role)}</option>`).join('')}</select>
  </header>
  <div class="shell">
    <nav class="nav" aria-label="Main">${nav.map(([id, label, ic, n]) => id === 'grp' ? `<div class="grp">${label}</div>` : `<a href="#${id}" class="${cur === id ? 'on' : ''}">${icon(ic)}<span>${label}</span>${n ? `<span class="count">${n}</span>` : ''}</a>`).join('')}</nav>
    <main id="main">${page()}</main>
  </div>
  ${ui.toast ? `<div class="toast ${ui.toast.kind === 'err' ? 'err' : ''}" role="status">${icon(ui.toast.kind === 'err' ? 'alert' : 'check')}<div>${esc(ui.toast.msg)}</div><button data-act="toast-x" aria-label="Dismiss">×</button></div>` : ''}`;
  if (fid) { const el = document.getElementById(fid); if (el) { el.focus(); try { if (ss !== undefined && ss !== null) el.setSelectionRange(ss, se); } catch { /* not text */ } } }
  const doc = document.querySelector('.doc');
  if (doc && ui.scrollDoc) { const ln = doc.querySelector('.ln.on'); if (ln) doc.scrollTop = ln.offsetTop - doc.clientHeight / 2; ui.scrollDoc = false; }
}

function page() {
  if (!ui.cfg) return `<div class="wrap"><div class="empty-state"><span class="spin"></span> Connecting to the Invoice Flow API…</div></div>`;
  return ({ intake: pageIntake, invoices: pageInvoices, 'early-payment': pageEarlyPayment, case: pageCase, evaluation: pageEvaluation, controls: pageControls, enterprise: pageEnterprise, audit: pageAudit, design: pageDesign }[ui.route] || pageWorkspace)();
}

// ---------------- Workspace ----------------
function pageWorkspace() {
  const cs = ui.summary; const inv = cs.filter((c) => c.state !== 'NOT_INVOICE');
  const stp = cs.filter((c) => c.route === 'AUTO_SUBMIT' && c.state === 'SUBMITTED' && !c.human_touched);
  const submitted = cs.filter((c) => c.state === 'SUBMITTED');
  const waiting = cs.filter((c) => c.state === 'AWAITING_REVIEW');
  const routes = {}; for (const c of waiting) routes[c.route] = (routes[c.route] || 0) + 1;
  const max = Math.max(1, ...Object.values(routes));
  const stuck = cs.filter((c) => ['FAILED', 'P2P_ERROR', 'SUBMISSION_UNKNOWN', 'MANUAL_RECONCILIATION'].includes(c.state));
  return band(1, 'Payables workspace', 'The Payables workspace delivers automation and best practices across the entire invoice lifecycle, enabling near-touchless processing with robust controls. Minimize processing errors, maximize operational efficiency, and empower end-to-end traceability.',
    `<button class="btn" data-act="refresh">${icon('refresh', 16)} Refresh</button><a class="btn btn-primary" href="#intake">${icon('mail', 16)} Send invoices</a>`) + `
  <div class="wrap stack-y">
    ${cs.length ? '' : `<div class="banner info"><span class="ic">${icon('info')}</span><b>No invoices yet</b><span>Go to Intake and send the traceability-matrix corpus (or one sample) through the pipeline.</span></div>`}
    <div class="kpis">
      <div class="kpi"><div class="v">${inv.length}</div><div class="l">Invoice cases</div></div>
      <div class="kpi good"><div class="v">${stp.length}</div><div class="l">Straight-through (no human input)</div></div>
      <div class="kpi"><div class="v">${submitted.length}</div><div class="l">Submitted to P2P</div></div>
      <div class="kpi attn"><div class="v">${waiting.length}</div><div class="l">Awaiting review</div></div>
      <div class="kpi"><div class="v">${cs.filter((c) => c.state === 'DUPLICATE').length}</div><div class="l">Duplicates stopped</div></div>
      <div class="kpi"><div class="v">${cs.filter((c) => c.state === 'NOT_INVOICE').length}</div><div class="l">Correspondence filtered</div></div>
    </div>
    ${stuck.length ? `<div class="banner err"><span class="ic">${icon('alert')}</span><b>${stuck.length} case(s) need operations attention</b><span>${stuck.map((c) => `<a href="#case-${esc(c.id)}">${esc(c.id)}</a> ${esc(STATE[c.state]?.[0] || c.state)}`).join(' · ')}</span></div>` : ''}
    <div class="grid g2" style="grid-template-columns:minmax(0,1.7fr) minmax(0,1fr)">
      <section class="card"><div class="hd"><h2>Review queue</h2><span class="muted small">${waiting.length} waiting · oldest first</span></div>
        ${waiting.length ? `<div class="tblw"><table class="stack"><thead><tr><th>Invoice</th><th>Supplier</th><th class="num">Amount</th><th>Route and reasons</th></tr></thead><tbody>${waiting.map((c) => `<tr class="click" data-act="open-case" data-id="${esc(c.id)}"><td data-l="Invoice"><span class="mono nowrap">${esc(c.invoice_number || '—')}</span><div class="note mono">${esc(c.id)} · ${esc(c.filename.split('_')[0])}</div></td><td data-l="Supplier">${esc(c.supplier_name || '—')}</td><td data-l="Amount" class="num">${money(c.total, c.currency)}</td><td data-l="Route">${routeBadge(c.route)}<div class="row" style="margin-top:4px">${c.open_codes.map(codeChip).join('')}</div></td></tr>`).join('')}</tbody></table></div>` : '<div class="bd empty">Nothing waiting.</div>'}</section>
      <div class="stack-y">
        <section class="card"><div class="hd"><h2>Waiting by route</h2></div><div class="bd funnel">${Object.keys(routes).length ? Object.entries(routes).sort((a, b) => b[1] - a[1]).map(([r, n]) => `<div class="r"><span>${esc(ROUTE[r]?.[0] || r)}</span><div class="bar"><span class="warn" style="width:${(n / max) * 100}%"></span></div><span class="num">${n}</span></div>`).join('') : '<p class="muted small">No open routes.</p>'}
          <p class="note" style="margin-top:8px">Routing priority: ${ui.cfg.route_priority.map((r) => esc(ROUTE[r]?.[0] || r)).join(' → ')}. The most fundamental problem decides the queue.</p></div></section>
        <section class="card"><div class="hd"><h2>Anomaly notifications</h2><span class="muted small">${ui.notifications.length}</span></div><div class="bd">${ui.notifications.length ? `<ul class="tl">${ui.notifications.slice(-6).reverse().map((n) => `<li><span class="t">${time(n.created_at)}</span><span><span class="badge ${n.status === 'sent' ? 'b-ok' : n.status === 'failed' ? 'b-err' : ''}">${esc(n.status)}</span></span><span>${esc(n.title || n.kind || n.rule || '')}${n.case_id ? ` · <a href="#case-${esc(n.case_id)}" class="mono">${esc(n.case_id)}</a>` : ''}</span></li>`).join('')}</ul>` : '<p class="muted small">None raised.</p>'}</div></section>
      </div>
    </div>
    <section class="card"><div class="hd"><h2>Recent activity</h2><span class="sp"></span><a href="#audit" class="small">Full audit trail</a></div><div class="bd"><ul class="tl">${ui.events.slice(-14).reverse().map(evRow).join('') || '<li class="muted">No activity yet</li>'}</ul></div></section>
  </div>`;
}
function evSummary(e) {
  const p = e.payload || {};
  const bits = Object.entries(p).filter(([k, v]) => v !== null && typeof v !== 'object' && !['sha256'].includes(k)).slice(0, 4).map(([k, v]) => `${k}: ${String(v).slice(0, 60)}`);
  return `${esc(e.type)}${bits.length ? ` <span class="muted">— ${esc(bits.join(' · '))}</span>` : ''}`;
}
const evRow = (e) => `<li><span class="t">${time(e.ts)}</span><span>${actorChip(e)}</span><span>${e.case_id ? `<a href="#case-${esc(e.case_id)}" class="mono">${esc(e.case_id)}</a> · ` : ''}${evSummary(e)}</span></li>`;

// ---------------- Intake ----------------
function pageIntake() {
  const corpora = ui.corpus;
  return band(2, 'Intake', 'Monitor the invoice inbox, or upload a document. For prototype: deliver sample emails exactly as the mailbox connector would (POST /emails semantics: at-least-once, deduplicated by Message-ID and attachment hash).') + `
  <div class="wrap stack-y">
    ${corpora.map((c) => { const left = c.items.filter((i) => !i.received).length; return `<section class="card"><div class="hd"><h2>${esc(c.title)}</h2><span class="muted small">${c.items.length} emails · ${left} not yet delivered</span><span class="sp"></span>
      <button class="btn ${c.corpus === 'sample_inv' ? 'btn-primary' : ''}" data-act="send-all" data-corpus="${esc(c.corpus)}" ${left && canSend() ? '' : 'disabled'}>${ui.busy === c.corpus ? '<span class="spin"></span>' : icon('play', 16)} Send ${left === c.items.length ? 'all' : 'remaining'}</button></div>
      <div class="tblw"><table class="stack"><thead><tr><th>Email</th><th>Test case</th><th>Requirement</th><th>Expected</th><th>What it tests</th><th></th></tr></thead><tbody>
      ${c.items.map((i) => `<tr><td data-l="Email" class="small"><span class="mono">${esc(i.file)}</span><div class="note">${esc(i.subject || '')}</div></td>
        <td data-l="Test case" class="mono">${esc(i.documents.map((d) => d.tc || d.filename.split('_')[0]).join(', ') || '—')}</td>
        <td data-l="Requirement" class="small">${esc(i.documents.flatMap((d) => d.req || []).join(', ') || '—')}</td>
        <td data-l="Expected">${i.documents.length ? i.documents.map((d) => d.expected_route ? routeBadge(d.expected_route) : '').join(' ') : `<span class="small muted">${esc(i.expected_email || 'no attachment')}</span>`}</td>
        <td data-l="Tests" class="small">${esc(i.documents.map((d) => d.note).filter(Boolean).join(' / ') || '')}${i.documents.some((d) => d.fault) ? ` <span class="chip src-det">injects ${esc(i.documents.find((d) => d.fault).fault)}</span>` : ''}</td>
        <td>${i.received ? '<span class="badge b-ok">Delivered</span>' : `<button class="btn btn-sm" data-act="send-one" data-corpus="${esc(c.corpus)}" data-file="${esc(i.file)}" ${canSend() ? '' : 'disabled'}>${icon('send', 14)} Send</button>`}</td></tr>`).join('')}
      </tbody></table></div></section>`; }).join('')}
    <div class="grid g2">
      <section class="card"><div class="hd"><h2>Upload a document</h2></div><div class="bd"><form class="form" data-act="upload">
        <div class="field"><label for="up-file">PDF or image</label><input type="file" id="up-file" name="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff" required></div>
        <div class="field"><label for="up-from">Sender</label><input type="text" id="up-from" name="sender" data-draft="up-from" value="${esc(draft('up-from', 'ar@supplier.example'))}"></div>
        <div class="row end"><button class="btn btn-primary">${icon('send', 16)} Upload and process</button></div></form></div></section>
      <section class="card"><div class="hd"><h2>Mock P2P faults</h2><span class="muted small">next matching call fails</span></div><div class="bd stack-y">
        <p class="note">“Accept, then lose the response” stores the invoice in P2P but the reply never arrives: the case goes to P2P error until an AP Manager retries it.</p>
        <form class="form" data-act="fault"><div class="form two"><div class="field"><label for="f-kind">Fault</label><select id="f-kind" name="kind"><option value="drop_response">Accept, then lose the response</option><option value="unavailable">Unavailable (5xx)</option></select></div>
          <div class="field"><label for="f-match">Invoice number</label><input type="text" id="f-match" name="match" placeholder="e.g. NW-89135" required></div></div>
          <div class="row end"><button class="btn">Queue fault</button></div></form>
        <div class="small">${ui.ent.faults.length ? ui.ent.faults.map((f) => `<span class="chip src-det">${esc(f.kind)} · ${esc(f.match)} ×${f.remaining}</span>`).join(' ') : '<span class="muted">No faults queued.</span>'}</div></div></section>
    </div>
  </div>`;
}
const canSend = () => !ui.busy;

// ---------------- Invoices (split screen with Ask pane) ----------------
function interpret(q) {
  const f = []; const s = q.toLowerCase();
  const r = Object.keys(ROUTE).find((k) => s.includes(ROUTE[k][0].toLowerCase()) || s.includes(k.toLowerCase().replace(/_/g, ' ')));
  if (/awaiting|review|waiting|open/.test(s)) f.push({ k: 'state', v: 'AWAITING_REVIEW', label: 'State = Awaiting review' });
  else if (/submitted|posted/.test(s)) f.push({ k: 'state', v: 'SUBMITTED', label: 'State = Submitted' });
  if (r) f.push({ k: 'route', v: r, label: `Route = ${ROUTE[r][0]}` });
  const code = Object.keys(ui.cfg.route_by_code).find((c) => s.includes(c.toLowerCase()) || s.includes(c.toLowerCase().replace(/_/g, ' ')));
  if (code) f.push({ k: 'code', v: code, label: `Reason = ${code}` });
  if (/non.?po|without (a )?po/.test(s)) f.push({ k: 'po', v: false, label: 'No PO' });
  const cur = s.match(/\b(usd|eur|gbp)\b/); if (cur) f.push({ k: 'currency', v: cur[1].toUpperCase(), label: `Currency = ${cur[1].toUpperCase()}` });
  const amt = s.match(/(over|above|>|under|below|<)\s*\$?\s*([\d,.]+)\s*(k)?/); if (amt) { const n = Number(amt[2].replace(/,/g, '')) * (amt[3] ? 1000 : 1); const gt = /over|above|>/.test(amt[1]); f.push({ k: 'total', v: n, gt, label: `Total ${gt ? '>' : '<'} ${n.toLocaleString('en-US')}` }); }
  const tc = s.match(/tc-?\s?(\d{1,2})/); if (tc) f.push({ k: 'tc', v: `TC-${tc[1].padStart(2, '0')}`, label: `Test case ${tc[1]}` });
  for (const c of ui.summary) { const w = (c.supplier_name || '').split(' ')[0]; if (w.length > 3 && s.includes(w.toLowerCase())) { f.push({ k: 'supplier', v: w, label: `Supplier ~ ${w}` }); break; } }
  if (/scan|ocr|photo/.test(s)) f.push({ k: 'ocr', v: true, label: 'OCR document' });
  if (/fallback|fell back/.test(s)) f.push({ k: 'fallback', v: true, label: 'Extractor fell back' });
  return f;
}
function applyFilters(rows) {
  return rows.filter((c) => ui.filters.every((f) => {
    switch (f.k) {
      case 'state': return c.state === f.v; case 'route': return c.route === f.v; case 'code': return c.open_codes.includes(f.v) || c.route_reasons.includes(f.v);
      case 'po': return !c.po_number; case 'currency': return c.currency === f.v; case 'total': return num(c.total) !== null && (f.gt ? num(c.total) > f.v : num(c.total) < f.v);
      case 'tc': return c.filename.startsWith(f.v); case 'supplier': return (c.supplier_name || '').toLowerCase().includes(f.v.toLowerCase());
      case 'ocr': return c.text_method === 'ocr'; case 'fallback': return c.extractor_fell_back; default: return true;
    }
  }));
}
function pageInvoices() {
  const rows = applyFilters(ui.summary);
  const sugg = ['Awaiting review', 'PO discrepancy', 'Low confidence', 'Non-PO invoices', 'Submitted over 2,000', 'Scanned documents'];
  return band(3, 'Invoices', 'Intelligent inquiry, prioritized exception resolution, and direct navigation to targeted invoice corrections.') + `
  <div class="wrap"><div class="split">
    <section class="card chat"><div class="hd">${icon('spark')}<h2>Ask Invoice Flow</h2></div>
      <div class="msgs" id="msgs">${ui.chat.length ? ui.chat.map((m) => `<div class="msg ${m.who}">${esc(m.text)}</div>`).join('') : '<div class="msg a">Ask about state, route, reason codes, suppliers, currencies, amounts or test cases, e.g. “PO discrepancy over 5k” or “TC-26”.</div>'}</div>
      <div class="sugg">${sugg.map((s) => `<button data-act="sugg" data-q="${esc(s)}">${esc(s)}</button>`).join('')}</div>
      <form data-act="ask"><label for="ask-q" style="position:absolute;left:-9999px">Question</label><input type="text" id="ask-q" name="q" data-draft="ask-q" value="${esc(draft('ask-q'))}" placeholder="e.g. supplier issue for Initech" autocomplete="off"><button class="btn btn-primary">Ask</button></form>
      <p class="note" style="padding:0 12px 10px">Rule-based interpreter running in the browser. It filters what the API returned; it decides nothing.</p></section>
    <section class="card"><div class="hd"><h2>${rows.length} of ${ui.summary.length} cases</h2><span class="sp"></span><div class="filters">${ui.filters.map((f, i) => `<span class="f">${esc(f.label)}<button data-act="rm-filter" data-i="${i}" aria-label="Remove">×</button></span>`).join('')}${ui.filters.length ? '<button class="btn btn-sm" data-act="clear-filters">Clear</button>' : ''}</div></div>
      <div class="tblw"><table class="stack"><thead><tr><th>Invoice</th><th>Supplier</th><th class="num">Amount</th><th>State</th><th>Route and reasons</th><th>Extraction</th></tr></thead><tbody>
      ${rows.map((c) => `<tr class="click" data-act="open-case" data-id="${esc(c.id)}"><td data-l="Invoice"><span class="mono nowrap">${esc(c.invoice_number || '—')}</span><div class="note" title="${esc(c.filename)}"><span class="mono">${esc(c.id)}</span> · ${esc(c.filename.split('_')[0])}</div></td>
        <td data-l="Supplier">${esc(c.supplier_name || '—')}<div class="note">${c.supplier_id ? `<span class="mono">${esc(c.supplier_id)}</span> · ` : ''}${esc(c.legal_entity || 'entity ?')} · ${c.po_number ? esc(c.po_number) : 'non-PO'}</div></td>
        <td data-l="Amount" class="num">${money(c.total, c.currency)}</td><td data-l="State">${stateBadge(c.state)}${c.p2p_ref ? `<div class="note mono">${esc(c.p2p_ref)}</div>` : ''}</td>
        <td data-l="Route">${c.route ? routeBadge(c.route) : '—'}<div class="row" style="margin-top:4px">${c.open_codes.map(codeChip).join('')}</div></td>
        <td data-l="Extraction" class="small">${esc((c.extractor || '').split('@')[0] || '—')} ${c.extractor_fell_back ? '<span class="chip src-hum">fallback</span>' : ''} ${c.text_method === 'ocr' ? '<span class="chip src-doc">OCR</span>' : ''}<div>${conf(c.min_confidence)}</div></td></tr>`).join('') || '<tr><td colspan="6" class="empty">No cases match</td></tr>'}
      </tbody></table></div></section>
  </div></div>`;
}

// ---------------- Case workbench ----------------
function stations() {
  const k = ui.kase; const gen = k.generation;
  const resumed = [...ui.caseEvents].reverse().find((e) => e.type === 'workflow.resumed');
  const reused = new Set(resumed?.payload?.reused_steps || []);
  return STEPS.map(([id, label, owner]) => {
    const runs = ui.steps.filter((r) => r.step === id || (id === 'submit' && r.step === 'reconcile'));
    const last = runs[runs.length - 1];
    let cls = 'skip', text = 'Not run';
    if (last) {
      if (last.status === 'ok') { cls = gen > 1 && reused.has(id) && last.generation < gen ? 'reused' : 'done'; text = cls === 'reused' ? 'Reused' : 'Done'; }
      else if (last.status === 'running') { cls = 'run'; text = 'Running'; }
      else { cls = 'fail'; text = last.status.replace('_', ' '); }
      const o = last.output || {};
      if (id === 'extract' && o.extractor && cls !== 'fail') text = `${o.extractor.split('@')[0]}${(o.warnings || []).some((w) => String(w).startsWith('fallback:')) ? ' (fallback)' : ''}`;
      if (id === 'validate' && o.outcomes) text = Object.entries(o.outcomes).map(([a, b]) => `${b} ${a}`).join(' · ');
      if (id === 'decide') { if (k.state === 'AWAITING_REVIEW') { cls = 'held'; text = ROUTE[k.route]?.[0] || k.route; } else if (o.route) text = ROUTE[o.route]?.[0] || o.route; }
      if (id === 'submit') {
        if (k.state === 'SUBMITTED') { cls = 'done'; text = runs.map((r) => r.output?.p2p_ref).filter(Boolean).pop() || 'Submitted'; }
        else if (k.state === 'AWAITING_REVIEW') { cls = 'skip'; text = 'Waits for review'; }
        else if (k.state === 'P2P_ERROR' || o.result === 'UNKNOWN') { cls = 'fail'; text = 'No reply from P2P'; }
      }
    } else if (id === 'submit' && k.state === 'AWAITING_REVIEW') text = 'Waits for review';
    return [cls, label, owner, text];
  });
}
function pipeline() {
  const ic = { done: 'check', reused: 'reuse', run: 'dot', held: 'pause', fail: 'x', skip: 'dot' };
  return `<div class="pipe" role="list">${stations().map(([c, n, o, t]) => `<div class="st ${c}" role="listitem"><div class="dot">${icon(ic[c], 16)}</div><div class="nm">${n}</div><div class="ow">${esc(o)}</div><div class="ss">${esc(t)}</div></div>`).join('')}</div>
  <div class="legend" style="padding:0 16px 12px"><span>${icon('check', 14)} ran</span><span>${icon('reuse', 14)} reused after a resume</span><span>${icon('pause', 14)} waiting for a person</span><span>${icon('x', 14)} failed or retrying</span><span>generation ${ui.kase.generation}</span></div>`;
}
function pageCase() {
  const k = ui.kase;
  if (!k) return band(4, 'Loading case…', '');
  const inv = k.invoice; const s = ui.summary.find((c) => c.id === k.id) || {};
  const open = (inv.validation || []).filter((r) => ['review', 'fail'].includes(r.outcome));
  let banner = '';
  if (k.state === 'SUBMITTED') banner = `<div class="banner ok"><span class="ic">${icon('check')}</span><b>Submitted to P2P${s.p2p_ref ? ` as ${esc(s.p2p_ref)}` : ''} · ${esc(ROUTE[k.route]?.[0] || k.route)}</b><span>${s.human_touched ? 'Submitted after human input (corrections or approvals) — not counted as straight-through.' : 'No human input: straight-through processing.'}</span></div>`;
  else if (k.state === 'AWAITING_REVIEW') banner = `<div class="banner warn"><span class="ic">${icon('pause')}</span><b>${esc(ROUTE[k.route]?.[0] || k.route)}: ${open.length} open issue${open.length === 1 ? '' : 's'}</b><ul>${open.map((r) => `<li><code>${esc(r.code)}</code> ${esc(r.message)}</li>`).join('')}</ul></div>`;
  else if (k.state === 'DUPLICATE') banner = `<div class="banner info"><span class="ic">${icon('info')}</span><b>Duplicate: nothing sent downstream</b><span>${esc(open.find((r) => r.code === 'DUPLICATE_INVOICE')?.message || 'Business duplicate key already registered.')}</span></div>`;
  else if (k.state === 'NOT_INVOICE') banner = `<div class="banner info"><span class="ic">${icon('info')}</span><b>Classified as correspondence, not an invoice</b><span>Archived; no extraction or validation was run.</span></div>`;
  else if (k.state === 'REJECTED') banner = `<div class="banner err"><span class="ic">${icon('x')}</span><b>Rejected</b><span>${esc([...ui.caseEvents].reverse().find((e) => e.type.includes('reject'))?.payload?.reason || '')}</span></div>`;
  else if (k.state === 'P2P_ERROR') banner = p2pErrorBanner();
  else if (STATE[k.state]?.[1] === 'b-err') banner = `<div class="banner err"><span class="ic">${icon('alert')}</span><b>${esc(STATE[k.state][0])}</b><span>Next step: ${esc(k.next_step || '—')}. See History for the error.</span></div>`;
  const tabs = [['fields', 'Fields & lineage'], ['lines', 'Line items'], ['validation', 'Validation'], ['enrichment', 'Enrichment'], ['history', 'History']];
  banner = discountBanner() + (ui.caseDisc ? '' : queueNav()) + banner;
  return `<section class="band">${pattern(7)}<div class="in"><div><a class="back" href="#invoices">${icon('back', 14)} Invoices</a><h1>${esc(s.invoice_number || (k.state === 'NOT_INVOICE' ? k.filename : 'No invoice number'))}</h1>
    <p>${esc(s.supplier_name || '—')}${s.supplier_id ? ` · <span class="mono">${esc(s.supplier_id)}</span>` : ''}${s.legal_entity ? ` · ${esc(s.legal_entity)}` : ''} · ${s.po_number ? esc(s.po_number) : 'non-PO'} · from ${esc(inv.source?.sender || '')} ${inv.source?.received_at ? `on ${dt(inv.source.received_at)}` : ''}</p></div>
    <div class="side" style="text-align:right"><div class="hero-amt">${money(s.total, s.currency)}</div><div class="row end" style="margin-top:6px"><span class="mono small muted">${esc(k.id)}</span>${stateBadge(k.state)}</div></div></div></section>
  <div class="wrap stack-y">
    ${banner}
    <section class="card">${pipeline()}</section>
    <div class="wb">
      <div class="docw">${docViewer()}</div>
      <div class="stack-y">
        ${actionsPanel(open)}
        ${retryPanel()}
        ${ui.trace ? traceCard() : k.state !== 'AWAITING_REVIEW' ? `<section class="card"><div class="bd small muted">Select a field below and choose Trace to follow it from the document to P2P.</div></section>` : ''}
      </div>
    </div>
    <section class="card"><div class="tabs" role="tablist">${tabs.map(([id, l]) => `<button role="tab" class="${ui.tab === id ? 'on' : ''}" data-act="tab" data-tab="${id}">${l}</button>`).join('')}</div>
      <div class="bd">${({ fields: tabFields, lines: tabLines, validation: tabValidation, enrichment: tabEnrichment, history: tabHistory })[ui.tab]()}</div></section>
  </div>`;
}
// A lost P2P reply: the latest submit/reconcile run that ended without a confirmation.
const p2pRuns = () => ui.steps.filter((r) => ['submit', 'reconcile'].includes(r.step) && r.output?.result);
function p2pErrorBanner() {
  const runs = p2pRuns(); const last = [...runs].reverse().find((r) => r.output.result === 'UNKNOWN') || runs[runs.length - 1];
  const attempts = runs.filter((r) => r.output.result === 'UNKNOWN').length; const max = ui.cfg?.max_submit_attempts;
  return `<div class="banner err"><span class="ic">${icon('alert')}</span><b>P2P error: P2P did not confirm this invoice</b>
<div><div>${esc(last?.output?.detail || 'No reply from P2P.')}</div>
      <div class="small">${last ? `Happened ${esc(dt(last.finished_at || last.started_at))} · ` : ''}attempt ${attempts || 1}${max ? ` of ${esc(max)}` : ''} without a reply</div>
      <div style="margin-top:6px">P2P may already hold this invoice (Enterprise data, P2P invoices). Nothing on the invoice needs correcting. Retry checks P2P first and creates it only if it is missing.</div></div></div>`;
}
function retryPanel() {
  const k = ui.kase;
  if (k.state !== 'P2P_ERROR') return '';
  const u = me(); const mayRetry = rank(u.role) >= rank('ap_manager');
  return `<section class="card"><div class="hd"><h2>Retry submission</h2><span class="sp"></span><span class="small muted">Acting as ${esc(u.name)} · ${ROLE[u.role] || esc(u.role)}${mayRetry ? '' : ' (AP Manager only)'}</span></div><div class="bd stack-y">
    <article class="holdcard fatal"><div class="hd">${codeChip('P2P_ERROR')}<span class="small muted">retry by ${ROLE.ap_manager} or above</span></div>
      <div class="bd"><p class="small">The invoice is unchanged. A retry looks the invoice up in P2P and links the existing record; it creates one only if none exists, so a second copy cannot appear.</p>
        <form class="form" data-act="retry">${reasonField('rt-reason', `Retry reason (requires ${ROLE.ap_manager})`, 'e.g. P2P reachable again; checking before any re-create')}
          <div class="row end"><button class="btn btn-primary">${lockIf(mayRetry)}Retry submission</button></div></form></div></article></div></section>`;
}
function evidenceOf(path) {
  const inv = ui.kase.invoice;
  if (!path) return null;
  if (path.startsWith('lines[')) { const i = Number(path.slice(6, path.indexOf(']'))); const a = path.split('.')[1]; return inv.lines[i - 1]?.[a]?.evidence || null; }
  return inv.fields[path]?.evidence || null;
}
function docViewer() {
  const k = ui.kase; const t = ui.text;
  const ev = evidenceOf(ui.sel);
  const marks = new Map(); // page -> [{start,end}]
  for (const [name, f] of Object.entries(k.invoice.fields || {})) if (f.evidence) { const p = f.evidence.page; if (!marks.has(p)) marks.set(p, []); marks.get(p).push({ ...f.evidence, name }); }
  let body = '';
  if (!t) body = '<div class="empty-state">Document text not available yet.</div>';
  else body = t.pages.map((pg, pi) => {
    let off = 0;
    return (pi ? `<div class="page-break">page ${pi + 1}</div>` : '') + pg.split('\n').map((ln, li) => {
      const start = off; off += ln.length + 1;
      const hits = (marks.get(pi + 1) || []).filter((m) => m.start !== null && m.start < start + ln.length + 1 && m.end > start);
      const on = ev && ev.page === pi + 1 && ev.start !== null && ev.start < start + ln.length + 1 && ev.end > start;
      const path = hits[0]?.name;
      return `<div class="ln ${hits.length ? 'ev' : ''} ${on ? 'on' : ''}" ${path ? `data-act="sel" data-path="${esc(path)}" style="cursor:pointer"` : ''}><i>${li + 1}</i><span>${esc(ln) || ' '}</span></div>`;
    }).join('');
  }).join('');
  return `<section class="card"><div class="hd">${icon('doc', 16)}<h3>${esc(k.filename)}</h3><span class="sp"></span><span class="chip ${t?.method === 'ocr' ? 'src-hum' : 'src-doc'}">${t?.method === 'ocr' ? 'OCR text' : 'Text layer'}</span><a class="btn btn-sm" href="/cases/${esc(k.id)}/original" target="_blank" rel="noopener">Open original</a></div>
    <div class="bd" style="padding:10px"><div class="doc ${t?.method === 'ocr' ? 'scan' : ''}">${body}</div>
    <div class="legend" style="margin-top:8px"><span class="mono">sha256 ${esc((k.attachment_sha || '').slice(0, 16))}…</span><span>Tinted lines hold extracted values; click one, or a field, to see its evidence and lineage.</span></div></div></section>`;
}
function traceCard() {
  const t = ui.trace;
  const L = (n, v) => `<div class="layer"><span class="k">${n}</span> ${v}</div>`;
  return `<section class="card"><div class="hd"><h3>Trace: <span class="mono">${esc(t.field)}</span></h3><span class="sp"></span>${prov(t.provenance)}<button class="btn btn-sm" data-act="close-trace">Close</button></div><div class="bd stack-y" style="--g:8px">
    ${L('1 · Document', t['1_document']?.raw_text ? `<span class="val">${esc(t['1_document'].raw_text)}</span>${t['1_document'].evidence ? ` <span class="note">“${esc(t['1_document'].evidence.snippet)}” p.${t['1_document'].evidence.page} (${esc(t['1_document'].evidence.text_method)})</span>` : ''}` : '—')}
    ${L('2 · Extracted', `<span class="val">${esc(fmt(t['2_extracted']?.value))}</span> ${conf(t['2_extracted']?.confidence)} <span class="note">${esc(t['2_extracted']?.extractor || '')}</span>`)}
    ${L('3 · Normalized', `<span class="val">${esc(fmt(t['3_normalized']?.value))}</span> <span class="note">${esc(t['3_normalized']?.note || '')}</span>`)}
    ${L('4 · Enterprise', t['4_enterprise'] ? `<span class="val">${esc(fmt(t['4_enterprise'].value))}</span> <span class="note">${esc(t['4_enterprise'].source)}</span>` : '—')}
    ${L('5 · Human', t['5_human'] ? `<span class="val">${esc(fmt(t['5_human'].value))}</span> <span class="note">${esc(t['5_human'].by)} (${esc(t['5_human'].role)}): “${esc(t['5_human'].reason)}”</span>` : '—')}
    ${L('Final', `<b class="val">${esc(fmt(t.final_value))}</b>${t.submitted_as ? ` → P2P <span class="mono">${esc(t.submitted_as)}</span>` : ''}`)}
    ${t.related_rule_results?.length ? `<div class="small">${t.related_rule_results.map((r) => `${outcome(r.outcome)} <span class="mono">${esc(r.rule)}</span> ${esc(r.message)}`).join('<br>')}</div>` : ''}</div></section>`;
}

// ----- review actions -----
const reasonField = (id, label = 'Reason (recorded in the audit trail)', ph = '') => `<div class="field"><label for="${id}">${label}</label><input type="text" id="${id}" name="reason" data-draft="${id}" value="${esc(draft(id))}" placeholder="${esc(ph)}" required></div>`;
const lockIf = (ok) => (ok ? '' : `<span class="lock">${icon('lock', 14)}</span> `);
function actionsPanel(open) {
  const k = ui.kase;
  if (k.state !== 'AWAITING_REVIEW') return '';
  const u = me(); const inv = k.invoice;
  const cards = open.map((r) => {
    const req = r.overridable_by; const mayApprove = r.outcome === 'review' && req && rank(u.role) >= rank(req);
    let body = '';
    if (r.code === 'LOW_CONFIDENCE') {
      const fl = r.details?.fields || [];
      body += `<div class="small">${fl.map((f) => `<button class="btn btn-sm" data-act="sel" data-path="${esc(f.field)}">${esc(f.field)} ${conf(f.confidence)}</button>`).join(' ')}</div>
        <form class="form" data-act="verify">${reasonField('vr-' + r.rule_id, 'Verify all listed values against the document', 'e.g. checked against the original scan')}<div class="row end"><button class="btn">${lockIf(canEdit())}Verify values</button></div></form>`;
    }
    if (['SUPPLIER_AMBIGUOUS', 'SUPPLIER_NOT_FOUND'].includes(r.code)) {
      body += `<form class="form" data-act="supplier"><div style="display:grid;gap:6px">${(inv.supplier_candidates || []).map((c, i) => `<label class="cand"><input type="radio" name="supplier_id" value="${esc(c.supplier_id)}" ${i === 0 ? 'checked' : ''}><span><b>${esc(c.legal_name)}</b> <span class="mono small">${esc(c.supplier_id)}</span><div class="note">${esc(c.method)} · ${esc((c.reasons || []).join('; '))} · ${esc(c.status)}</div></span><span class="conf ${confCls(c.score)}">${Number(c.score).toFixed(2)}</span></label>`).join('') || '<p class="small muted">No candidates; type a supplier ID.</p><input type="text" name="supplier_id" placeholder="SUP-001">'}</div>
        ${reasonField('sp-' + r.rule_id, undefined, 'e.g. remit-to address matches the master record')}<div class="row end"><button class="btn btn-primary">${lockIf(canEdit())}Resolve supplier</button></div></form>`;
    }
    if (r.outcome === 'review' && req) {
      body += `<form class="form" data-act="approve" data-code="${esc(r.code)}">${reasonField('ap-' + r.code, `Approve ${r.code} (requires ${ROLE[req] || req} or above)`, 'e.g. variance agreed with the buyer on 3 Nov')}
        <div class="row end"><button class="btn btn-primary">${lockIf(mayApprove)}Approve exception</button></div></form>`;
    }
    const det = r.details && Object.keys(r.details).length ? `<details><summary class="note">facts</summary><pre class="json">${esc(JSON.stringify(r.details, null, 2))}</pre></details>` : '';
    return `<article class="holdcard ${r.outcome === 'fail' ? 'fatal' : ''}"><div class="hd">${codeChip(r.code)}<span class="small muted">${esc(r.rule_id)}@${esc(r.rule_version)} · ${r.outcome === 'fail' ? 'must be corrected' : `approvable by ${ROLE[req] || req || '—'}`}</span></div>
      <div class="bd"><p class="small">${esc(r.message)}</p>${det}${body}</div></article>`;
  }).join('');
  const fieldOpts = FIELDS.filter((f) => f !== 'supplier_id').map((f) => `<option value="${f}" ${draft('cf-field', ui.sel && !ui.sel.startsWith('lines[') ? ui.sel : 'total') === f ? 'selected' : ''}>${f}</option>`).join('');
  return `<section class="card"><div class="hd"><h2>Review</h2><span class="sp"></span><span class="small muted">Acting as ${esc(u.name)} · ${ROLE[u.role] || esc(u.role)}${canEdit() ? '' : ' (read-only)'}</span></div><div class="bd stack-y">
    ${cards}
    <details ${ui.form === 'correct' ? 'open' : ''}><summary data-act="toggle-form" data-form="correct">Correct a field value</summary>
      <form class="form act-form" data-act="correct"><div class="form two"><div class="field"><label for="cf-field">Field</label><select id="cf-field" name="field" data-draft="cf-field">${fieldOpts}</select></div>
        <div class="field"><label for="cf-value">Correct value</label><input type="text" id="cf-value" name="value" data-draft="cf-value" value="${esc(draft('cf-value'))}" placeholder="dates YYYY-MM-DD, amounts 1234.50" required></div></div>
        ${reasonField('cf-reason', undefined, 'e.g. the stamp covers the date; original reads Nov 21, 2026')}<p class="note">Validated by the review service before processing resumes. The original extracted value stays in the lineage.</p>
        <div class="row end"><button class="btn btn-primary">${lockIf(canEdit())}Apply correction and resume</button></div></form></details>
    <details ${ui.form === 'reject' ? 'open' : ''}><summary data-act="toggle-form" data-form="reject">Reject the invoice</summary>
      <form class="form act-form" data-act="reject">${reasonField('rj-reason', 'Rejection reason', 'e.g. returned to supplier: inactive vendor')}<div class="row end"><button class="btn btn-danger">${lockIf(canEdit())}Reject permanently</button></div></form></details>
  </div></section>`;
}

// ----- tabs -----
function tabFields() {
  const inv = ui.kase.invoice;
  const names = FIELDS.filter((f) => inv.fields[f]);
  if (!names.length) return '<div class="empty">No fields extracted.</div>';
  return `<p class="note" style="margin-bottom:10px">Each field keeps five layers: document → extracted (${esc((ui.steps.find((s) => s.step === 'extract')?.output?.extractor) || 'extractor')}) → normalized → enterprise → human. Click a row to see its evidence; Trace shows every rule that read it.</p>
  <div class="tblw"><table class="stack"><thead><tr><th>Field</th><th>Extracted</th><th>Normalized</th><th>Enterprise / human</th><th>Final</th><th></th></tr></thead><tbody>
  ${names.map((n) => { const f = inv.fields[n]; const fin = f.correction ? f.correction.value : f.enterprise ? f.enterprise.value : f.normalized;
    const p = f.correction ? 'human' : f.enterprise ? 'enterprise' : fin !== null && fin !== undefined ? 'document' : 'missing';
    return `<tr class="click ${ui.sel === n ? 'sel' : ''}" data-act="sel" data-path="${esc(n)}"><td data-l="Field">${esc(n)}</td><td data-l="Extracted"><span class="val">${esc(fmt(f.raw))}</span> ${conf(f.raw !== null ? f.confidence : null)}</td>
      <td data-l="Normalized" class="small"><span class="val">${esc(fmt(f.normalized))}</span>${f.normalization_note ? `<div class="note">${esc(f.normalization_note)}</div>` : ''}</td>
      <td data-l="Enterprise / human" class="small">${f.enterprise ? `<span class="val">${esc(fmt(f.enterprise.value))}</span> <div class="note">${esc(f.enterprise.source)}</div>` : ''}${f.correction ? `<div>${prov('human', f.correction.by)} “${esc(f.correction.reason)}”</div>` : ''}${!f.enterprise && !f.correction ? '—' : ''}</td>
      <td data-l="Final"><b class="val">${esc(fmt(fin))}</b> ${prov(p)}</td><td><button class="btn btn-sm" data-act="trace" data-field="${esc(n)}">Trace</button></td></tr>`; }).join('')}
  </tbody></table></div>`;
}
function tabLines() {
  const inv = ui.kase.invoice;
  if (!inv.lines?.length) return '<div class="empty">No line items read.</div>';
  const v = (f) => (f ? (f.correction ? f.correction.value : f.normalized ?? f.raw) : null);
  return `<div class="tblw"><table class="stack"><thead><tr><th>#</th><th>Description</th><th class="num">Qty</th><th class="num">Unit price</th><th class="num">Amount</th><th>PO line match</th></tr></thead><tbody>
  ${inv.lines.map((l) => `<tr class="click ${ui.sel === `lines[${l.index}].amount` ? 'sel' : ''}" data-act="sel" data-path="lines[${l.index}].amount"><td data-l="#">${l.index}</td><td data-l="Description">${esc(fmt(v(l.description)))}</td><td data-l="Qty" class="num">${esc(fmt(v(l.quantity)))}</td><td data-l="Unit price" class="num">${money(v(l.unit_price))}</td><td data-l="Amount" class="num">${money(v(l.amount))} ${conf(l.amount?.confidence)}</td>
    <td data-l="PO line" class="small">${l.po_line ? `<span class="chip src-ent">PO line ${esc(l.po_line)}</span>` : '<span class="badge b-warn">unmatched</span>'}${l.po_match ? `<div class="note">${esc(l.po_match.method || '')}${l.po_match.score !== undefined ? ` · ${Number(l.po_match.score).toFixed(2)}` : ''}</div>` : ''}</td></tr>`).join('')}</tbody></table></div>`;
}
function tabValidation() {
  const v = ui.kase.invoice.validation || [];
  if (!v.length) return '<div class="empty">Not validated.</div>';
  const order = { fail: 0, review: 1, overridden: 2, info: 3, pass: 4 };
  return `<p class="small muted" style="margin-bottom:8px">Ruleset ${esc(ui.kase.invoice.ruleset_version || '')} · confidence threshold ${ui.cfg.thresholds.confidence} · rounding ±${esc(ui.cfg.thresholds.rounding)} · price variance ${Number(ui.cfg.thresholds.price_variance) * 100}%</p>
  <div class="tblw"><table class="stack"><thead><tr><th>Outcome</th><th>Rule</th><th>Message</th></tr></thead><tbody>${[...v].sort((a, b) => order[a.outcome] - order[b.outcome]).map((r) => `<tr><td data-l="Outcome">${outcome(r.outcome)}</td><td data-l="Rule"><span class="mono">${esc(r.rule_id)}</span> <span class="muted small">@${esc(r.rule_version)}</span>${r.code ? `<div>${codeChip(r.code)}</div>` : ''}</td>
    <td data-l="Message" class="small">${esc(r.message)}${r.override ? `<div class="note">Approved by ${esc(r.override.by || '')}: “${esc(r.override.reason || '')}”</div>` : ''}${r.details && Object.keys(r.details).length ? `<details><summary class="note">facts</summary><pre class="json">${esc(JSON.stringify(r.details, null, 2))}</pre></details>` : ''}</td></tr>`).join('')}</tbody></table></div>`;
}
function tabEnrichment() {
  const inv = ui.kase.invoice; const po = inv.po_snapshot;
  return `<h3>Supplier candidates</h3><div class="tblw" style="margin:8px 0 16px"><table class="stack"><thead><tr><th>Candidate</th><th>Method and reasons</th><th>Status</th><th class="num">Score</th></tr></thead><tbody>${(inv.supplier_candidates || []).map((c) => `<tr><td data-l="Candidate"><b>${esc(c.legal_name)}</b> <span class="mono small">${esc(c.supplier_id)}</span>${inv.fields.supplier_id?.final === c.supplier_id || inv.fields.supplier_id?.enterprise?.value === c.supplier_id ? ' <span class="chip src-ent">chosen</span>' : ''}</td><td data-l="Method" class="small">${esc(c.method)} · ${esc((c.reasons || []).join('; '))}</td><td data-l="Status">${esc(c.status)}</td><td data-l="Score" class="num">${Number(c.score).toFixed(2)}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">No candidates</td></tr>'}</tbody></table></div>
  <h3>Legal entity candidates</h3><p class="small" style="margin:6px 0 16px">${(inv.entity_candidates || []).map((e) => `<span class="chip src-ent">${esc(e.code || JSON.stringify(e))}</span>`).join(' ') || '—'}</p>
  <h3>Purchase order ${po ? `<span class="mono">${esc(po.po_number || (po._source || '').split(':')[1] || '')}</span> <span class="badge ${po.status === 'open' ? 'b-ok' : 'b-err'}">${esc(po.status || '')}</span>` : '· none'}</h3>
  ${po ? `<dl class="kv" style="margin:8px 0"><dt>Source</dt><dd class="mono">${esc(po._source || '')}</dd><dt>Supplier / entity / currency</dt><dd>${esc(po.supplier_id)} · ${esc(po.legal_entity)} · ${esc(po.currency)}</dd><dt>Remaining balance (pre-tax)</dt><dd>${money(po.remaining_balance, po.currency)}</dd></dl>
  <div class="tblw"><table class="stack"><thead><tr><th>Line</th><th>Description</th><th class="num">Qty</th><th class="num">Unit price</th></tr></thead><tbody>${(po.line_items || []).map((l) => `<tr><td data-l="Line">${esc(l.line)}</td><td data-l="Description">${esc(l.description)}</td><td data-l="Qty" class="num">${esc(l.quantity)}</td><td data-l="Unit price" class="num">${money(l.unit_price)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="small muted">Non-PO invoice, or the PO could not be found.</p>'}`;
}
function tabHistory() {
  return `<h3>Step runs</h3><div class="tblw" style="margin:8px 0 16px"><table class="stack"><thead><tr><th>Started</th><th>Step</th><th>Gen</th><th>Status</th><th>Component</th><th>Output</th></tr></thead><tbody>
  ${ui.steps.map((r) => `<tr><td data-l="Started" class="mono">${time(r.started_at)}</td><td data-l="Step">${esc(r.step)}</td><td data-l="Gen" class="num">${r.generation}</td><td data-l="Status"><span class="badge ${r.status === 'ok' ? 'b-ok' : r.status === 'running' ? 'b-run' : 'b-err'}">${esc(r.status)}</span></td><td data-l="Component" class="mono small">${esc(r.component)}</td>
    <td data-l="Output" class="small">${r.error ? `<span style="color:var(--err)">${esc(String(r.error).slice(0, 200))}</span>` : `<details><summary class="note">${esc(Object.keys(r.output || {}).join(', ') || '—')}</summary><pre class="json">${esc(JSON.stringify(r.output, null, 2))}</pre></details>`}</td></tr>`).join('')}
  </tbody></table></div><h3>Events</h3><ul class="tl" style="margin-top:6px">${ui.caseEvents.map(evRow).join('')}</ul>`;
}

// ---------------- Evaluation ----------------
function pageEvaluation() {
  const r = ui.evals.find((e) => e.name === ui.evalName);
  const m = r?.metrics || {};
  const head = band(5, 'Evaluation', 'Check whether invoices are read and routed correctly. Compare a saved run with the baseline during a demo, after a model upgrade, or after a change to the rules or the extractor. The gates show whether a bad invoice would still be stopped.',
    ui.evals.length ? `<select id="eval-select" data-act="eval">${ui.evals.map((e) => `<option value="${esc(e.name)}" ${e.name === ui.evalName ? 'selected' : ''}>${esc(e.corpus)} · ${esc((e.extractor || '').split('@')[0])} (${esc(e.name)})</option>`).join('')}</select>` : '');
  if (!r) return head + '<div class="wrap"><div class="empty-state">No reports yet. Run <code>python -m invoiceflow eval</code>.</div></div>';
  const fo = m.field_outcomes_by_field || {};
  const llm = ui.evals.some((e) => /grok|replay/.test(e.extractor || '') && !(e.metrics?.extractor_used && Object.keys(e.metrics.extractor_used).join() === 'heuristic'));
  return head + `<div class="wrap stack-y">
    ${llm ? '' : `<div class="banner info"><span class="ic">${icon('info')}</span><b>No live LLM run yet</b><span>These numbers are the heuristic baseline. Run <code>make eval-llm</code> with XAI_API_KEY set to add the Grok extractor's report and its changes against this baseline.</span></div>`}
    <div class="metric-grid">
      <div class="kpi"><div class="v">${esc(m.decision_accuracy || m.route_accuracy || '—')}</div><div class="l">Decisions correct (route + reason codes)</div></div>
      <div class="kpi"><div class="v">${esc((m.field_accuracy || '').split(' ')[0] || '—')}</div><div class="l">Fields correct ${esc((m.field_accuracy || '').split(' ')[1] || '')}</div></div>
      <div class="kpi ${(m.confidently_wrong_fields || []).length ? 'attn' : 'good'}"><div class="v">${(m.confidently_wrong_fields || []).length}</div><div class="l">Confidently wrong fields</div></div>
      <div class="kpi"><div class="v">${esc(m.stp_rate?.split(' ')[0] || '—')}</div><div class="l">Straight-through ${esc(m.stp_rate?.split(' ').slice(1).join(' ') || '')}</div></div>
      <div class="kpi"><div class="v">${m.fallbacks ?? 0}</div><div class="l">Extractor fallbacks</div></div>
    </div>
    <section class="card"><div class="hd"><h2>Gates</h2><span class="muted small">CI fails if any is false · ${esc(r.extractor || '')} · ${esc(r.ruleset || '')}</span></div><div class="bd stack-y">${Object.entries(r.gates || {}).map(([g, ok]) => `<div class="gate ${ok ? 'ok' : 'bad'}">${icon(ok ? 'check' : 'x', 16)} ${esc(g.replace(/_/g, ' '))}</div>`).join('')}
      ${(m.false_auto_submits_known_gaps || []).length ? `<p class="small">Documented known gaps: ${m.false_auto_submits_known_gaps.map((x) => `<span class="hold fatal">${esc(x)}</span>`).join(' ')}</p>` : ''}</div></section>
    ${r.changes ? `<section class="card"><div class="hd"><h2>Changes vs ${esc(r.changes.against)}</h2><span class="muted small">field accuracy ${r.changes.field_accuracy_delta_pts >= 0 ? '+' : ''}${r.changes.field_accuracy_delta_pts} pts</span></div><div class="bd">${r.changes.decisions.length || r.changes.fields.length ? `<div class="tblw"><table><thead><tr><th>Test case</th><th>What</th><th>Before</th><th>After</th><th>Effect</th></tr></thead><tbody>${[...r.changes.decisions.map((d) => ({ ...d, what: 'decision' })), ...r.changes.fields.map((x) => ({ ...x, what: x.field }))].map((d) => `<tr><td class="mono">${esc(d.tc || d.file)}</td><td>${esc(d.what)}</td><td class="small">${esc(d.before)}</td><td class="small">${esc(d.after)}</td><td><span class="badge ${d.effect === 'fixed' ? 'b-ok' : ['regressed', 'riskier'].includes(d.effect) ? 'b-err' : ''}">${esc(d.effect)}</span></td></tr>`).join('')}</tbody></table></div>` : '<p class="small muted">No decision or field changes.</p>'}</div></section>` : ''}
    <section class="card"><div class="hd"><h2>Field accuracy by field</h2></div><div class="bd funnel">${Object.entries(fo).map(([f, c]) => { const t = (c.correct || 0) + (c.wrong || 0) + (c.missing || 0) || 1; return `<div class="r"><span class="mono small">${esc(f)}</span><div class="bar"><span class="ok" style="width:${(100 * (c.correct || 0)) / t}%"></span></div><span class="num">${c.correct || 0}/${t}</span></div>`; }).join('') || '<p class="small muted">Not in this report.</p>'}
      <p class="note" style="margin-top:8px">Wrong and missing are counted separately: abstaining (missing) sends the field to a person; a confidently wrong value would not.</p></div></section>
    <section class="card"><div class="hd"><h2>Per test case</h2></div><div class="tblw"><table class="stack"><thead><tr><th>Test case</th><th>Requirement</th><th>Expected</th><th>First decision</th><th>Reason codes</th><th>Decision</th><th>Field errors</th></tr></thead><tbody>
      ${(r.documents || []).map((d) => `<tr><td data-l="Test case" class="mono">${esc(d.tc || d.file)}</td><td data-l="Req" class="small">${esc((d.req || []).join(', '))}</td><td data-l="Expected">${routeBadge(d.expected)}${(d.expected_codes || []).length ? `<div class="note">${esc(d.expected_codes.join(', '))}</div>` : ''}</td><td data-l="Actual">${routeBadge(d.actual)}</td><td data-l="Codes" class="small">${esc((d.codes || []).join(', ') || '—')}</td>
        <td data-l="Decision">${d.decision_ok ?? d.ok ? '<span class="badge b-ok">Pass</span>' : (m.false_auto_submits_known_gaps || []).includes(d.tc) ? '<span class="badge b-warn">Known gap</span>' : '<span class="badge b-err">Fail</span>'}</td><td data-l="Field errors" class="small">${esc(Object.entries(d.fields || {}).filter(([, v]) => v.status !== 'correct').map(([k, v]) => `${k} ${v.status}: got ${v.got ?? '∅'}, want ${v.want}`).join('; ') || '—')}</td></tr>`).join('')}
    </tbody></table></div></section>
  </div>`;
}

// ---------------- Rules and routing ----------------
function pageControls() {
  const c = ui.cfg; const byRoute = {};
  for (const [code, route] of Object.entries(c.route_by_code)) (byRoute[route] ||= []).push(code);
  return band(6, 'Rules and routing', 'The deterministic core, read live from the engine: thresholds, every registered rule with its version, how reason codes map to review queues, and who may approve what.') + `
  <div class="wrap stack-y">
    <div class="metric-grid">
      <div class="kpi"><div class="v">${c.thresholds.confidence}</div><div class="l">Confidence threshold</div></div>
      <div class="kpi"><div class="v">±${esc(c.thresholds.rounding)}</div><div class="l">Totals rounding tolerance</div></div>
      <div class="kpi"><div class="v">${Number(c.thresholds.price_variance) * 100}%</div><div class="l">Unit-price variance</div></div>
      <div class="kpi"><div class="v mono" style="font-size:18px">${esc(c.ruleset_version)}</div><div class="l">Ruleset version</div></div>
    </div>
    <section class="card"><div class="hd"><h2>Routing: reason code → review queue</h2><span class="muted small">most fundamental first</span></div><div class="tblw"><table class="stack"><thead><tr><th>Priority</th><th>Route</th><th>Reason codes</th></tr></thead><tbody>
      ${c.route_priority.map((r, i) => `<tr><td data-l="Priority" class="num">${i + 1}</td><td data-l="Route">${routeBadge(r)}</td><td data-l="Codes">${(byRoute[r] || []).map(codeChip).join(' ')}</td></tr>`).join('')}
      <tr><td data-l="Priority" class="num">—</td><td data-l="Route">${routeBadge('AUTO_SUBMIT')}</td><td data-l="Codes" class="small">No open issue and no human input. With human input: ${routeBadge('SUBMIT_AFTER_REVIEW')}</td></tr></tbody></table></div></section>
    <section class="card"><div class="hd"><h2>Roles</h2></div><div class="tblw"><table class="stack"><thead><tr><th>User</th><th>Role</th><th>May correct and verify</th><th>Approval rank</th></tr></thead><tbody>${c.users.map((u) => `<tr><td data-l="User">${esc(u.name)} <span class="mono small">${esc(u.user_id)}</span></td><td data-l="Role">${ROLE[u.role] || esc(u.role)}</td><td data-l="Edit">${['ap_specialist', 'ap_manager'].includes(u.role) ? 'Yes' : 'No'}</td><td data-l="Rank" class="num">${c.role_rank[u.role]}</td></tr>`).join('')}</tbody></table></div><div class="bd"><p class="note">An exception is approvable by its rule's minimum role or higher. Approvals are fingerprinted: any later change to the invoice voids them.</p></div></section>
    <section class="card"><div class="hd"><h2>Rule catalog</h2><span class="muted small">${ui.rules.length} rules</span></div><div class="tblw"><table class="stack"><thead><tr><th>Rule</th><th>Version</th><th>Checks</th></tr></thead><tbody>${ui.rules.map((r) => `<tr><td data-l="Rule" class="mono">${esc(r.id)}</td><td data-l="Version" class="mono small">${esc(r.version)}</td><td data-l="Checks">${esc(r.description)}</td></tr>`).join('')}</tbody></table></div></section>
  </div>`;
}

// ---------------- Enterprise data ----------------
function pageEnterprise() {
  const E = ui.ent; const tabs = [['suppliers', 'Supplier Master'], ['pos', 'Purchase orders'], ['registry', 'Invoice registry'], ['p2p', 'P2P invoices']];
  let body = '';
  if (ui.entTab === 'suppliers') body = `<div class="tblw"><table class="stack"><thead><tr><th>Id</th><th>Legal name</th><th>Aliases</th><th>Tax id</th><th>Status</th><th>Entities</th><th>Terms</th><th>Bank</th></tr></thead><tbody>${E.suppliers.map((s) => `<tr><td data-l="Id" class="mono">${esc(s.supplier_id)}</td><td data-l="Name">${esc(s.legal_name)}</td><td data-l="Aliases" class="small">${esc((s.aliases || []).join(', '))}</td><td data-l="Tax id" class="mono">${esc(s.tax_id)}</td><td data-l="Status"><span class="badge ${s.status === 'active' ? 'b-ok' : 'b-err'}">${esc(s.status)}</span></td><td data-l="Entities">${esc((s.legal_entities || []).join(', '))}</td><td data-l="Terms">${esc(s.payment_terms)}</td><td data-l="Bank" class="mono small">${esc(s.bank_account_masked || '')}</td></tr>`).join('')}</tbody></table></div>`;
  if (ui.entTab === 'pos') body = E.pos.map((po) => `<div style="margin-bottom:16px"><div class="row"><b class="mono">${esc(po.po_number)}</b><span class="badge ${po.status === 'open' ? 'b-ok' : 'b-err'}">${esc(po.status)}</span><span class="small">${esc(po.supplier_id)} · ${esc(po.legal_entity)} · ${esc(po.currency)}</span><span class="sp"></span><span class="small">Remaining ${money(po.remaining_balance, po.currency)}</span></div>
    <div class="tblw"><table class="stack"><thead><tr><th>Line</th><th>Description</th><th class="num">Qty</th><th class="num">Unit price</th></tr></thead><tbody>${(po.line_items || []).map((l) => `<tr><td data-l="Line">${esc(l.line)}</td><td data-l="Description">${esc(l.description)}</td><td data-l="Qty" class="num">${esc(l.quantity)}</td><td data-l="Unit price" class="num">${money(l.unit_price)}</td></tr>`).join('')}</tbody></table></div></div>`).join('');
  if (ui.entTab === 'registry') body = `<div class="tblw"><table class="stack"><thead><tr><th>Duplicate key</th><th>Date</th><th class="num">Amount</th><th>Status</th><th>Downstream</th><th>Case</th></tr></thead><tbody>${E.registry.map((r) => `<tr><td data-l="Key" class="mono small">${esc(`${r.supplier_id}|${r.legal_entity}|${r.invoice_number_normalized}`)}</td><td data-l="Date">${esc(r.invoice_date || '')}</td><td data-l="Amount" class="num">${money(r.amount)}</td><td data-l="Status"><span class="badge ${r.status === 'SUBMITTED' ? 'b-ok' : ''}">${esc(r.status)}</span></td><td data-l="Downstream" class="mono">${esc(r.downstream_ref || '—')}</td><td data-l="Case">${r.case_id ? `<a href="#case-${esc(r.case_id)}" class="mono">${esc(r.case_id)}</a>` : 'seed'}</td></tr>`).join('') || '<tr><td colspan="6" class="empty">Empty</td></tr>'}</tbody></table></div>`;
  if (ui.entTab === 'p2p') { const keys = {}; for (const i of E.p2p) { const k = `${i.supplier_id}|${i.legal_entity}|${i.invoice_number_normalized}`; keys[k] = (keys[k] || 0) + 1; } const d = Object.values(keys).filter((n) => n > 1).length;
    body = `<div class="banner ${d ? 'err' : 'ok'}" style="margin-bottom:12px"><span class="ic">${icon(d ? 'alert' : 'check')}</span><b>${d ? `${d} duplicate key(s) in P2P` : 'No duplicate invoices in P2P'}</b><span>${E.p2p.length} invoice(s) created.</span></div>
    <div class="tblw"><table class="stack"><thead><tr><th>P2P id</th><th>Invoice key</th><th>Status</th><th>Created</th></tr></thead><tbody>${E.p2p.map((i) => `<tr><td data-l="P2P id" class="mono">${esc(i.p2p_id)}</td><td data-l="Key" class="mono small">${esc(`${i.supplier_id}|${i.legal_entity}|${i.invoice_number_normalized}`)}</td><td data-l="Status">${esc(i.status)}</td><td data-l="Created" class="mono">${dt(i.created_at)}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">Nothing submitted yet</td></tr>'}</tbody></table></div>`; }
  return band(8, 'Enterprise data', 'The mock systems of record. Invoice Flow reads them; it changes P2P only through the submission step, and the registry only through its claims.') + `
  <div class="wrap"><section class="card"><div class="tabs">${tabs.map(([id, l]) => `<button class="${ui.entTab === id ? 'on' : ''}" data-act="ent-tab" data-tab="${id}">${l}</button>`).join('')}</div><div class="bd">${body}</div></section></div>`;
}

// ---------------- Audit trail ----------------
function pageAudit() {
  const a = ui.audit; const q = a.q.toLowerCase();
  const ev = ui.events.filter((e) => (!a.caseId || e.case_id === a.caseId) && (!a.actor || e.actor_type === a.actor) && (!q || `${e.type} ${JSON.stringify(e.payload)}`.toLowerCase().includes(q))).slice().reverse();
  const ids = [...new Set(ui.events.map((e) => e.case_id).filter(Boolean))];
  return band(9, 'Audit trail', 'Append-only events from the store: intake, every step, every rule outcome, every human action with identity, role and reason.') + `
  <div class="wrap"><section class="card"><div class="hd"><div class="row" style="width:100%">
    <div class="field" style="min-width:140px"><label for="au-case">Case</label><select id="au-case" data-act="audit" data-k="caseId"><option value="">All</option>${ids.map((c) => `<option ${a.caseId === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></div>
    <div class="field" style="min-width:140px"><label for="au-actor">Actor</label><select id="au-actor" data-act="audit" data-k="actor">${[['', 'All'], ['system', 'System'], ['human', 'People']].map(([v, l]) => `<option value="${v}" ${a.actor === v ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
    <div class="field" style="flex:1;min-width:200px"><label for="au-q">Search</label><input type="text" id="au-q" data-act="audit" data-k="q" value="${esc(a.q)}" placeholder="e.g. approval, field_corrected, fallback"></div><span class="small muted" style="align-self:end">${ev.length} of last ${ui.events.length}</span></div></div>
    <div class="tblw"><table class="stack"><thead><tr><th>#</th><th>Time</th><th>Case</th><th>Actor</th><th>Event</th></tr></thead><tbody>${ev.map((e) => `<tr><td data-l="#" class="mono">${e.seq}</td><td data-l="Time" class="mono">${time(e.ts)}</td><td data-l="Case">${e.case_id ? `<a href="#case-${esc(e.case_id)}" class="mono">${esc(e.case_id)}</a>` : '—'}</td><td data-l="Actor">${actorChip(e)}</td><td data-l="Event" class="small">${evSummary(e)}</td></tr>`).join('') || '<tr><td colspan="5" class="empty">No events match</td></tr>'}</tbody></table></div></section></div>`;
}

// ---------------- Early payment discounts ----------------
const dshort = (iso) => { try { return new Date(`${iso}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }); } catch { return fmt(iso); } };
const CUR = { USD: '$', EUR: '€', GBP: '£' };
const cmoney = (v, c) => (num(v) === null ? '—' : `${CUR[c] || ''}${num(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${CUR[c] ? '' : c ? ` ${esc(c)}` : ''}`);
const sumBy = (rows, key) => { const t = {}; for (const r of rows) t[r.currency || '?'] = (t[r.currency || '?'] || 0) + Number(r[key] || 0); return t; };
const sumText = (t) => Object.entries(t).filter(([, v]) => v > 0).map(([c, v]) => cmoney(v, c)).join(' + ') || cmoney(0, 'USD');
const isManager = () => rank(me().role) >= rank('ap_manager');
const pct = (r) => (r === null || r === undefined ? '—' : `${Math.round(r * 100)}%`);
function dueBadge(d) {
  if (d.days_left <= 0) return '<span class="badge b-err">Expires today</span>';
  return `<span class="badge ${d.days_left <= 3 ? 'b-warn' : 'b-info'}">${d.days_left} day${d.days_left === 1 ? '' : 's'} left</span>`;
}
function discountStatusBadge(s) {
  return `<span class="badge ${({ CLAIMED: 'b-ok', MISSED: 'b-err', OPEN: 'b-info', VOID: '' })[s] || ''}">${esc(({ CLAIMED: 'Claimed', MISSED: 'Missed', OPEN: 'Open', VOID: 'Void' })[s] || s)}</span>`;
}
async function loadDisc() {
  const D = ui.disc;
  const [queue, summary, opps, insights] = await Promise.all([
    api(`/discounts/queue?scope=${D.scope}`), api('/discounts/summary'), api('/discounts/opportunities').catch(() => []),
    api(`/discounts/insights${D.week ? `?week=${encodeURIComponent(D.week)}` : ''}`)]);
  Object.assign(D, { queue, summary, opps, insights });
}
function pageEarlyPayment() {
  const D = ui.disc; const tabs = [['queue', 'Priority queue'], ['results', 'Results'], ['insights', 'Insights']];
  // The tab bodies read D.queue, which is null until loadDisc() has run. Build them only once it has loaded.
  const body = D.queue ? ({ queue: discQueue, results: discResults, insights: discInsights })[D.tab]() : '';
  const first = D.queue?.items?.find((i) => i.awaiting_review);
  return band(11, 'Early payment discounts', 'Invoices with terms like 2/10 Net 30 where paying early saves money: what to pay by when, what it saves, what was claimed, what was missed, and why.',
    `<button class="btn" data-act="refresh">${icon('refresh', 16)} Refresh</button>${first ? `<a class="btn btn-primary" href="#case-${esc(first.case_id)}?queue=early&focus=today">${icon('play', 16)} Start priority queue</a>` : ''}`) + `
  <div class="wrap"><section class="card"><div class="tabs" role="tablist">${tabs.map(([id, l]) => `<button role="tab" class="${D.tab === id ? 'on' : ''}" data-act="disc-tab" data-tab="${id}">${l}</button>`).join('')}</div><div class="bd stack-y">${D.queue ? body : '<div class="empty-state"><span class="spin"></span> Loading…</div>'}</div></section></div>`;
}
function discQueue() {
  const D = ui.disc; const q = D.queue; const items = q.items; const today = items.filter((i) => i.days_left <= 0);
  const tot = q.totals || {};
  const full = sumBy(items, 'full_amount'); const pay = sumBy(items, 'discounted_amount'); const save = sumBy(items, 'savings');
  return `
    <div class="row" style="justify-content:space-between;align-items:end">
      <div class="field" style="min-width:260px"><label for="disc-scope">Show</label><select id="disc-scope" data-act="disc-scope">
        <option value="review" ${D.scope === 'review' ? 'selected' : ''}>Awaiting review (the specialist's priority queue)</option>
        <option value="all" ${D.scope === 'all' ? 'selected' : ''}>Every open discount, including submitted invoices not yet paid</option></select></div>
      <span class="small muted">As of ${esc(q.as_of)} · most urgent first: expiring today, then fewest days left, then biggest saving</span></div>
    <div class="kpis">
      <div class="kpi"><div class="v">${items.length}</div><div class="l">Open discounts</div></div>
      <div class="kpi attn"><div class="v">${today.length}</div><div class="l">Expiring today · ${esc(sumText(sumBy(today, 'savings')))}</div></div>
      <div class="kpi good"><div class="v" style="font-size:22px">${esc(sumText(save))}</div><div class="l">Available savings</div></div>
      <div class="kpi"><div class="v" style="font-size:22px">${esc(sumText(full))}</div><div class="l">Full amount of these invoices</div></div>
    </div>
    ${items.length ? `<div class="tblw"><table class="stack"><thead><tr><th>#</th><th>Invoice</th><th>Supplier</th><th>Terms</th><th>Pay by</th><th class="num">Full amount</th><th class="num">Pay if early</th><th class="num">Savings</th><th>Stage</th><th></th></tr></thead><tbody>
      ${items.map((i) => `<tr class="click" data-act="open-queue-case" data-id="${esc(i.case_id)}"><td data-l="#" class="num">${i.position}</td>
        <td data-l="Invoice"><span class="mono nowrap">${esc(i.invoice_number || '—')}</span><div class="note mono">${esc(i.case_id)}</div></td>
        <td data-l="Supplier">${esc(i.supplier_name || i.supplier_id || '—')}<div class="note mono">${esc(i.legal_entity || '')}</div></td>
        <td data-l="Terms" class="small">${esc(i.terms_raw)}</td>
        <td data-l="Pay by">${esc(dshort(i.deadline))} ${dueBadge(i)}</td>
        <td data-l="Full amount" class="num">${cmoney(i.full_amount, i.currency)}</td>
        <td data-l="Pay if early" class="num"><b>${cmoney(i.discounted_amount, i.currency)}</b></td>
        <td data-l="Savings" class="num"><span class="saving">${cmoney(i.savings, i.currency)}</span><div class="note">${esc(i.discount_pct)}%</div></td>
        <td data-l="Stage" class="small">${i.awaiting_review ? `${routeBadge(i.route)}<div class="row" style="margin-top:4px">${(i.reasons || []).map(codeChip).join('')}</div>` : esc(i.stage)}</td>
        <td><a class="btn btn-sm" href="#case-${esc(i.case_id)}?queue=early">Review</a></td></tr>`).join('')}
      </tbody><tfoot><tr class="totals"><td></td><td colspan="4">Total · ${items.length} invoice${items.length === 1 ? '' : 's'}</td><td class="num">${esc(sumText(full))}</td><td class="num">${esc(sumText(pay))}</td><td class="num"><span class="saving">${esc(sumText(save))}</span></td><td colspan="2"></td></tr></tfoot></table></div>`
    : `<div class="empty">${D.scope === 'review' ? 'No invoice awaiting review has an open early-payment discount.' : 'No open early-payment discounts.'}</div>`}
    ${slackCard()}`;
}
function slackCard() {
  const D = ui.disc; const p = D.preview;
  return `<section class="card"><div class="hd"><h2>Slack digests</h2><span class="muted small">Daily to the AP specialists, weekly to the AP manager</span><span class="sp"></span>
      <button class="btn btn-sm" data-act="disc-preview" data-kind="daily">Preview daily</button><button class="btn btn-sm" data-act="disc-preview" data-kind="weekly">Preview weekly</button>
      <button class="btn btn-sm" data-act="disc-send" data-kind="daily">${lockIf(isManager())}Send daily now</button><button class="btn btn-sm" data-act="disc-send" data-kind="weekly">${lockIf(isManager())}Send weekly now</button></div>
    <div class="bd">${p ? (p.empty ? `<p class="muted small">Nothing to send for ${esc(p.period)}: no invoice awaiting review has an open discount.</p>`
      : `<div class="small muted" style="margin-bottom:6px">Preview of the ${esc(p.digest)} message (${esc(p.digest === 'daily' ? '#ap-discounts' : '#ap-managers')})</div><pre class="slack">${esc(p.digest_text)}</pre>`)
      : '<p class="muted small">The morning message lists these discounts with a button that opens the queue above, starting with what expires today. The weekly report goes to the AP manager with the totals below and the patterns from the Insights tab.</p>'}</div></section>`;
}
function discResults() {
  const D = ui.disc; const s = D.summary; const cur = Object.entries(s.by_currency); const sup = s.by_supplier;
  const payable = (D.opps || []).filter((o) => o.source === 'case' && o.case_state === 'SUBMITTED' && !o.paid_date && ['OPEN', 'MISSED'].includes(o.status));
  const done = (D.opps || []).filter((o) => ['CLAIMED', 'MISSED'].includes(o.status)).sort((a, b) => (b.paid_date || b.deadline).localeCompare(a.paid_date || a.deadline)).slice(0, 12);
  const u = me(); const may = canEdit();
  return `
    ${cur.length ? `<section class="card"><div class="hd"><h2>Running totals</h2><span class="muted small">Since the start · per currency · capture rate is claimed ÷ (claimed + missed) by value</span></div><div class="tblw"><table class="stack"><thead><tr><th>Currency</th><th class="num">Claimed</th><th class="num">Missed</th><th class="num">Capture rate</th><th class="num">Still open</th></tr></thead><tbody>
      ${cur.map(([c, v]) => `<tr><td data-l="Currency"><b>${esc(c)}</b></td><td data-l="Claimed" class="num"><span class="saving">${cmoney(v.claimed, c)}</span> <span class="note">${v.claimed_count} invoice${v.claimed_count === 1 ? '' : 's'}</span></td><td data-l="Missed" class="num"><b style="color:var(--err)">${cmoney(v.missed, c)}</b> <span class="note">${v.missed_count} invoice${v.missed_count === 1 ? '' : 's'}</span></td><td data-l="Capture rate" class="num">${pct(v.capture_rate)}</td><td data-l="Still open" class="num">${cmoney(v.open_savings, c)} <span class="note">${v.open_count}</span></td></tr>`).join('')}</tbody></table></div></section>`
    : `<div class="banner info"><span class="ic">${icon('info')}</span><b>No claimed or missed discounts yet</b><span>An outcome is recorded when a submitted invoice is paid, or when its discount window closes unpaid.<button class="btn btn-sm" data-act="disc-seed">Load demo history</button></span></div>`}
    <section class="card"><div class="hd"><h2>Record a payment</h2><span class="sp"></span><span class="small muted">Acting as ${esc(u.name)} · ${ROLE[u.role] || esc(u.role)}${may ? '' : ' (AP Specialist or above)'}</span></div><div class="bd">
      ${payable.length ? `<form class="form" data-act="disc-pay"><div class="two">
        <div class="field"><label for="pay-case">Invoice (submitted to P2P, not yet paid)</label><select id="pay-case" name="case" data-draft="pay-case">${payable.map((o) => `<option value="${esc(o.case_id)}" ${draft('pay-case') === o.case_id ? 'selected' : ''}>${esc(o.invoice_number || o.case_id)} · ${esc(o.supplier_name || o.supplier_id)} · ${cmoney(o.full_amount, o.currency)} · ${o.status === 'OPEN' ? `pay by ${esc(dshort(o.deadline))}` : 'discount expired'}</option>`).join('')}</select></div>
        <div class="field"><label for="pay-date">Paid on</label><input type="date" id="pay-date" name="paid_date" data-draft="pay-date" value="${esc(draft('pay-date', D.queue.as_of))}" required></div></div>
        <div class="field"><label for="pay-amount">Amount paid (leave empty: the discounted amount if paid in time, otherwise the full amount)</label><input type="text" id="pay-amount" name="amount_paid" data-draft="pay-amount" value="${esc(draft('pay-amount'))}" placeholder="e.g. 423.36"></div>
        <div class="row end"><button class="btn btn-primary">${lockIf(may)}Record payment</button></div></form>`
      : '<p class="muted small">No submitted invoice is waiting for a payment record.</p>'}</div></section>
    <section class="card"><div class="hd"><h2>By vendor</h2><span class="muted small">Claimed and missed since the start · worst first</span></div>
      ${sup.length ? `<div class="tblw"><table class="stack"><thead><tr><th>Supplier</th><th class="num">Discounts</th><th class="num">Claimed</th><th class="num">Missed</th><th>Miss rate</th><th class="num">Saved</th><th class="num">Lost</th></tr></thead><tbody>
        ${sup.map((r) => `<tr><td data-l="Supplier">${esc(r.supplier_name || r.supplier_id)}<div class="note mono">${esc(r.supplier_id)} · ${esc(r.currency)}</div></td><td data-l="Discounts" class="num">${r.opportunities}</td><td data-l="Claimed" class="num">${r.claimed_count}</td><td data-l="Missed" class="num">${r.missed_count}</td>
          <td data-l="Miss rate"><div class="meter ${r.miss_rate >= 0.5 ? 'bad' : ''}"><span style="width:${Math.round((r.miss_rate || 0) * 100)}%"></span></div><span class="small">${pct(r.miss_rate)}</span></td>
          <td data-l="Saved" class="num">${cmoney(r.claimed, r.currency)}</td><td data-l="Lost" class="num"><b>${cmoney(r.missed, r.currency)}</b></td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No outcomes yet.</div>'}</section>
    <section class="card"><div class="hd"><h2>Recent outcomes</h2></div>
      ${done.length ? `<div class="tblw"><table class="stack"><thead><tr><th>Invoice</th><th>Supplier</th><th>Pay-by</th><th>Paid</th><th>Outcome</th><th class="num">Saved</th><th class="num">Lost</th></tr></thead><tbody>
        ${done.map((o) => `<tr><td data-l="Invoice"><span class="mono">${esc(o.invoice_number || o.case_id)}</span><div class="note mono">${o.source === 'case' ? `<a href="#case-${esc(o.case_id)}">${esc(o.case_id)}</a>` : `${esc(o.case_id)} · history`}</div></td><td data-l="Supplier">${esc(o.supplier_name || o.supplier_id)}</td><td data-l="Pay-by">${esc(dshort(o.deadline))}</td><td data-l="Paid">${o.paid_date ? esc(dshort(o.paid_date)) : '<span class="muted">never</span>'}</td><td data-l="Outcome">${discountStatusBadge(o.status)}</td><td data-l="Saved" class="num">${cmoney(o.realized_savings, o.currency)}</td><td data-l="Lost" class="num">${cmoney(o.missed_amount, o.currency)}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">None yet.</div>'}</section>`;
}
function discInsights() {
  const D = ui.disc; const r = D.insights; const mgr = isManager();
  const weeks = [...new Set([r?.week_key, ...(r?.available_weeks || [])].filter(Boolean))];
  const head = `<div class="row" style="justify-content:space-between;align-items:end">
    <div class="field" style="min-width:180px"><label for="disc-week">Week</label><select id="disc-week" data-act="disc-week">${weeks.map((w) => `<option ${w === r?.week_key ? 'selected' : ''}>${esc(w)}</option>`).join('')}</select></div>
    <button class="btn" data-act="disc-refresh-insights">${lockIf(mgr)}${icon('refresh', 16)} ${r?.insights ? 'Regenerate' : 'Generate'} insights</button></div>`;
  if (!r?.insights) return `${head}<div class="empty">No insights generated for ${esc(r?.week_key || 'this week')} yet. They are created with the weekly report, or by an AP manager with Generate.</div>`;
  const src = r.source === 'llm' ? `<span class="chip src-ai">Grok · ${esc(r.model || '')}</span>` : '<span class="chip src-det">Rule-based</span>';
  return `${head}
    <div class="small muted">Generated ${esc(dt(r.generated_at))} · as of ${esc(r.as_of)} · ${r.rows_considered} claimed or missed discounts in the last 90 days · ${src}.
      ${r.source === 'llm' ? 'Grok proposes each pattern and its wording; every number below is recomputed by Invoice Flow from the data. Only de-identified outcome codes are sent to the model.' : 'The language model was not used for this run (no key, an error, or nothing it proposed held up). These patterns come from rules over the same data; see the notes below.'}</div>
    ${r.insights.length ? r.insights.map((i) => insightCard(i)).join('') : '<div class="empty">No pattern: no supplier, route or entity is consistently missing its discounts.</div>'}
    ${r.notes?.length ? `<details class="small"><summary>${r.notes.length} note${r.notes.length === 1 ? '' : 's'} from verification</summary><ul>${r.notes.map((n) => `<li>${esc(n)}</li>`).join('')}</ul></details>` : ''}`;
}
function insightCard(i) {
  const e = i.evidence; const lost = Object.entries(e.missed).map(([c, v]) => cmoney(v, c)).join(' + ') || '—';
  const chips = Object.entries(i.filter).filter(([, v]) => v).map(([k, v]) => `<span class="chip src-doc">${esc(k.replace('_', ' '))}: ${esc(v)}</span>`).join(' ');
  const cases = (e.case_ids || []).filter((c) => /^C\d+/.test(c)).slice(0, 6);
  return `<article class="insight ${esc(i.severity)}"><div class="row"><span class="badge ${i.severity === 'high' ? 'b-err' : i.severity === 'medium' ? 'b-warn' : 'b-info'}">${esc(i.severity)}</span>
      <h3>${esc(i.title)}</h3><span class="sp"></span>${i.source === 'llm' ? '<span class="chip src-ai">Grok</span>' : '<span class="chip src-det">Rules</span>'}</div>
    <p>${esc(i.narrative)}</p>
    <div class="evidence"><b>${e.missed_count} of ${e.matched}</b> missed · <b>${esc(lost)}</b> lost${e.current_miss_streak ? ` · <b>${e.current_miss_streak}</b> missed in a row` : ''}${e.median_days_in_review !== null && e.median_days_in_review !== undefined ? ` · typically ${esc(e.median_days_in_review)} days in review` : ''}${e.median_window_used_pct !== null && e.median_window_used_pct !== undefined ? ` · invoices arrive with ${esc(e.median_window_used_pct)}% of the window gone` : ''}</div>
    <p class="action"><b>Next step:</b> ${esc(i.recommended_action)}</p>
    <div class="row">${chips}${cases.map((c) => `<a class="mono small" href="#case-${esc(c)}">${esc(c)}</a>`).join(' ')}</div></article>`;
}
// The discount of the case on screen, and the queue controls when the case was opened from the queue or from Slack.
function discountBanner() {
  const d = ui.caseDisc; const k = ui.kase; if (!d) return '';
  let body;
  if (d.status === 'OPEN') {
    const kind = d.days_left <= 0 ? 'err' : d.days_left <= 3 ? 'warn' : 'info';
    body = `<div class="banner ${kind}"><span class="ic">${icon('clock')}</span><b>Early-payment discount ${esc(d.terms_raw)}: ${d.days_left <= 0 ? 'expires today' : `pay by ${esc(dshort(d.deadline))} (${d.days_left} day${d.days_left === 1 ? '' : 's'} left)`}</b>
      <span>Paying ${cmoney(d.discounted_amount, d.currency)} instead of ${cmoney(d.full_amount, d.currency)} saves <b>${cmoney(d.savings, d.currency)}</b> (${esc(d.discount_pct)}%). ${k.state === 'AWAITING_REVIEW' ? 'Finish the review first: the discount never changes what is approved.' : `${esc(d.stage)}.`}</span></div>`;
  } else if (d.status === 'CLAIMED') body = `<div class="banner ok"><span class="ic">${icon('check')}</span><b>Discount claimed</b><span>Paid ${cmoney(d.amount_paid, d.currency)} on ${esc(dshort(d.paid_date))}, saving ${cmoney(d.realized_savings, d.currency)}.</span></div>`;
  else if (d.status === 'MISSED') body = `<div class="banner warn"><span class="ic">${icon('alert')}</span><b>Discount missed</b><span>${d.paid_date ? `Paid ${esc(dshort(d.paid_date))}, after the ${esc(dshort(d.deadline))} deadline` : `Not paid by the ${esc(dshort(d.deadline))} deadline`}: ${cmoney(d.missed_amount, d.currency)} not saved.</span></div>`;
  else return '';
  return body + queueNav();
}
function queueNav() {
  if (!ui.queueMode) return '';
  const items = ui.disc.queueReview?.items || []; const id = ui.kase.id;
  const i = items.findIndex((x) => x.case_id === id);
  const prev = i > 0 ? items[i - 1] : null; const next = i >= 0 ? items[i + 1] : items[0];
  const link = (t, c, label) => (c ? `<a class="btn btn-sm" href="#case-${esc(c.case_id)}?queue=early">${label}</a>` : `<span class="btn btn-sm" aria-disabled="true" style="opacity:.5">${label}</span>`);
  return `<div class="queuenav"><b>Discount priority queue</b><span class="muted small">${i >= 0 ? `${i + 1} of ${items.length}` : `this invoice has left the queue · ${items.length} still waiting`}</span><span class="sp"></span>${link('prev', prev, `${icon('back', 14)} Previous`)}${link('next', next, i >= 0 ? 'Next' : 'Next in queue')}<a class="btn btn-sm" href="#early-payment">Exit queue</a></div>`;
}

// ---------------- Design system ----------------
function pageDesign() {
  const sw = (n, v, use) => `<div class="swatch"><span style="background:var(${v})"></span><div><b>${n}</b> <code>${v}</code><div class="note">${use}</div></div></div>`;
  return band(10, 'Design system', 'Redwood-inspired kit: warm neutrals, a bark shell, textile pattern bands, and a provenance palette for the five lineage layers.') + `
  <div class="wrap stack-y"><div class="grid g3">
    <section class="card"><div class="hd"><h2>Neutrals and shell</h2></div><div class="bd stack-y">${sw('Page', '--n30', 'Canvas')}${sw('Surface', '--n0', 'Cards, tables')}${sw('Rule', '--n40', 'Borders')}${sw('Ink', '--ink', 'Text')}${sw('Bark', '--bark', 'Header')}${sw('Brand', '--brand', 'Mark only')}</div></section>
    <section class="card"><div class="hd"><h2>Status</h2></div><div class="bd stack-y">${sw('Success', '--ok', 'Submitted, pass')}${sw('Warning', '--warn', 'Review queues')}${sw('Error', '--err', 'Failures, blocked suppliers')}${sw('Info', '--info', 'Running, notes')}<div class="row">${['SUBMITTED', 'AWAITING_REVIEW', 'PROCESSING', 'FAILED'].map(stateBadge).join('')}</div></div></section>
    <section class="card"><div class="hd"><h2>Provenance</h2></div><div class="bd stack-y">${sw('Document', '--p-doc', 'Raw evidence')}${sw('Enterprise', '--p-ent', 'System of record; wins over the document')}${sw('Human', '--p-hum', 'Correction or approval')}<div class="row">${prov('document')}${prov('enterprise')}${prov('human', 'alice')}</div></div></section>
  </div><section class="card"><div class="hd"><h2>Components</h2></div><div class="bd stack-y">
    <div class="row"><button class="btn btn-primary">Primary</button><button class="btn">Secondary</button><button class="btn btn-danger">Destructive</button><button class="btn">${icon('lock', 14)} Needs a role</button></div>
    <div class="row">${Object.keys(ROUTE).map(routeBadge).join(' ')}</div><div class="row">${['PRICE_VARIANCE', 'LOW_CONFIDENCE', 'SUPPLIER_BLOCKED'].map(codeChip).join(' ')} ${Object.keys(OUT).map(outcome).join(' ')} ${conf(0.95)} ${conf(0.86)} ${conf(0.4)}</div>
  </div></section></div>`;
}

// ---------------- events ----------------
async function act(fn, okMsg) {
  try { await fn(); toast(okMsg); } catch (e) { toast(e.message, 'err'); }
  await loadPage();
}
async function sendAll(corpus) {
  const c = ui.corpus.find((x) => x.corpus === corpus); if (!c) return;
  ui.busy = corpus; render();
  let n = 0;
  for (const i of c.items.filter((x) => !x.received)) { try { await post('/corpus/ingest', { corpus, file: i.file }); n++; } catch (e) { toast(`${i.file}: ${e.message}`, 'err'); } }
  ui.busy = null; toast(`Delivered ${n} email(s)`); await loadPage();
}
function route() {
  const [h, qs] = location.hash.replace(/^#/, '').split('?'); const q = new URLSearchParams(qs || '');
  if (h.startsWith('case-')) { const id = h.slice(5); if (ui.caseId !== id) Object.assign(ui, { caseId: id, sel: null, trace: null, tab: 'fields', kase: null, form: null, caseDisc: null }); ui.route = 'case'; ui.queueMode = q.get('queue') === 'early'; }
  else {
    ui.route = ['workspace', 'intake', 'invoices', 'early-payment', 'evaluation', 'controls', 'enterprise', 'audit', 'design'].includes(h) ? h : 'workspace';
    if (ui.route === 'early-payment') {   // deep links from Slack: #early-payment?tab=insights&week=2026-W49&scope=review
      if (['queue', 'results', 'insights'].includes(q.get('tab'))) ui.disc.tab = q.get('tab');
      if (['review', 'all'].includes(q.get('scope'))) ui.disc.scope = q.get('scope');
      if (q.get('week')) ui.disc.week = q.get('week');
    }
  }
  render(); window.scrollTo(0, 0); loadPage();
}
const clearDrafts = (form) => form.querySelectorAll('[data-draft]').forEach((el) => delete ui.drafts[el.dataset.draft]);

document.addEventListener('input', (e) => { const t = e.target; if (t.dataset.draft) ui.drafts[t.dataset.draft] = t.value; if (t.dataset.act === 'audit' && t.tagName === 'INPUT') { ui.audit[t.dataset.k] = t.value; render(); } });
document.addEventListener('change', (e) => {
  const t = e.target;
  if (t.dataset.draft) ui.drafts[t.dataset.draft] = t.value;
  if (t.dataset.act === 'user') { ui.user = t.value; try { localStorage.setItem('if-user', ui.user); } catch { /* ignore */ } toast(`Acting as ${me().name} (${ROLE[me().role] || me().role})`); }
  if (t.dataset.act === 'audit' && t.tagName === 'SELECT') { ui.audit[t.dataset.k] = t.value; render(); }
  if (t.dataset.act === 'eval') { ui.evalName = t.value; render(); }
  if (t.dataset.act === 'disc-scope') { ui.disc.scope = t.value; loadPage(); }
  if (t.dataset.act === 'disc-week') { ui.disc.week = t.value; loadPage(); }
});
document.addEventListener('submit', async (e) => {
  const form = e.target; e.preventDefault();
  const a = form.dataset.act; const fd = Object.fromEntries(new FormData(form)); const id = ui.caseId;
  if (a === 'ask') { const q = (fd.q || '').trim(); if (!q) return; const f = interpret(q); ui.chat.push({ who: 'u', text: q }); if (f.length) ui.filters = f; ui.chat.push({ who: 'a', text: f.length ? `Interpreted as ${f.map((x) => x.label).join(' AND ')}. ${applyFilters(ui.summary).length} case(s).` : 'No filter recognised. Try a state, route, reason code, supplier, currency, amount or test case.' }); delete ui.drafts['ask-q']; render(); return; }
  if (a === 'correct') { await act(() => post(`/cases/${id}/corrections`, { field: fd.field, value: fd.value, reason: fd.reason }), `Corrected ${fd.field}; resumed processing`); clearDrafts(form); return; }
  if (a === 'verify') { await act(() => post(`/cases/${id}/verify`, { reason: fd.reason }), 'Values verified; resumed processing'); clearDrafts(form); return; }
  if (a === 'supplier') { await act(() => post(`/cases/${id}/supplier`, { supplier_id: fd.supplier_id, reason: fd.reason }), `Supplier set to ${fd.supplier_id}; resumed processing`); clearDrafts(form); return; }
  if (a === 'approve') { await act(() => post(`/cases/${id}/approvals`, { code: form.dataset.code, reason: fd.reason }), `${form.dataset.code} approved`); clearDrafts(form); return; }
  if (a === 'retry') { await act(() => post(`/cases/${id}/retry-submission`, { reason: fd.reason }), 'Retry run: P2P was checked first'); clearDrafts(form); return; }
  if (a === 'reject') { await act(() => post(`/cases/${id}/reject`, { reason: fd.reason }), 'Invoice rejected'); clearDrafts(form); return; }
  if (a === 'disc-pay') { await act(async () => { const r = await post(`/cases/${fd.case}/payment`, { paid_date: fd.paid_date, ...(fd.amount_paid ? { amount_paid: fd.amount_paid } : {}) }); ui.caseDisc = r.discount; }, 'Payment recorded'); delete ui.drafts['pay-amount']; return; }
  if (a === 'fault') { await act(() => post('/p2p/faults', { kind: fd.kind, match: fd.match }), `Queued ${fd.kind} for ${fd.match}`); return; }
  if (a === 'upload') {
    const file = form.querySelector('input[type=file]').files[0]; if (!file) return;
    const buf = new Uint8Array(await file.arrayBuffer()); let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
    await act(async () => { const r = await post('/documents', { filename: file.name, content_base64: btoa(bin), sender: fd.sender }); if (r.cases?.[0]) location.hash = `case-${r.cases[0]}`; }, `Uploaded ${file.name}`);
  }
});
document.addEventListener('click', async (e) => {
  const el = e.target.closest('[data-act]'); if (!el || ['SELECT', 'FORM'].includes(el.tagName) || (el.tagName === 'INPUT' && el.type !== 'button')) return;
  const a = el.dataset.act;
  if (a === 'open-case') location.hash = `case-${el.dataset.id}`;
  else if (a === 'open-queue-case') { if (e.target.closest('a')) return; location.hash = `case-${el.dataset.id}?queue=early`; }
  else if (a === 'disc-tab') { ui.disc.tab = el.dataset.tab; render(); }
  else if (a === 'disc-preview') { try { ui.disc.preview = await api(`/discounts/digests/preview?kind=${el.dataset.kind}`); } catch (err) { toast(err.message, 'err'); } render(); }
  else if (a === 'disc-send') { await act(async () => { const r = await post('/discounts/digests/run', { kind: el.dataset.kind, force: true }); if (r.status === 'nothing_to_report') throw new Error('Nothing to send: no invoice awaiting review has an open discount.'); }, `${el.dataset.kind === 'daily' ? 'Daily digest' : 'Weekly report'} sent to Slack (or the configured notifier)`); }
  else if (a === 'disc-refresh-insights') { await act(async () => { await post('/discounts/insights/refresh', {}); ui.disc.week = null; }, 'Insights regenerated'); }
  else if (a === 'disc-seed') { await act(() => post('/discounts/seed-history', {}), 'Demo history loaded'); }
  else if (a === 'tab') { ui.tab = el.dataset.tab; render(); }
  else if (a === 'ent-tab') { ui.entTab = el.dataset.tab; render(); }
  else if (a === 'sel') { ui.sel = el.dataset.path; ui.scrollDoc = true; if (!el.dataset.path.startsWith('lines[')) ui.drafts['cf-field'] = el.dataset.path; render(); }
  else if (a === 'trace') { e.stopPropagation(); try { ui.trace = await api(`/cases/${ui.caseId}/trace/${encodeURIComponent(el.dataset.field)}`); ui.sel = el.dataset.field; ui.scrollDoc = true; } catch (err) { toast(err.message, 'err'); } render(); }
  else if (a === 'close-trace') { ui.trace = null; render(); }
  else if (a === 'toggle-form') { e.preventDefault(); ui.form = ui.form === el.dataset.form ? null : el.dataset.form; render(); }
  else if (a === 'send-one') { el.disabled = true; await act(async () => { const r = await post('/corpus/ingest', { corpus: el.dataset.corpus, file: el.dataset.file }); if (r.cases?.length === 1) location.hash = `case-${r.cases[0]}`; }, `Delivered ${el.dataset.file}`); }
  else if (a === 'send-all') { await sendAll(el.dataset.corpus); }
  else if (a === 'refresh') { await loadPage(); toast('Refreshed'); }
  else if (a === 'sugg') { const q = el.dataset.q; const f = interpret(q); ui.chat.push({ who: 'u', text: q }); if (f.length) ui.filters = f; ui.chat.push({ who: 'a', text: f.length ? `Interpreted as ${f.map((x) => x.label).join(' AND ')}. ${applyFilters(ui.summary).length} case(s).` : 'No filter recognised.' }); render(); }
  else if (a === 'rm-filter') { ui.filters.splice(Number(el.dataset.i), 1); render(); }
  else if (a === 'clear-filters') { ui.filters = []; render(); }
  else if (a === 'toast-x') { ui.toast = null; render(); }
});
window.addEventListener('hashchange', route);
route();
})();
