"use strict";
/* METZ bookkeeping workspace - single-page UI (vanilla JS, no framework, no external requests). */

const $ = (s, r = document) => r.querySelector(s);
const app = $("#app");
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const NF = new Intl.NumberFormat("en-CA", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const money = (v) => (v === null || v === undefined || v === "" ? "—" : NF.format(Number(v)));
const pct = (x) => `${Math.round(Number(x) * 100)}%`;
const toDate = (iso) => new Date(iso + "T00:00:00");
const dshort = (iso) => (iso ? toDate(iso).toLocaleDateString("en-CA", { month: "short", day: "numeric" }) : "—");
const dlong = (iso) => (iso ? toDate(iso).toLocaleDateString("en-CA", { year: "numeric", month: "short", day: "numeric" }) : "—");
const label = (s) => String(s || "").replace(/_/g, " ");
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
function drange(a, b) {
  if (!a) return "";
  const A = toDate(a), B = toDate(b || a);
  const md = { month: "short", day: "numeric" };
  return A.getFullYear() === B.getFullYear()
    ? `${A.toLocaleDateString("en-CA", md)} – ${B.toLocaleDateString("en-CA", md)}, ${B.getFullYear()}`
    : `${dlong(a)} – ${dlong(b)}`;
}

const TENANT = localStorage.getItem("metz_tenant") || (() => {
  const a = new Uint8Array(12); crypto.getRandomValues(a);
  const t = "t-" + Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
  localStorage.setItem("metz_tenant", t); return t;
})();

const S = {
  config: null, run: null, runId: null, tab: "overview", files: [], samples: [], runs: [],
  profile: { business_name: "", owner_name: "", industry: "auto", legal_structure: "corporation", country: "CA", province: "ON", gst_registered: true, cap_threshold: 2500, locations: "", allocation: "sales", supplier_research: true },
  asking: false, factGroup: "all", chartTable: false, evalReport: null,
  txFilter: "all", txSearch: "", jeFilter: "all", docSel: null, showUnused: true, drawer: null, blobs: {}, pollTimer: null, startedAt: 0, memory: [],
};
const PRICES = { "claude-opus-5-5": [4, 20], "claude-sonnet-5-5": [2, 10], "claude-haiku-5-5": [0.1, 0.5], "claude-opus-5": [5, 25], "claude-sonnet-5": [2, 10] };
const METHODS = [
  { key: "rule", label: "Accounting rules", desc: "Deterministic rules written by accountants", match: ["rule"], color: "var(--s1)" },
  { key: "memory", label: "Client memory & history", desc: "Your approved corrections and your past ledger, applied automatically", match: ["memory", "history"], color: "var(--s2)" },
  { key: "transfer", label: "Transfer & invoice match", desc: "Money between your own accounts, customer payments of invoices", match: ["transfer-match", "ar-match"], color: "var(--s3)" },
  { key: "ai", label: "AI, for leftovers", desc: "Claude, only where the layers above could not decide (with web research for unknown suppliers)", match: ["ai", "ai+rule", "ai+research"], color: "var(--s4)" },
  { key: "receipt", label: "Receipt lines + AI", desc: "Itemized receipts, coded line by line", match: ["receipt+ai"], color: "var(--s5)" },
  { key: "other", label: "Human or unresolved", desc: "Decided by a person, or left in suspense", match: ["human", "fallback"], color: "var(--s-neutral)" },
];
const METHOD_LABEL = { rule: "Rule", memory: "Memory", history: "Client history", "transfer-match": "Transfer match", "ar-match": "Invoice payment", ai: "AI", "ai+rule": "AI + rule", "ai+research": "AI + research", "receipt+ai": "Receipt + AI", fallback: "Unresolved", human: "Human" };
const KIND = { bank_statement: "Bank statement", credit_card_statement: "Card statement", receipt: "Receipt", invoice: "Supplier invoice", sales_invoice: "Sales invoice", processor_report: "Payout report", financial_statement: "Financial statement", gl_export: "Ledger export", other: "Other document", duplicate: "Duplicate file", unknown: "—" };
const ORIGIN = { statement: ["From statement", "tag-stmt"], detected: ["Detected in data", ""], policy: ["Policy", "tag-line"], template: ["Industry template", ""], ai_suggested: ["AI suggestion", "tag-ai"], historical: ["Client history", "tag-stmt"] };
const TYPE_ORDER = [["asset", "Assets"], ["liability", "Liabilities"], ["equity", "Equity"], ["revenue", "Revenue"], ["cogs", "Cost of goods sold"], ["expense", "Operating expenses"], ["other_income", "Other income"]];
const PROVINCES = { ON: "Ontario", BC: "British Columbia", AB: "Alberta", QC: "Quebec", NS: "Nova Scotia", NB: "New Brunswick", NL: "Newfoundland and Labrador", PE: "Prince Edward Island", MB: "Manitoba", SK: "Saskatchewan", YT: "Yukon", NT: "Northwest Territories", NU: "Nunavut" };
const STRUCTURES = [["corporation", "Corporation"], ["sole_proprietor", "Sole proprietor"], ["partnership", "Partnership"]];
const STAGE_LABEL = { coa: "Chart of accounts", ingest: "Extract", ai: "AI", ask: "Ask Sol", analysis: "Sol analysis", history: "Client history", research: "Supplier research", settlement: "Payout report", receivable: "Receivable", location: "Location" };
const NAV = [["overview", "Overview", "overview"], ["analysis", "Sol analysis", "sun"], ["documents", "Documents", "files"], ["coa", "Chart of accounts", "layers"], ["transactions", "Transactions", "list"],
  ["review", "Review", "review"], ["journal", "Journal entries", "book"], ["financials", "Financials", "chart"], ["audit", "Audit & cost", "clock"]];

/* ------------------------------------------------------------------ icons (24px line set) */
const IP = {
  plus: '<path d="M12 5v14M5 12h14"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  overview: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
  files: '<path d="M15 2H8a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7z"/><path d="M15 2v5h5"/><path d="M3 7v13a2 2 0 0 0 2 2h10"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
  review: '<path d="m9 11 3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>',
  book: '<path d="M2 4h6a4 4 0 0 1 4 4v13a3 3 0 0 0-3-3H2z"/><path d="M22 4h-6a4 4 0 0 0-4 4v13a3 3 0 0 1 3-3h7z"/>',
  layers: '<path d="m12 2 10 5-10 5L2 7z"/><path d="m2 17 10 5 10-5"/><path d="m2 12 10 5 10-5"/>',
  chart: '<path d="M3 3v18h18"/><path d="M8 17v-4M13 17V8M18 17v-7"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  alert: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
  alertc: '<circle cx="12" cy="12" r="9"/><path d="M12 8v4M12 16h.01"/>',
  xc: '<circle cx="12" cy="12" r="9"/><path d="m15 9-6 6M9 9l6 6"/>',
  checkc: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.2 2.4 2.4 4.6-5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/>',
  minus: '<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/>',
  arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  chev: '<path d="m9 6 6 6-6 6"/>',
  ext: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  receipt: '<path d="M5 2v20l2.3-1.5L9.7 22l2.3-1.5 2.3 1.5 2.4-1.5L19 22V2l-2.3 1.5L14.3 2 12 3.5 9.7 2 7.3 3.5z"/><path d="M9 8h6M9 12h6M9 16h3"/>',
  bank: '<path d="M3 21h18M5 21v-9M9.7 21v-9M14.3 21v-9M19 21v-9"/><path d="M2 9.5 12 3l10 6.5z"/>',
  card: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h4"/>',
  swap: '<path d="m16 3 4 4-4 4"/><path d="M20 7H4"/><path d="m8 21-4-4 4-4"/><path d="M4 17h16"/>',
  bookmark: '<path d="M19 21 12 16l-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/>',
  scale: '<path d="M12 3v18M7 21h10M4 7h16"/><path d="m7 7-3 7a3.2 3.2 0 0 0 6 0z"/><path d="m17 7-3 7a3.2 3.2 0 0 0 6 0z"/>',
  cpu: '<rect x="5" y="5" width="14" height="14" rx="2"/><path d="M9 9h6v6H9zM9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  shieldc: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  msg: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  corner: '<path d="M15 10l5 5-5 5"/><path d="M4 4v7a4 4 0 0 0 4 4h12"/>',
};
const ic = (n, cls = "") => `<svg class="i ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${IP[n] || ""}</svg>`;

/* ------------------------------------------------------------------ API */
async function api(path, { method = "GET", body = null, raw = false } = {}) {
  const headers = { "X-Tenant-Id": TENANT };
  const code = localStorage.getItem("metz_code");
  if (code) headers["X-Access-Code"] = code;
  if (body) headers["Content-Type"] = "application/json";
  const r = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : null });
  if (raw) { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r; }
  let data = null;
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (!r.ok) throw new Error((data && data.error) || `HTTP ${r.status}`);
  return data;
}

function toast(msg, err = false) {
  const t = $("#toast");
  t.innerHTML = `${ic(err ? "alertc" : "checkc")}<span>${esc(msg)}</span>`; t.className = "toast show" + (err ? " err" : "");
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.className = "toast" + (err ? " err" : "")), err ? 6500 : 4000);
}

/* ------------------------------------------------------------------ small renderers */
const SB = { good: "checkc", warning: "alert", serious: "alertc", critical: "xc", info: "info", neutral: "minus" };
const st = (kind, text) => `<span class="b b-${kind}">${ic(SB[kind])}${esc(text)}</span>`;
const method = (m) => `<span class="m m-${esc(String(m).replace("+", "-"))}">${esc(METHOD_LABEL[m] || m)}</span>`;
const meter = (c) => `<span class="meter" data-tip="Calibrated confidence ${pct(c)}"><span class="bar"><span style="width:${Math.max(2, Math.round(c * 100))}%"></span></span><span class="v">${pct(c)}</span></span>`;
const CK = { pass: ["checkc", "good"], warn: ["alert", "warning"], fail: ["xc", "critical"], info: ["info", "info"] };
const ico = (s) => { const [n, k] = CK[s] || ["minus", "neutral"]; return `<span class="si si-${k}">${ic(n)}</span>`; };
function acct(code) {
  const a = S.A && S.A.get(code);
  return `<span class="acct"><span class="code">${esc(code)}</span>${esc(a ? a.name : "Unknown account")}</span>`;
}
const ref = (type, id) => `<button class="ref" data-act="ref" data-type="${esc(type)}" data-id="${esc(id)}">${esc(id)}</button>`;
const fsAmt = (v) => (Number(v) < 0 ? `(${money(Math.abs(Number(v)))})` : money(v));
const signed = (dir, v) => `${dir === "in" ? "+" : "−"}${money(v)}`;
function stmtLabel(key) {
  const sa = S.run.statement_accounts.find((s) => s.key === key);
  return sa ? `${sa.kind === "credit_card" ? "Card" : "Bank"}${sa.last4 && sa.last4 !== "0000" ? " ••" + sa.last4 : ""}` : key;
}
function txStatus(t) {
  if (t.status === "duplicate") return st("neutral", "Duplicate copy");
  if (t.status === "transfer_mirror") return st("neutral", `Mirror of ${t.linked_txn_id}`);
  if (!t.decision) return st("neutral", "—");
  const je = t.je_id && S.J.get(t.je_id);
  if (je && je.status === "approved") return st("good", "Approved");
  if (t.decision.needs_review) return st("warning", "Review");
  return st("info", "Proposed");
}
function fileType(name) {
  const ext = String(name).split(".").pop().toLowerCase();
  if (ext === "pdf") return "PDF";
  if (["png", "jpg", "jpeg", "webp", "gif"].includes(ext)) return ext === "png" ? "PNG" : "JPG";
  if (ext === "csv" || ext === "txt") return "CSV";
  if (ext === "xlsx") return "XLSX";
  return "FILE";
}
const fi = (name) => `<span class="fi" aria-hidden="true">${fileType(name)}</span>`;
function sampleKind(n) {
  if (/square|payout/i.test(n)) return "Square payout report, two locations (CSV)";
  if (/balance_sheet/i.test(n)) return "Prior balance sheet: opening balances (CSV)";
  if (/income_statement/i.test(n)) return "Prior-year income statement: trend baseline (CSV)";
  if (/general_ledger/i.test(n)) return "Accounting export: 10 months of ledger history (CSV)";
  if (/INV-/i.test(n)) return "Sales invoice issued by the café, photo";
  if (/\.csv$/i.test(n)) return "Same chequing account as a CSV export (alternative)";
  if (/visa|card/i.test(n)) return "Credit card statement";
  if (/chequing|bank/i.test(n)) return "Bank statement";
  if (/invoice/i.test(n)) return "Supplier invoice, photo";
  if (/receipt/i.test(n)) return "Receipt, phone photo";
  return "Document";
}
const kb = (n) => (n ? `${Math.max(1, Math.round(n / 1024))} KB` : "");
function reviewCount(r) {
  return r.transactions.filter((t) => t.decision && t.decision.needs_review && t.status === "active").length +
    r.receipts.filter((x) => x.decision && x.decision.needs_review && !x.matched_txn_id && x.status === "active").length;
}
function periodOf(r) {
  const ps = r.statement_accounts.filter((s) => s.period_start);
  if (!ps.length) return null;
  return [ps.map((s) => s.period_start).sort()[0], ps.map((s) => s.period_end).sort().slice(-1)[0]];
}
function jurisdiction(p) {
  const place = p.country === "CA" ? PROVINCES[p.province] || p.province : `${p.province ? p.province + ", " : ""}United States`;
  const legal = (STRUCTURES.find((s) => s[0] === p.legal_structure) || [0, label(p.legal_structure)])[1];
  return `${place} ${legal.toLowerCase()}`;
}
function pageHead(title, lede, actions = "", crumb = null) {
  const r = S.run;
  const c = crumb ?? esc(r.profile.business_name || "Uploaded business");
  return `<header class="ph"><div>${c ? `<div class="crumb">${c}</div>` : ""}<h1>${esc(title)}</h1>${lede ? `<p class="lede">${lede}</p>` : ""}</div>${actions ? `<div class="acts">${actions}</div>` : ""}</header>`;
}
const panelHead = (title, sub = "", right = "") => `<div class="panel-h"><div><h2>${title}</h2>${sub ? `<p>${sub}</p>` : ""}</div>${right}</div>`;

/* ------------------------------------------------------------------ boot, sidebar & routing */
async function init() {
  try { S.config = await api("/api/config"); } catch (e) { app.innerHTML = `<div class="page narrow"><div class="note note-crit">${ic("alertc")}<div><b>Cannot reach the server.</b> ${esc(e.message)}</div></div></div>`; return; }
  renderFoot();
  loadRuns();
  const m = location.hash.match(/run=([a-f0-9]{12})/);
  const tm = location.hash.match(/tab=(\w+)/), om = location.hash.match(/open=(\w+)/);
  if (tm && NAV.some((n) => n[0] === tm[1])) S.tab = tm[1];
  if (om) S.pendingOpen = om[1];
  if (m) { S.runId = m[1]; poll(); } else renderHome();
}

async function loadRuns() {
  try { S.runs = (await api("/api/runs")) || []; } catch (_) { S.runs = []; }
  S.runs.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
  renderSide();
}

function renderFoot() {
  const ai = S.config.ai, ck = ai.check || {};
  const [dot, head, line] = !ai.enabled ? ["var(--warning)", "Rules-only mode", ai.reason || "AI is off on this server"]
    : ck.state === "ok" ? ["var(--good)", "Claude connected", ai.budget ? `${ai.extract_model} · $${ai.budget.spent_usd.toFixed(2)} of $${ai.budget.daily_usd.toFixed(2)} used today` : ai.extract_model]
    : ck.state === "unreachable" ? ["var(--serious)", "Claude unreachable", ck.message]
    : ["var(--good)", "Claude configured", `${ai.extract_model} · ${ck.message || "connection not verified"}`];
  $("#side-foot").innerHTML = `<div class="ai" title="${esc(ai.enabled ? `Extraction: ${ai.extract_model} (${ai.extract_effort}) · Categorization: ${ai.classify_model} (${ai.classify_effort})` : ai.reason)}">
      <span class="dot" style="background:${dot}"></span>
      <div><b>${esc(head)}</b><span class="ai-l">${esc(line)}</span></div></div>
    <div class="trust">${ic("lock")}<span>Read-only. Nothing is posted to a ledger without a person's approval.</span></div>`;
}

function renderSide() {
  const r = S.run && S.run.status === "done" ? S.run : null;
  let h = `<button class="btn side-new" data-act="new">${ic("plus")}<span class="t">New analysis</span></button>`;
  if (r) {
    const per = periodOf(r), rc = reviewCount(r);
    h += `<div class="co"><div class="co-n" title="${esc(r.profile.business_name)}">${esc(r.profile.business_name || "Uploaded business")}</div><div class="co-s">${per ? esc(drange(per[0], per[1])) : plural(r.documents.length, "document")}</div></div>
      ${NAV.map(([k, l, i]) => `<a class="nav-a ${S.tab === k ? "on" : ""}" href="#run=${esc(r.id)}&tab=${k}" data-act="tab" data-tab="${k}"${S.tab === k ? ' aria-current="page"' : ""}>${ic(i)}<span class="t">${l}</span>${k === "review" && rc ? `<span class="cnt" title="${rc} items need review">${rc}</span>` : ""}</a>`).join("")}`;
  }
  const others = S.runs.filter((x) => x.id !== S.runId && x.status === "done").slice(0, 5);
  if (others.length) {
    h += `<div class="nav-l">Recent analyses</div><div class="recent">${others.map((x) => {
      const when = new Date(x.created_at);
      const ws = isNaN(when) ? "" : when.toLocaleString("en-CA", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
      return `<a href="#run=${esc(x.id)}" data-act="open-run" data-id="${esc(x.id)}"><span class="rn">${esc(x.business || "Untitled analysis")}</span><span class="rs">${plural(x.documents, "document")}${ws ? " · " + esc(ws) : ""}</span></a>`;
    }).join("")}</div>`;
  }
  $("#nav").innerHTML = h;
}

function setRun(r) {
  S.run = r;
  S.T = new Map(r.transactions.map((t) => [t.id, t]));
  S.R = new Map(r.receipts.map((x) => [x.id, x]));
  S.D = new Map(r.documents.map((x) => [x.id, x]));
  S.J = new Map(r.entries.map((x) => [x.id, x]));
  S.A = new Map(r.coa.map((x) => [x.code, x]));
  S.F = new Map(((r.analytics || {}).facts || []).map((x) => [x.id, x]));
  S.P = new Map((r.payouts || []).map((x) => [x.id, x]));
}

async function refresh() {
  const r = await api(`/api/runs/${S.runId}`);
  setRun(r); renderResults();
  if (S.drawer) openDrawer(S.drawer.type, S.drawer.id, true);
}

/* ------------------------------------------------------------------ HOME */
function renderHome() {
  clearTimeout(S.pollTimer);
  S.run = null; S.runId = null;
  renderSide();
  const c = S.config, p = S.profile;
  const inds = Object.entries(c.industries).map(([k, v]) => `<option value="${esc(k)}" ${p.industry === k ? "selected" : ""}>${esc(v)}</option>`).join("");
  const provs = Object.entries(PROVINCES).map(([k, v]) => `<option value="${k}" ${p.province === k ? "selected" : ""}>${esc(v)}</option>`).join("");
  const defaultSet = c.samples.map((s) => s.name).filter((n) => !/^lakeshore_chequing.*\.csv$/i.test(n));
  const steps = [
    ["cpu", "Read", "Claude reads PDFs and photos. CSV and Excel files are parsed by code, at no AI cost."],
    ["shieldc", "Prove", "Code recomputes running balances, totals and tax. Rows that don't add up are flagged, not booked."],
    ["scale", "Decide", "Transfers, your past corrections and accounting rules go first. Only the leftovers go to the AI."],
    ["shield", "Check", "Guardrails can veto any proposal, such as a loan or an owner's deposit booked as revenue."],
    ["user", "Approve", "Entries stay proposed until a person approves them. Nothing is posted automatically."],
  ];
  app.innerHTML = `<div class="page">
  ${pageHead("New analysis", "Upload a period's bank and card statements, receipts and invoices. METZ reads every line, proves it against the document, proposes a chart of accounts and drafts balanced journal entries for you to review.", "", "")}
  <div class="cols">
    <section class="panel panel-fill">
      ${panelHead("Documents", "Upload several at once, so transfers and receipts can be matched across files.")}
      <div class="panel-b">
        <button type="button" class="drop" id="dz" data-act="pick-files">
          <span class="drop-ic">${ic("upload")}</span>
          <span class="t">Drop files here, or <u>browse</u></span>
          <span class="s" style="display:block">PDF, JPG, PNG, CSV or XLSX · up to ${lim().max_files} files, ${lim().max_file_mb} MB each, ${lim().max_upload_mb} MB in total</span>
        </button>
        <input type="file" id="file-input" multiple accept=".pdf,.png,.jpg,.jpeg,.webp,.gif,.csv,.xlsx,.txt" class="hidden">
        <ul class="flist" id="files"></ul>
      </div>
      <div class="samples">
        <div class="samples-h"><div><h3>Sample documents</h3>
          <p>A fictional two-location café's November: statements, receipts, a Square payout report, last year's statements, a ledger export and a sales invoice, with the traps a real month has (net payouts, an owner's deposit, a blended loan payment, a duplicate charge, personal items). All data is synthetic.</p></div>
          <button class="btn" data-act="use-samples" data-names="${esc(defaultSet.join("|"))}">${ic("plus")}Use sample set</button></div>
        <ul class="slist">${c.samples.map((s) => `<li>${fi(s.name)}<span class="fn"><span class="nm" title="${esc(s.name)}">${esc(s.name)}</span><span class="sub">${esc(sampleKind(s.name))}</span></span>
          <a class="btn btn-ghost btn-sm icon-btn" href="/samples/${encodeURIComponent(s.name)}" target="_blank" rel="noopener" title="Open ${esc(s.name)}" aria-label="Open ${esc(s.name)}">${ic("ext")}</a></li>`).join("")}</ul>
      </div>
    </section>
    <div class="vstack">
      <section class="panel">
        ${panelHead("Business details", "The context a bookkeeper would ask for. Leave industry on auto-detect to see it inferred from the data.")}
        <div class="panel-b form">
          <label class="field">Business name<input class="input" id="p-business" data-p="business_name" value="${esc(p.business_name)}" placeholder="Northside Café Inc." autocomplete="organization"></label>
          <label class="field">Owner name<input class="input" id="p-owner" data-p="owner_name" value="${esc(p.owner_name)}" placeholder="Priya Shah"><span class="hint">Used to recognise owner transfers and drawings.</span></label>
          <div class="pair">
            <label class="field">Industry<select class="input" id="p-industry" data-p="industry"><option value="auto" ${p.industry === "auto" ? "selected" : ""}>Auto-detect</option>${inds}</select></label>
            <label class="field">Legal structure<select class="input" id="p-legal" data-p="legal_structure">${STRUCTURES.map(([k, v]) => `<option value="${k}" ${p.legal_structure === k ? "selected" : ""}>${v}</option>`).join("")}</select></label>
          </div>
          <div class="pair">
            <label class="field">Country<select class="input" id="p-country" data-p="country"><option value="CA" ${p.country === "CA" ? "selected" : ""}>Canada</option><option value="US" ${p.country === "US" ? "selected" : ""}>United States</option></select></label>
            <label class="field">${p.country === "CA" ? "Province" : "State"}${p.country === "CA" ? `<select class="input" id="p-province" data-p="province">${provs}</select>` : `<input class="input" id="p-province" data-p="province" value="${esc(p.province)}" maxlength="2" placeholder="NY">`}</label>
          </div>
          <label class="field">Capitalization threshold<input class="input" id="p-cap" type="number" min="0" step="100" data-p="cap_threshold" value="${esc(p.cap_threshold)}"><span class="hint">Purchases at or above this amount are proposed as fixed assets.</span></label>
          <label class="field">Locations or departments<input class="input" data-p="locations" value="${esc(p.locations)}" placeholder="Optional, e.g. Ossington, Queen West"><span class="hint">Also detected from payout reports. Shared costs are allocated across them.</span></label>
          <div class="pair">
            <label class="field">Shared-cost allocation<select class="input" data-p="allocation"><option value="sales" ${p.allocation !== "equal" ? "selected" : ""}>By share of sales</option><option value="equal" ${p.allocation === "equal" ? "selected" : ""}>Equally</option></select></label>
            <label class="switch" style="align-self:end"><span><b>Supplier research</b><span class="sub">Web search for unknown merchants (name only).</span></span><input type="checkbox" data-p="supplier_research" ${p.supplier_research ? "checked" : ""}></label>
          </div>
          <label class="switch"><span><b>GST/HST registrant</b><span class="sub">${p.country === "CA" ? "Claims input tax credits on business purchases." : "Applies to Canadian businesses only."}</span></span>
            <input type="checkbox" id="p-gst" data-p="gst_registered" ${p.gst_registered ? "checked" : ""} ${p.country !== "CA" ? "disabled" : ""}></label>
        </div>
      </section>
    </div>
  </div>
  <section class="panel" style="margin-top:20px">
    ${panelHead("How METZ books a transaction", "Rules and evidence first. The AI is one layer, never the final word.")}
    <div class="panel-b"><ol class="steps">${steps.map(([i, t, d]) => `<li><span class="node">${ic(i)}</span><div><b>${t}</b><span>${d}</span></div></li>`).join("")}</ol></div>
  </section>
  <div class="actionbar">
    <div class="ab-t"><b id="ready-txt"></b><span>${c.ai.enabled ? `PDFs and photos are read by ${esc(c.ai.extract_model)}. Everything else is deterministic code.` : "Rules-only mode: CSV and Excel work fully, and the samples replay their recorded extraction."}</span></div>
    ${c.access_required ? `<input class="input" id="access" type="password" placeholder="Access code" aria-label="Access code" value="${esc(localStorage.getItem("metz_code") || "")}">` : ""}
    <button class="btn btn-invert btn-lg" id="run-btn" data-act="run">Analyze documents${ic("arrow")}</button>
  </div></div>`;
  renderFiles();
  const dz = $("#dz");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
  dz.addEventListener("drop", (e) => addFiles(e.dataTransfer.files));
  $("#file-input").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  app.querySelectorAll("[data-p]").forEach((el) => el.addEventListener("change", () => {
    const k = el.dataset.p;
    S.profile[k] = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value;
    if (k === "country") { S.profile.province = el.value === "CA" ? "ON" : "NY"; S.profile.gst_registered = el.value === "CA"; renderHome(); }
  }));
}

function renderFiles() {
  const el = $("#files"); if (!el) return;
  const rows = [
    ...S.samples.map((n, i) => ({ name: n, size: (S.config.samples.find((s) => s.name === n) || {}).size, sample: true, i })),
    ...S.files.map((f, i) => ({ name: f.name, size: f.size, sample: false, i })),
  ];
  el.innerHTML = rows.map((f) => `<li class="frow">${fi(f.name)}<span class="fn"><span class="nm" title="${esc(f.name)}">${esc(f.name)}</span>
      <span class="sub">${[kb(f.size), f.sample ? "Sample" : "Your file"].filter(Boolean).join(" · ")}</span></span>
      <button class="btn btn-ghost btn-sm icon-btn" title="Remove" aria-label="Remove ${esc(f.name)}" data-act="remove-file" data-sample="${f.sample}" data-i="${f.i}">${ic("x")}</button></li>`).join("");
  const n = rows.length;
  $("#ready-txt").textContent = n ? `${plural(n, "document")} ready to analyze` : "Add documents to begin";
  $("#run-btn").disabled = !n;
}

const lim = () => ({ max_files: 12, max_file_mb: 15, max_upload_mb: 32, ...(S.config.limits || {}) });

function addFiles(list) {
  const L = lim(), MB = 1024 * 1024;
  let total = S.files.reduce((a, f) => a + f.size, 0);
  for (const f of list) {
    if (S.files.length + S.samples.length >= L.max_files) { toast(`At most ${L.max_files} documents per analysis`, true); break; }
    if (f.size > L.max_file_mb * MB) { toast(`${f.name} is larger than ${L.max_file_mb} MB`, true); continue; }
    if (total + f.size > L.max_upload_mb * MB) { toast(`Files in one analysis can add up to ${L.max_upload_mb} MB. ${f.name} was not added`, true); continue; }
    total += f.size;
    const reader = new FileReader();
    reader.onload = () => { S.files.push({ name: f.name, size: f.size, type: f.type, data: String(reader.result).split(",")[1] || "" }); renderFiles(); };
    reader.readAsDataURL(f);
  }
}

async function startRun() {
  const btn = $("#run-btn"); btn.disabled = true; btn.innerHTML = `<span class="spin" style="width:16px;height:16px;margin:0"></span>Uploading`;
  const acc = $("#access"); if (acc) localStorage.setItem("metz_code", acc.value.trim());
  if (S.samples.length && !S.profile.business_name && !S.files.length) { S.profile.business_name = "Northside Café Inc."; S.profile.owner_name = S.profile.owner_name || "Priya Shah"; }
  try {
    const res = await api("/api/runs", { method: "POST", body: { profile: S.profile, samples: S.samples, files: S.files.map(({ name, type, data }) => ({ name, type, data })) } });
    S.runId = res.run_id; S.tab = "overview"; S.startedAt = Date.now(); S.blobs = {}; S.docSel = null;
    history.replaceState(null, "", `#run=${res.run_id}`);
    poll();
  } catch (e) { toast(e.message, true); btn.disabled = false; btn.innerHTML = `Analyze documents${ic("arrow")}`; }
}

/* ------------------------------------------------------------------ PROCESSING */
async function poll() {
  clearTimeout(S.pollTimer);
  try {
    const r = await api(`/api/runs/${S.runId}`);
    if (r.status === "queued" || r.status === "running") { S.run = null; renderProcessing(r); S.pollTimer = setTimeout(poll, 800); return; }
    setRun(r); renderResults(); loadRuns();
    api("/api/config").then((c) => { S.config = c; renderFoot(); }).catch(() => {}); // AI state and today's spend may have changed
    if (S.pendingOpen) { const id = S.pendingOpen; S.pendingOpen = null; if (S.T.has(id)) openDrawer("txn", id); else if (S.R.has(id)) openDrawer("receipt", id); }
  } catch (e) {
    toast(e.message, true);
    if (/not found/i.test(e.message)) { history.replaceState(null, "", "/"); renderHome(); }
  }
}

function stageList(stages, live = true) {
  return `<ol class="stages">${stages.map((s, i) => `<li class="${esc(s.status)}">
      ${s.status === "done" ? `<span class="pnode done">${ic("check")}</span>` : s.status === "running" ? '<span class="spin"></span>' : s.status === "error" ? `<span class="pnode error">!</span>` : `<span class="pnode">${i + 1}</span>`}
      <div><div class="lbl">${esc(s.label)}</div>${s.detail || (live && s.status === "running") ? `<div class="det">${esc(s.detail || "Working…")}</div>` : ""}</div>
      <span class="ms num">${s.ms !== null && s.ms !== undefined ? s.ms + " ms" : ""}</span></li>`).join("")}</ol>`;
}

function renderProcessing(r) {
  renderSide();
  const secs = S.startedAt ? Math.round((Date.now() - S.startedAt) / 1000) : null;
  const done = r.stages.filter((s) => s.status === "done").length;
  app.innerHTML = `<div class="page narrow">
    ${pageHead(`Analyzing ${plural(r.documents.length, "document")}`, [secs !== null ? `${secs}s elapsed` : "", plural(r.ai_calls, "AI call"), `$${Number(r.ai_cost_usd).toFixed(4)} AI cost so far`].filter(Boolean).join(" · "), "", "New analysis")}
    <section class="panel"><div class="panel-h"><div><h2>Progress</h2><p>PDFs and photos are read by Claude, then every number is re-verified by code. A long statement can take a minute or two.</p></div><span class="num muted">${done} of ${r.stages.length}</span></div>
      <div class="panel-t"><div class="prog"><span style="width:${Math.round((done / Math.max(1, r.stages.length)) * 100)}%"></span></div></div>
      ${stageList(r.stages)}</section>
    <section class="panel" style="margin-top:20px">${panelHead("Documents")}<ul class="plain" style="margin-top:8px">${r.documents.map((d) => `<li>${fi(d.filename)}<span class="fn"><span class="nm">${esc(d.filename)}</span></span>${d.status === "done" ? st("good", "Read") : d.status === "error" ? st("critical", "Error") : d.status === "duplicate" ? st("neutral", "Duplicate") : d.status === "running" ? st("info", "Reading") : st("neutral", "Waiting")}</li>`).join("")}</ul></section>
  </div>`;
}

/* ------------------------------------------------------------------ RESULTS */
function renderResults() {
  const r = S.run;
  renderSide();
  if (r.status === "error") {
    app.innerHTML = `<div class="page narrow">${pageHead("Processing failed", esc(r.error), `<button class="btn btn-primary" data-act="new">Start over</button>`, "New analysis")}
      <section class="panel">${stageList(r.stages, false)}</section></div>`;
    return;
  }
  const fn = { overview: tabOverview, analysis: tabAnalysis, documents: tabDocuments, coa: tabCoa, transactions: tabTransactions, journal: tabJournal, review: tabReview, financials: tabFinancials, audit: tabAudit }[S.tab] || tabOverview;
  app.innerHTML = `<div class="page">${fn()}</div>`;
  if (S.tab === "documents") loadPreview();
  if (S.tab === "review") loadMemory();
  if (S.tab === "audit") loadEval();
}
const renderTab = renderResults;

function kpi(lbl, value, sub, status = "") {
  return `<div class="kpi"><div class="l">${esc(lbl)}</div><div class="v">${esc(value)}</div><div class="s">${status}${sub ? `<span>${esc(sub)}</span>` : ""}</div></div>`;
}

/* ---------- overview */
function tabOverview() {
  const r = S.run, m = r.metrics, ind = r.industry || {}, per = periodOf(r);
  const recBal = r.reconciliation.filter((x) => x.statement_closing !== null);
  const recOk = recBal.filter((x) => x.reconciled).length, recNoBal = r.reconciliation.length - recBal.length;
  const decided = [...r.transactions.filter((t) => t.status === "active" && t.decision),
    ...r.receipts.filter((x) => x.status === "active" && !x.matched_txn_id && x.decision)];
  const counts = METHODS.map((g) => ({ ...g, n: decided.filter((t) => g.match.includes(t.decision.method)).length }));
  const total = decided.length || 1;
  const share = (n) => Math.round((n / total) * 100);
  const bar = counts.filter((c) => c.n).map((c) => `<div style="flex:${c.n};background:${c.color}" data-tip="${esc(c.label)}: ${c.n} (${share(c.n)}%)"></div>`).join("");
  const chain = [["Transfers & invoices", "m-transfer-match"], ["Client memory", "m-memory"], ["Rules", "m-rule"], ["Client history", "m-memory"], ["AI for leftovers", "m-ai"], ["Guardrails", "m-plain"], ["Human review", "m-human"]];
  const sevKind = { critical: "critical", warning: "warning", info: "info" };
  const items = r.readiness.items, okN = items.filter((i) => i.ok).length;
  const meta = [
    `${esc(ind.label || "Industry unknown")} (${ind.source === "profile" ? "set in profile" : `detected, ${pct(ind.confidence || 0)}`})`,
    per ? esc(drange(per[0], per[1])) : "",
    esc(cap(jurisdiction(r.profile))),
    r.profile.gst_registered && r.profile.country === "CA" ? "GST/HST registrant" : "",
    plural(r.documents.length, "document"),
  ].filter(Boolean);
  return `<header class="ph"><div><div class="crumb">Overview</div><h1>${esc(r.profile.business_name || "Uploaded business")}</h1>
      <div class="meta">${meta.map((x) => `<span>${x}</span>`).join("")}</div></div>
      <div class="acts"><span class="sub" title="Engine ${esc(r.engine)}">Run ${esc(r.id)}</span><button class="btn" data-act="export">${ic("download")}Export JSON</button></div></header>
  <div class="kpis">
    ${kpi("Transactions", m.active_transactions, `${m.transactions} extracted, ${m.transactions - m.active_transactions} duplicate or mirror excluded`)}
    ${kpi("Auto-proposed", `${m.auto_rate}%`, `${m.needs_review} sent to human review`)}
    ${kpi("Decided without AI", `${m.no_ai_rate}%`, "Rules, client memory and transfer matching")}
    ${kpi("Journal", money(m.total_debits), plural(m.entries, "entry", "entries"), m.entries_balanced ? st("good", "Debits = credits") : st("critical", "Unbalanced"))}
    ${!r.reconciliation.length ? kpi("Reconciled", "—", "Upload a bank or card statement to reconcile", st("neutral", "No statement"))
      : !recBal.length ? kpi("Reconciled", "—", "The statement shows no balances", st("warning", "No closing balance"))
      : kpi("Reconciled", `${recOk} of ${recBal.length}`, `Accounts tied to the statement closing balance${recNoBal ? `, ${recNoBal} without balances` : ""}`, recOk === recBal.length ? st("good", "To the cent") : st("critical", "Difference"))}
    ${kpi("AI cost, this run", `$${Number(m.ai_cost_usd).toFixed(3)}`, `${plural(m.ai_calls, "call")} · ${(m.tokens_in + m.tokens_out).toLocaleString()} tokens`)}
  </div>
  <div class="cols">
    <div class="vstack">
      <section class="panel">
        ${panelHead("How each item was decided", "Every bank line and unmatched receipt goes through the same order. The AI only sees what the layers before it could not settle, and guardrails re-check every proposal, whoever made it.")}
        <div class="panel-b">
          <ol class="chain" aria-label="Decision order">${chain.map(([t, cls], i) => `<li>${i ? ic("chev") : ""}<span class="m ${cls}">${t}</span></li>`).join("")}</ol>
          <div class="stackbar" role="img" aria-label="${esc(counts.map((c) => `${c.label} ${c.n}`).join(", "))}">${bar}</div>
          <table class="tbl inset compact" style="margin-top:12px"><thead><tr><th>Decided by</th><th class="right">Items</th><th class="right">Share</th></tr></thead><tbody>
            ${counts.map((c) => `<tr><td><span class="sw" style="background:${c.color}"></span>${esc(c.label)}<div class="sub" style="padding-left:19px">${esc(c.desc)}</div></td><td class="right num">${c.n}</td><td class="right num">${share(c.n)}%</td></tr>`).join("")}
            <tr class="tot"><td>Total</td><td class="right num">${decided.length}</td><td class="right num">100%</td></tr></tbody></table>
        </div>
      </section>
      ${solSummary()}
      <section class="panel">
        ${panelHead("Processing pipeline", "Deterministic code everywhere except reading PDFs and photos, and categorizing what the rules could not decide.")}
        <ol class="pipe panel-t">${r.stages.map((s) => `<li>${ico(s.status === "done" ? "pass" : s.status === "error" ? "fail" : "info")}<div><div class="pl">${esc(s.label)}</div><div class="sub">${esc(s.detail)}</div></div><span class="sub num">${s.ms ?? 0} ms</span></li>`).join("")}</ol>
      </section>
    </div>
    <div class="vstack">
      <section class="panel">
        ${panelHead("Close readiness", "What still stands between these books and a clean month-end.")}
        <div class="panel-b">
          <div class="ready-top"><span class="big num">${r.readiness.score}%</span><span class="muted">${okN} of ${items.length} checks pass</span></div>
          <div class="segs" role="img" aria-label="${okN} of ${items.length} checks pass">${items.map((i) => `<span class="${i.ok ? "ok" : ""}" data-tip="${esc(i.label)}: ${i.ok ? "done" : "open"}"></span>`).join("")}</div>
          <ul class="checklist" style="margin-top:10px">${items.map((it) => `<li>${ico(it.ok ? "pass" : "warn")}<div><b>${esc(it.label)}</b><div class="sub">${esc(it.detail)}</div></div></li>`).join("")}</ul>
        </div>
      </section>
      <section class="panel">
        ${panelHead("Findings", `${plural(r.findings.length, "finding")} from verification, matching and ledger checks.`, `<button class="btn btn-sm" data-act="tab" data-tab="review">View all</button>`)}
        <ul class="flist-f panel-t">${r.findings.slice(0, 6).map((f) => `<li>${st(sevKind[f.severity], cap(f.severity))}<div class="t">${esc(f.title)}</div></li>`).join("") || `<li class="empty">No findings</li>`}</ul>
      </section>
    </div>
  </div>`;
}

/* ---------- Sol analysis */
const FACT_GROUPS = [["all", "All"], ["performance", "Performance"], ["trends", "Trends"], ["costs", "Costs"], ["cash", "Cash"], ["locations", "Locations"],
  ["balance", "Balances"], ["anomalies", "Unusual"], ["risks", "Risks"], ["close", "Close"], ["accounts", "Accounts"], ["limitations", "Limits"]];
const FACT_STATUS = { verified: ["good", "Verified"], estimated: ["info", "Estimate"], incomplete: ["warning", "Incomplete"] };
const SEV_KIND = { high: "critical", medium: "warning", low: "info" };
const STMT_NAME = { income_statement: "Income statement", balance_sheet: "Balance sheet", cash_flow: "Cash flow" };
const fact = (id) => (S.F && S.F.get(id)) || null;
function factChip(id) {
  const f = fact(id);
  if (!f) return "";
  const tip = `${f.label}: ${f.display}. ${f.basis}${f.caveat ? ` (${f.caveat})` : ""}`;
  return `<button class="fref" data-act="fact" data-id="${esc(id)}" data-tip="${esc(tip)}">${esc(f.label.length > 34 ? f.label.slice(0, 32) + "…" : f.label)}<span class="fv">${esc(String(f.display).slice(0, 18))}</span></button>`;
}
const factChips = (ids) => (ids && ids.length ? `<div class="frefs">${[...new Set(ids)].map(factChip).join("")}</div>` : "");
function solSource(sol) {
  if (!sol || sol.source === "none") return st("neutral", "No analysis");
  return sol.source === "ai" ? `<span class="tag tag-ai" title="${esc(sol.model || "")}">Written by Claude, checked by code</span>` : `<span class="tag">Written by rules</span>`;
}

function solSummary() {
  const r = S.run, sol = r.sol || {}, n = sol.narrative;
  const v = sol.validation || {};
  if (!n) return `<section class="panel">${panelHead(`<span class="sol">${ic("sun")}Sol</span> analysis`, "No facts could be computed for this run.")}</section>`;
  const recs = (n.recommendations || []).slice(0, 3);
  return `<section class="panel">
    ${panelHead(`<span class="sol">${ic("sun")}Sol</span> analysis`, `${(r.analytics.facts || []).length} verified facts · ${v.passed || 0} of ${v.checked || 0} statements passed the evidence check`, `<button class="btn btn-sm" data-act="tab" data-tab="analysis">Open analysis</button>`)}
    <div class="panel-b">
      ${sol.stale ? `<div class="note note-warn" style="margin-bottom:12px">${ic("alert")}<div>The books changed after this analysis was written. Open it to regenerate.</div></div>` : ""}
      <p class="sol-head">${esc(n.headline)}</p>
      ${recs.length ? `<h3 class="h3" style="margin-top:14px">Top recommendations</h3><ol class="recs-mini">${recs.map((x) => `<li><b>${esc(x.title)}</b><span class="sub"> · ${esc(cap(x.impact))} impact</span></li>`).join("")}</ol>` : ""}
    </div></section>`;
}

function weeklyChart(series) {
  if (!series || !series.length) return `<div class="empty">No dated entries to chart</div>`;
  const W = 640, H = 220, padL = 56, padR = 8, padT = 10, padB = 26;
  const vals = series.flatMap((s) => [s.revenue, s.spend]);
  const max = Math.max(1, ...vals), min = Math.min(0, ...vals);
  const nice = (x) => { const p = Math.pow(10, Math.floor(Math.log10(x))); return Math.ceil(x / p) * p; };
  const top = nice(max), bottom = min < 0 ? -nice(-min) : 0;
  const y = (v) => padT + (H - padT - padB) * (top - v) / (top - bottom);
  const band = (W - padL - padR) / series.length, bw = Math.min(26, (band - 18) / 2);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((k) => bottom + (top - bottom) * k);
  const kfmt = (v) => (Math.abs(v) >= 1000 ? `$${(v / 1000).toFixed(Math.abs(v) >= 10000 ? 0 : 1)}k` : `$${Math.round(v)}`);
  const bar = (x, v, cls, tip) => {
    const y0 = y(0), y1 = y(v), h = Math.max(1, Math.abs(y0 - y1)), top_ = Math.min(y0, y1);
    const r = Math.min(4, h / 2, bw / 2);
    const d = v >= 0
      ? `M${x},${y0}V${top_ + r}Q${x},${top_} ${x + r},${top_}H${x + bw - r}Q${x + bw},${top_} ${x + bw},${top_ + r}V${y0}Z`
      : `M${x},${y0}V${top_ + h - r}Q${x},${top_ + h} ${x + r},${top_ + h}H${x + bw - r}Q${x + bw},${top_ + h} ${x + bw},${top_ + h - r}V${y0}Z`;
    return `<g class="hit" data-tip="${esc(tip)}"><rect x="${x - 4}" y="${padT}" width="${bw + 8}" height="${H - padT - padB}" fill="transparent"/><path class="${cls}" d="${d}"/></g>`;
  };
  const marks = series.map((s, i) => {
    const x0 = padL + band * i + (band - (bw * 2 + 2)) / 2;
    return bar(x0, s.revenue, "mk-rev", `Week of ${s.label}: revenue ${money(s.revenue)}`) + bar(x0 + bw + 2, s.spend, "mk-spend", `Week of ${s.label}: spending ${money(s.spend)}`)
      + `<text class="ax" x="${padL + band * i + band / 2}" y="${H - 8}" text-anchor="middle">${esc(s.label)}</text>`;
  }).join("");
  const grid = ticks.map((t) => `<line class="${t === 0 ? "base" : "grid"}" x1="${padL}" x2="${W - padR}" y1="${y(t)}" y2="${y(t)}"/><text class="ax" x="${padL - 8}" y="${y(t) + 4}" text-anchor="end">${kfmt(t)}</text>`).join("");
  const svg = `<svg viewBox="0 0 ${W} ${H}" class="wchart" role="img" aria-label="Weekly revenue and spending, ${series.length} weeks">${grid}${marks}</svg>`;
  const table = `<table class="tbl compact inset"><thead><tr><th>Week of</th><th class="right">Revenue</th><th class="right">Spending</th><th class="right">Difference</th></tr></thead><tbody>
    ${series.map((s) => `<tr><td>${esc(s.label)}</td><td class="right num">${money(s.revenue)}</td><td class="right num">${money(s.spend)}</td><td class="right num">${fsAmt(s.revenue - s.spend)}</td></tr>`).join("")}</tbody></table>`;
  return `<div class="chart-h"><div class="legend"><span><i class="sw" style="background:var(--s1)"></i>Revenue</span><span><i class="sw" style="background:var(--s2)"></i>Spending (cost of sales + expenses)</span></div>
    <button class="btn btn-ghost btn-sm" data-act="chart-table">${S.chartTable ? "Show chart" : "Show table"}</button></div>${S.chartTable ? table : svg}`;
}

function askBlock(a) {
  const tag = a.source === "ai" ? (a.validated ? st("good", "Figures verified") : st("warning", "Not verified, withheld")) : `<span class="tag">Rules lookup</span>`;
  return `<div class="qa"><div class="q">${ic("user")}<span>${esc(a.question)}</span></div>
    <div class="a"><div class="a-h"><span class="sol">${ic("sun")}Sol</span>${tag}${a.cannot_answer ? st("info", "Not answerable from these books") : ""}</div>
      <p>${esc(a.answer)}</p>
      ${a.missing_data && a.missing_data.length ? `<div class="sub" style="margin-top:6px"><b>Would need:</b> ${a.missing_data.map(esc).join("; ")}</div>` : ""}
      ${factChips(a.fact_ids)}${a.txn_ids && a.txn_ids.length ? `<div class="refs">${a.txn_ids.map((x) => ref("txn", x)).join("")}</div>` : ""}
      ${a.follow_ups && a.follow_ups.length ? `<div class="sugs">${a.follow_ups.map((q) => `<button class="chip" data-act="ask-suggest" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>` : ""}
    </div></div>`;
}

function tabAnalysis() {
  const r = S.run, sol = r.sol || {}, n = sol.narrative, v = sol.validation || {}, facts = (r.analytics || {}).facts || [];
  const ai = S.config.ai.enabled;
  const regen = `<button class="btn" data-act="sol-regen" ${S.asking ? "disabled" : ""}>${ic("refresh")}${ai ? "Regenerate with Claude" : "Regenerate"}</button>`;
  if (!n) return `${pageHead("Sol analysis", "Sol needs reconciled books to analyze.", regen)}<section class="panel"><div class="empty">No facts could be computed for this run.</div></section>`;
  const short = (x) => { const c = String(x || "").split("; ")[0]; return c.length > 80 ? c.slice(0, 78).replace(/\s+\S*$/, "") + "…" : c; };
  const k = (id, lbl, sub) => {
    const f = fact(id); if (!f) return "";
    const [kind, t] = FACT_STATUS[f.status] || ["neutral", f.status];
    return kpi(lbl || f.label, f.display, sub || short(f.status === "verified" ? f.basis : f.caveat || f.basis), f.status === "verified" ? "" : st(kind, t));
  };
  const rev = fact("pnl.revenue");
  const days = fact("cash.days_on_hand");
  const bySec = Object.fromEntries((n.sections || []).map((s) => [s.key, s]));
  const secs = (n.sections || []).map((s) => `<article class="sec-card"><h3>${esc(s.title || cap(label(s.key)))}</h3><p>${esc(s.body)}</p>${factChips(s.fact_ids)}</article>`).join("");
  const groups = FACT_GROUPS.filter(([g]) => g === "all" || facts.some((f) => f.group === g));
  const shown = facts.filter((f) => S.factGroup === "all" || f.group === S.factGroup);
  const refHtml = (f) => (f.refs || []).slice(0, 6).map((x) => (["txn", "doc", "je", "account", "receipt"].includes(x.type) ? ref(x.type, x.id) : `<span class="tag">${esc(x.id)}</span>`)).join("") + ((f.refs || []).length > 6 ? `<span class="sub">+${f.refs.length - 6}</span>` : "");
  const qs = [...(r.questions || [])].reverse();
  const starters = ["Why did we lose money this month?", "How much did card processing cost us?", "Which location is more profitable?", "How many days of cash do we have?"];
  return `${pageHead("Sol analysis", "Every figure below is computed by code from the reconciled books. Sol explains it in plain language and may cite only those figures; code removes any sentence with a number it cannot trace.", `${solSource(sol)}${regen}`)}
  ${sol.stale ? `<div class="note note-warn" style="margin-bottom:16px">${ic("alert")}<div><b>The books changed after this analysis was written.</b> The figures below are current; the narrative may not be. Regenerate to rewrite it from the updated facts.</div></div>` : ""}
  <div class="kpis">
    ${k("pnl.revenue", "Revenue", rev && rev.status === "incomplete" ? "Some processor payouts are not recognized yet. See the facts table" : "")}${k("pnl.gross_margin", "Gross margin")}${k("pnl.net_income", "")}
    ${k("cash.closing", "Cash at period end", days ? `${days.display} of operating payments on hand` : "")}${k("cost.prime_pct", "Prime cost", "Cost of sales + labour, as % of revenue")}${k("close.score", "Close readiness")}
  </div>
  <div class="cols">
    <div class="vstack">
      <section class="panel"><div class="panel-b sol-lead">
        <span class="sol">${ic("sun")}Sol</span><h2>${esc(n.headline)}</h2><p>${esc(n.summary)}</p>
        ${sol.note ? `<div class="sub" style="margin-top:8px">${esc(sol.note)}</div>` : ""}</div></section>
      <section class="panel">${panelHead("Revenue and spending by week", "From the proposed journal entries, by entry date. Hover a bar for its amount.")}
        <div class="panel-b">${weeklyChart((r.analytics || {}).series)}</div></section>
      <div class="sec-grid">${secs}</div>
      <section class="panel">${panelHead("Your statements in plain language")}
        <div class="panel-t">${(n.statement_explanations || []).map((e) => `<div class="insight"><div class="tt"><span>${esc(STMT_NAME[e.statement] || e.statement)}</span></div><div class="tx">${esc(e.explanation)}</div>${factChips(e.fact_ids)}</div>`).join("") || `<div class="empty">No statement explanations</div>`}</div></section>
    </div>
    <div class="vstack">
      <section class="panel">${panelHead("Ask Sol", ai ? "Answers use only these books. Every figure is checked against the cited facts before you see it." : "Rules-only mode: questions are answered by looking up matching verified figures.")}
        <div class="panel-b">
          <form class="ask" id="ask-form"><input class="input" id="ask-q" maxlength="500" placeholder="Ask about this period's numbers" aria-label="Question for Sol" ${S.asking ? "disabled" : ""}>
            <button class="btn btn-primary" type="submit" ${S.asking ? "disabled" : ""}>${S.asking ? "Checking…" : "Ask"}</button></form>
          ${qs.length ? "" : `<div class="sugs">${starters.map((q) => `<button class="chip" data-act="ask-suggest" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>`}
          <div class="qas">${qs.map(askBlock).join("")}</div>
        </div></section>
      <section class="panel">${panelHead("Recommendations", "Actions for you or your bookkeeper. Sol never posts entries or moves money.")}
        <ol class="recs panel-t">${(n.recommendations || []).map((x) => `<li><div class="rt"><b>${esc(x.title)}</b><span class="tag">${esc(cap(x.impact))} impact</span><span class="tag">${esc(cap(x.effort))}</span></div><p>${esc(x.detail)}</p>${factChips(x.fact_ids)}</li>`).join("") || `<li class="empty">No recommendations</li>`}</ol></section>
      <section class="panel">${panelHead("Risks")}
        <ul class="recs panel-t">${(n.risks || []).map((x) => `<li><div class="rt">${st(SEV_KIND[x.severity] || "info", cap(x.severity))}<b>${esc(x.title)}</b></div><p>${esc(x.detail)}</p>${factChips(x.fact_ids)}</li>`).join("") || `<li class="empty">No risks identified from these books</li>`}</ul></section>
      <section class="panel">${panelHead("What Sol cannot tell from these books", "Stated instead of guessed.")}
        <div class="panel-b"><ul class="lims">${(n.limitations || []).map((x) => `<li>${ic("info")}<span>${esc(x.text)}</span></li>`).join("")}</ul>
          ${(n.questions_for_owner || []).length ? `<h3 class="h3" style="margin-top:14px">Questions for the owner</h3><ul class="lims">${n.questions_for_owner.map((q) => `<li>${ic("user")}<span>${esc(q)}</span></li>`).join("")}</ul>` : ""}</div></section>
      <section class="panel">${panelHead("Evidence check", "Code re-reads every statement Sol made before it is shown.")}
        <div class="panel-b"><div class="kv"><span class="k">Written by</span><span>${sol.source === "ai" ? esc(sol.model || "Claude") : "Rules template (no AI)"}</span>
          <span class="k">Prompt</span><span class="mono">${esc(sol.version || "")}</span>
          <span class="k">Passed</span><span class="num">${v.passed || 0} of ${v.checked || 0} statements</span>
          <span class="k">Facts</span><span class="num">${facts.length} · hash <span class="mono">${esc(String(sol.facts_hash || "").slice(0, 10))}</span></span>
          ${sol.cost_usd ? `<span class="k">Cost</span><span class="num">$${Number(sol.cost_usd).toFixed(4)}</span>` : ""}</div>
          ${(v.rejected || []).length ? `<h3 class="h3" style="margin-top:14px">Removed before you saw them</h3><ul class="checklist">${v.rejected.map((x) => `<li>${ico("fail")}<div><b>${esc(cap(x.where))}${x.title ? ": " + esc(x.title) : ""}</b><div class="sub">${esc(x.reason)}</div></div></li>`).join("")}</ul>` : `<p class="sub" style="margin-top:10px">Nothing was removed.</p>`}</div></section>
    </div>
  </div>
  <section class="panel" style="margin-top:20px">${panelHead("Verified facts", "The only numbers Sol may use. Each shows how it was computed and links to its evidence.")}
    <div class="panel-b" style="padding-bottom:8px"><div class="seg" role="group" aria-label="Filter facts">${groups.map(([g, l]) => `<button class="${S.factGroup === g ? "on" : ""}" data-act="fact-group" data-k="${g}" aria-pressed="${S.factGroup === g}">${l}<span class="c">${g === "all" ? facts.length : facts.filter((f) => f.group === g).length}</span></button>`).join("")}</div></div>
    <div class="tbl-wrap panel-t"><table class="tbl" style="min-width:860px"><thead><tr><th style="min-width:220px">Fact</th><th class="right">Value</th><th>Status</th><th>How it was computed</th><th>Evidence</th></tr></thead><tbody>
      ${shown.map((f) => `<tr id="fact-${esc(f.id)}"><td><b style="font-weight:500">${esc(f.label)}</b><div class="sub mono">${esc(f.id)}</div></td><td class="right num">${f.unit === "text" ? "" : esc(f.display)}</td>
        <td>${st(...(FACT_STATUS[f.status] || ["neutral", f.status]))}</td><td class="small">${esc(f.basis)}${f.caveat ? `<div class="sub">${esc(f.caveat)}</div>` : ""}</td><td><div class="refs" style="margin:0">${refHtml(f)}</div></td></tr>`).join("")}
    </tbody></table></div></section>`;
}

async function askSol(q) {
  q = (q || "").trim();
  if (q.length < 3 || S.asking) return;
  S.asking = true; renderTab();
  try {
    await api(`/api/runs/${S.runId}/ask`, { method: "POST", body: { question: q } });
    S.asking = false; await refresh();
  } catch (e) { S.asking = false; renderTab(); toast(e.message, true); }
}

/* ---------- documents */
function tabDocuments() {
  const r = S.run;
  if (!S.docSel || !S.D.get(S.docSel)) S.docSel = r.documents[0] && r.documents[0].id;
  const list = r.documents.map((d) => {
    const pass = d.checks.filter((c) => c.status === "pass").length, warn = d.checks.filter((c) => c.status === "warn").length, fail = d.checks.filter((c) => c.status === "fail").length;
    const what = d.txn_ids.length ? plural(d.txn_ids.length, "row") : d.receipt_id ? "1 receipt" : "";
    return `<button class="doc ${d.id === S.docSel ? "on" : ""}" data-act="doc-select" data-id="${esc(d.id)}" aria-pressed="${d.id === S.docSel}">${fi(d.filename)}
      <span class="fn"><span class="nm" title="${esc(d.filename)}">${esc(d.filename)}</span><span class="sub">${esc(KIND[d.kind] || d.kind)}${what ? " · " + what : ""}</span>
      <span class="chk">${d.status === "duplicate" ? st("neutral", "Duplicate file, ignored") : d.status === "error" ? st("critical", "Error") : !(pass + warn + fail) ? st("info", d.kind === "gl_export" ? "History, not re-booked" : "Read, no arithmetic to check") : `${st("good", `${pass} passed`)}${warn ? st("warning", `${warn} warning${warn > 1 ? "s" : ""}`) : ""}${fail ? st("critical", `${fail} failed`) : ""}`}</span></span></button>`;
  }).join("");
  const d = S.D.get(S.docSel);
  return `${pageHead("Documents", "Each file is read, then proven against itself: running balances, totals and tax are recomputed in code before anything is booked.")}
    <div class="cols-doc"><div class="panel doclist">${list}</div><div class="panel">${d ? docView(d) : ""}</div></div>`;
}

function docView(d) {
  const isImg = /\.(png|jpe?g|webp|gif)$/i.test(d.filename), isPdf = /\.pdf$/i.test(d.filename);
  const facts = [KIND[d.kind] || d.kind, d.method, d.legibility ? cap(label(d.legibility)) : "", d.pages ? plural(d.pages, "page") : ""].filter(Boolean);
  let body = "";
  if (d.txn_ids.length) {
    const rows = d.txn_ids.map((id) => S.T.get(id)).filter(Boolean);
    body = `<div class="section-h"><h3>Extracted rows</h3><span class="sub">Each row traces back to its page and line. Click a row for its decision.</span></div>
      <div class="tbl-wrap" style="max-height:460px"><table class="tbl"><thead><tr><th>Row</th><th>Date</th><th>Description</th><th class="right">Withdrawal</th><th class="right">Deposit</th><th class="right">Balance</th><th></th></tr></thead><tbody>
      ${rows.map((t) => `<tr class="click ${t.status !== "active" ? "dim" : ""}" id="src-${esc(t.id)}" data-act="open-txn" data-id="${esc(t.id)}">
        <td class="sub num">${t.source.page ? "p" + t.source.page + " · " : ""}${esc(t.source.row ?? "")}</td><td class="num">${dshort(t.date)}</td>
        <td><div class="desc">${esc(t.description)}</div>${t.corrected ? `<div class="corr">Corrected: ${esc(t.corrected)}</div>` : ""}${t.flags.includes("balance_break") ? `<div class="brk">Balance break</div>` : ""}</td>
        <td class="right num">${t.direction === "out" ? money(t.amount) : ""}</td><td class="right num pos">${t.direction === "in" ? money(t.amount) : ""}</td>
        <td class="right num muted">${money(t.balance)}</td><td>${t.status !== "active" ? `<span class="tag">${t.status === "duplicate" ? "Duplicate" : "Mirror"}</span>` : ""}</td></tr>`).join("")}
      </tbody></table></div>`;
  } else if (d.receipt_id) {
    body = `<div class="section-h"><h3>${d.kind === "sales_invoice" ? "Sales invoice" : "Receipt"}</h3></div><div class="panel-b" style="padding-top:0">${receiptBlock(S.R.get(d.receipt_id))}</div>`;
  } else if (d.kind === "processor_report") body = payoutTable(d);
  else if (d.kind === "financial_statement") body = statementTable(d);
  else if (d.kind === "gl_export" && d.summary) {
    const sm = d.summary;
    body = `<div class="section-h"><h3>Ledger export</h3><span class="sub">Used only as history: it teaches categorization and locations, and is never re-booked.</span></div>
      <div class="panel-b" style="padding-top:0"><div class="kv"><span class="k">Rows</span><span class="num">${sm.rows}</span><span class="k">Accounts</span><span class="num">${sm.accounts}</span>
      ${sm.period ? `<span class="k">Period</span><span>${esc(drange(sm.period[0], sm.period[1]))}</span>` : ""}</div></div>`;
  }
  return `${panelHead(esc(d.filename), esc(facts.join(" · ")), `<button class="btn btn-sm" data-act="open-original" data-id="${esc(d.id)}">${ic("ext")}Open original</button>`)}
    <div class="panel-b">
      ${d.error ? `<div class="note note-warn" style="margin-bottom:12px">${ic("alert")}<div>${esc(d.error)}</div></div>` : ""}
      ${d.notes.length ? `<div class="note note-info" style="margin-bottom:16px">${ic("info")}<div><b>Notes</b><ul>${d.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div></div>` : ""}
      <div class="doc-split">
        <div><h3 class="h3">Verification in code</h3><ul class="checklist">${d.checks.map((c) => `<li>${ico(c.status)}<div><b>${esc(c.name)}</b><div class="sub">${esc(c.detail)}</div></div></li>`).join("") || `<li class="sub">No checks: the document was not processed.</li>`}</ul></div>
        <div>${isPdf ? `<iframe class="preview" id="pv" title="Original document"></iframe>` : isImg ? `<img class="preview" id="pv" alt="Original document: ${esc(d.filename)}">` : `<div class="empty">${esc(d.filename)}</div>`}</div>
      </div>
    </div>${body}`;
}

function payoutTable(d) {
  const sm = d.summary || {}, rows = (S.run.payouts || []).filter((p) => p.doc_id === d.id);
  const stt = (p) => p.matched_txn_id ? st("good", "Deposited") : (p.checks || []).some((c) => /transit/i.test(c.name + c.detail)) ? st("info", "In transit") : st("warning", "No deposit found");
  return `<div class="section-h"><h3>${esc(sm.processor || "Processor")} payouts</h3><span class="sub">Gross sales, tax, tips, refunds and fees per payout. Each is matched to its bank deposit; the arithmetic is re-checked in code.</span></div>
    <div class="tbl-wrap" style="max-height:460px"><table class="tbl compact"><thead><tr><th>Payout</th><th>Date</th><th>Location</th><th class="right">Net sales</th><th class="right">Tax</th><th class="right">Tips</th><th class="right">Refunds</th><th class="right">Fees</th><th class="right">Deposit</th><th>Bank</th></tr></thead><tbody>
    ${rows.map((p) => `<tr><td class="mono small">${esc(p.payout_id)}</td><td class="num">${dshort(p.date)}</td><td>${esc(p.location || "—")}</td><td class="right num">${money(p.net_sales)}</td><td class="right num">${money(p.tax)}</td>
      <td class="right num">${money(p.tips)}</td><td class="right num">${Number(p.refunds) + Number(p.chargebacks) ? money(Number(p.refunds) + Number(p.chargebacks)) : ""}</td><td class="right num">${money(p.fees)}</td><td class="right num"><b style="font-weight:600">${money(p.net)}</b></td>
      <td>${stt(p)}${p.matched_txn_id ? ` ${ref("txn", p.matched_txn_id)}` : ""}</td></tr>`).join("")}
    <tr class="dbl"><td colspan="3">Total</td><td class="right num">${money(sm.net_sales)}</td><td class="right num">${money(sm.tax)}</td><td class="right num">${money(sm.tips)}</td><td class="right num">${money(sm.refunds)}</td><td class="right num">${money(sm.fees)}</td><td class="right num">${money(sm.net)}</td><td></td></tr></tbody></table></div>`;
}
function statementTable(d) {
  const fs = (S.run.statements || []).find((x) => x.doc_id === d.id);
  if (!fs) return "";
  const name = { balance_sheet: "Balance sheet", income_statement: "Income statement", trial_balance: "Trial balance" }[fs.kind] || cap(label(fs.kind));
  const when = fs.as_of ? `as at ${dlong(fs.as_of)}` : fs.period_start ? drange(fs.period_start, fs.period_end) : "";
  return `<div class="section-h"><h3>${esc(name)} ${esc(when)}</h3><span class="sub">${fs.kind === "income_statement" ? "Used as the trend baseline for Sol." : "Its balances become the opening entry, then tie out against the statements."} Each line is mapped to the chart of accounts.</span></div>
    <div class="tbl-wrap" style="max-height:460px"><table class="tbl compact"><thead><tr><th>Line</th><th>Section</th><th class="right">Amount</th><th>Mapped to</th></tr></thead><tbody>
    ${fs.lines.map((l) => `<tr><td>${esc(l.name)}</td><td class="small">${esc(cap(label(l.section)))}</td><td class="right num">${money(l.amount)}</td>
      <td>${l.account_code ? `${ref("account", l.account_code)} <span class="sub">${esc(label(l.mapped_by))}${l.confidence ? ` · ${pct(l.confidence)}` : ""}</span>` : `<span class="sub">Not mapped</span>`}</td></tr>`).join("")}</tbody></table></div>`;
}

async function loadPreview() {
  const d = S.D.get(S.docSel), pv = $("#pv");
  if (!d || !pv) return;
  try {
    if (!S.blobs[d.id]) {
      const res = await api(`/api/runs/${S.runId}/files/${d.id}`, { raw: true });
      const blob = await res.blob();
      S.blobs[d.id] = URL.createObjectURL(blob.type ? blob : new Blob([blob], { type: /\.pdf$/i.test(d.filename) ? "application/pdf" : "image/png" }));
    }
    if ($("#pv") === pv) pv.src = S.blobs[d.id];
  } catch (e) { /* preview is optional */ }
}

function receiptBlock(rc) {
  if (!rc) return "";
  const txn = rc.matched_txn_id && S.T.get(rc.matched_txn_id), sale = rc.doc_kind === "sales_invoice";
  const taxTag = (t) => (sale ? `${esc(t.kind)}, collected for the government` : `${esc(t.kind)}${t.recoverable ? ", recoverable (ITC)" : ", not recoverable"}`);
  return `<div class="rc-h"><b>${esc(rc.merchant)}${sale && rc.customer ? ` → ${esc(rc.customer)}` : ""}</b><span class="sub">${esc(cap(label(rc.doc_kind)))}${rc.invoice_number ? ` ${esc(rc.invoice_number)}` : ""} · ${dlong(rc.date)}${sale && rc.due_date ? ` · due ${dlong(rc.due_date)}` : ""}${rc.supplier_tax_id ? ` · GST/HST ${esc(rc.supplier_tax_id)}` : ""}</span></div>
    ${sale ? (txn ? `<div class="note note-good">${ic("checkc")}<div>Paid by the customer: ${ref("txn", txn.id)} ${money(txn.amount)} on ${dshort(txn.date)}. The receivable is cleared.</div></div>`
      : `<div class="note note-info">${ic("info")}<div>Not paid yet: ${money(rc.total)} stays in accounts receivable${rc.due_date ? ` (due ${dlong(rc.due_date)})` : ""}. Revenue and HST are recorded when the invoice is issued.</div></div>`)
    : txn ? `<div class="note note-good">${ic("checkc")}<div>Matched to ${ref("txn", txn.id)} <b>${esc(txn.description)}</b>, ${money(txn.amount)} on ${dshort(txn.date)} (${esc(stmtLabel(txn.account_key))}), match score ${pct(rc.match_score)}.<div class="sub">${rc.match_reasons.map(esc).join(" · ")}</div></div></div>`
      : `<div class="note note-warn">${ic("alert")}<div>No matching payment in the uploaded statements${rc.card_last4 ? ` (paid with card ••${esc(rc.card_last4)})` : ""}.</div></div>`}
    <div class="scroll-x"><table class="stmt"><thead><tr><th>Line</th><th>Tax</th><th>Account</th><th class="right">Amount</th></tr></thead><tbody>
      ${rc.lines.map((ln) => `<tr><td>${esc(ln.description)}${ln.reasoning ? `<div class="sub">${esc(ln.reasoning)}</div>` : ""}</td>
        <td class="sub">${ln.taxable === true ? "Taxable" : ln.taxable === false ? "Zero-rated" : "Unknown"}</td>
        <td>${ln.account_code ? acct(ln.account_code) : "—"}${ln.business_use ? "" : ` <span class="b b-serious">${ic("user")}Personal</span>`}</td><td class="right num">${money(ln.amount)}</td></tr>`).join("")}
      <tr class="sum"><td colspan="3" class="right">Subtotal</td><td class="right num">${money(rc.subtotal)}</td></tr>
      ${rc.taxes.map((t) => `<tr class="sum"><td colspan="3" class="right">${esc(t.label)} <span class="tag">${taxTag(t)}</span></td><td class="right num">${money(t.amount)}</td></tr>`).join("")}
      ${rc.tip ? `<tr class="sum"><td colspan="3" class="right">Tip</td><td class="right num">${money(rc.tip)}</td></tr>` : ""}
      <tr class="sum total"><td colspan="3" class="right">Total</td><td class="right num">${money(rc.total)}</td></tr>
    </tbody></table></div>`;
}

/* ---------- chart of accounts */
function tabCoa() {
  const r = S.run, ind = r.industry || {}, accts = r.coa;
  const used = accts.filter((a) => a.usage_count > 0).length, req = accts.filter((a) => a.required).length, ai = accts.filter((a) => a.origin === "ai_suggested").length;
  const hist = r.history || {}, hc = hist.classifier || {}, histN = accts.filter((a) => a.origin === "historical").length;
  const approved = accts.length && accts.every((a) => a.status === "approved");
  const groups = TYPE_ORDER.map(([t, name]) => {
    const rows = accts.filter((a) => a.type === t && (S.showUnused || a.usage_count > 0 || a.required));
    if (!rows.length) return "";
    return `<tr class="grp"><td colspan="7">${name} <span class="sub" style="font-weight:400">${rows.length}</span></td></tr>${rows.map((a) => {
      const [olabel, ocls] = ORIGIN[a.origin] || [a.origin, ""];
      return `<tr class="${a.usage_count || a.required ? "" : "unused"}" id="acct-${esc(a.code)}">
        <td class="code">${esc(a.code)}</td>
        <td><span class="an">${esc(a.name)}</span>${a.required ? ` <span class="tag tag-line">Required</span>` : ""}<div class="sub">${esc(a.description || "")}</div></td>
        <td><span class="tag ${ocls}">${esc(olabel)}</span></td>
        <td class="ev">${a.evidence.map((e) => `<div>${esc(e)}</div>`).join("")}${a.examples.length ? `<div class="sub">e.g. ${a.examples.map(esc).join(", ")}</div>` : ""}</td>
        <td class="right num">${a.usage_count ? `${money(a.usage_amount)}<div class="sub">${plural(a.usage_count, "line")}</div>` : `<span class="sub">No activity</span>`}${a.historical_amount !== null && a.historical_amount !== undefined && a.historical_amount !== "" ? `<div class="sub" title="Amount on the prior financial statements">Prior: ${money(a.historical_amount)}</div>` : ""}</td>
        <td>${a.status === "approved" ? st("good", "Approved") : st("info", "Proposed")}</td>
        <td class="right"><button class="btn btn-ghost btn-sm icon-btn" title="Rename account" aria-label="Rename ${esc(a.name)}" data-act="coa-rename" data-code="${esc(a.code)}">${ic("edit")}</button></td></tr>`;
    }).join("")}`;
  }).join("");
  const indStatus = ind.source === "profile"
    ? (ind.inferred_key && ind.inferred_key !== ind.key ? st("warning", `Data suggests ${ind.inferred_label}`) : st("good", "Data agrees"))
    : st(ind.confidence >= 0.75 ? "good" : "warning", `${pct(ind.confidence)} confidence`);
  return `${pageHead("Chart of accounts", "Built from the industry template, the accounts your data proves are needed (one per bank and card account, a clearing account per payment processor, loans) and tax and equity policy. The AI can only suggest accounts, and suggestions stay pending until approved.",
      approved ? st("good", "Chart approved") : `<button class="btn btn-primary" data-act="coa-approve-all">${ic("check")}Approve chart of accounts</button>`)}
    <section class="panel" style="margin-bottom:20px">
      <div class="panel-b ind"><div><div class="k">Industry, ${ind.source === "profile" ? "set in profile" : "inferred from the documents"}</div><div class="big">${esc(ind.label)}</div></div>
        ${indStatus}<div class="ev">${(ind.evidence || []).length ? `Evidence: ${(ind.evidence || []).map(esc).join(" · ")}` : ""}</div></div>
      <div class="stats"><span><b>${accts.length}</b> accounts</span><span><b>${req}</b> required</span><span><b>${used}</b> in use</span><span><b>${ai}</b> AI-suggested</span>
        ${histN || hist.mapped ? `<span><b>${hist.mapped || 0}</b> prior-statement lines mapped</span>` : ""}
        <span class="spacer"></span><label class="check"><input type="checkbox" id="toggle-unused" data-act="toggle-unused" ${S.showUnused ? "checked" : ""}>Show template accounts with no activity</label></div>
    </section>
    ${hc.rows ? `<section class="panel" style="margin-bottom:20px">${panelHead("Learned from your accounting history", `${plural(hc.rows, "ledger row")} from ${hc.period ? esc(drange(hc.period[0], hc.period[1])) : "the uploaded export"}, ${plural(hc.merchants, "supplier")}. Used as evidence when categorizing, never as a final word on its own.`)}
      <div class="panel-b"><div class="kv"><span class="k">Most used accounts</span><span>${(hc.top_accounts || []).slice(0, 6).map((x) => `${esc(x.code)} ${esc(x.name)} (${x.rows})`).join(" · ")}</span>
        <span class="k">Suppliers with a location</span><span class="num">${hc.merchants_with_location || 0}</span>
        ${(hist.statements || []).length ? `<span class="k">Prior statements</span><span>${hist.statements.map((x) => esc(x.label)).join(" · ")}</span>` : ""}</div>
        ${(hist.rejected_by_policy || []).length ? `<div class="note note-warn" style="margin-top:12px">${ic("alert")}<div><b>${plural(hist.rejected_by_policy.length, "past booking")} not learned because it breaks accounting policy</b>
          <ul>${hist.rejected_by_policy.slice(0, 5).map((x) => `<li>${esc(x.date)} · ${esc(x.description)} → ${esc(x.account)}${x.reason ? ` (${esc(x.reason)})` : ""}</li>`).join("")}</ul></div></div>` : ""}</div></section>` : ""}
    <section class="panel"><div class="tbl-wrap" style="max-height:none"><table class="tbl coa"><thead><tr><th>Code</th><th>Account</th><th>Source</th><th>Why it exists</th><th class="right">Activity</th><th>Status</th><th></th></tr></thead><tbody>${groups}</tbody></table></div></section>`;
}

/* ---------- transactions */
const TX_FILTERS = [
  ["all", "All", () => true], ["review", "Needs review", (t) => t.decision && t.decision.needs_review && t.status === "active"],
  ["ai", "AI", (t) => t.decision && ["ai", "ai+rule", "ai+research", "receipt+ai"].includes(t.decision.method)], ["rule", "Rules", (t) => t.decision && t.decision.method === "rule"],
  ["memory", "Memory, history or human", (t) => t.decision && ["memory", "history", "human"].includes(t.decision.method)],
  ["transfer", "Transfers & payments", (t) => (t.decision && ["transfer-match", "ar-match"].includes(t.decision.method)) || t.status === "transfer_mirror"],
  ["receipt", "With receipt", (t) => !!t.receipt_id], ["excluded", "Excluded", (t) => t.status !== "active"],
];
function tabTransactions() {
  const all = S.run.transactions;
  const f = TX_FILTERS.find((x) => x[0] === S.txFilter) || TX_FILTERS[0];
  const q = S.txSearch.trim().toLowerCase();
  const rows = all.filter(f[2]).filter((t) => !q || [t.description, t.merchant, t.amount, t.id, t.decision && (S.A.get(t.decision.account_code) || {}).name].join(" ").toLowerCase().includes(q));
  return `${pageHead("Transactions", "Every statement line, the account it was coded to and how that decision was made. Click a row to see the full reasoning, or to change the account.")}
    <section class="panel"><div class="toolbar">
      <div class="seg" role="group" aria-label="Filter transactions">${TX_FILTERS.map(([k, l, fn]) => `<button class="${S.txFilter === k ? "on" : ""}" data-act="tx-filter" data-k="${k}" aria-pressed="${S.txFilter === k}">${l}<span class="c">${all.filter(fn).length}</span></button>`).join("")}</div>
      <span class="spacer"></span><label class="search">${ic("search")}<input class="input" id="tx-search" type="search" placeholder="Search description, account, amount" aria-label="Search transactions" value="${esc(S.txSearch)}"></label></div>
    <div class="tbl-wrap"><table class="tbl txt"><thead><tr><th>Date</th><th>Description</th><th>Account</th><th>Decided by</th><th>Confidence</th><th class="right">Amount</th><th>Status</th></tr></thead><tbody>
    ${rows.map((t) => `<tr class="click ${t.status !== "active" ? "dim" : ""}" data-act="open-txn" data-id="${esc(t.id)}" id="row-${esc(t.id)}">
      <td class="num">${dshort(t.date)}</td>
      <td><div class="desc" title="${esc(t.description)}">${esc(t.description)}</div><div class="sub">${esc(t.merchant)} · ${esc(stmtLabel(t.account_key))} · ${esc(t.id)}${t.receipt_id ? " · Receipt attached" : ""}</div></td>
      <td>${t.decision ? acct(t.decision.account_code) : "—"}</td>
      <td>${t.decision ? method(t.decision.method) : ""}</td>
      <td>${t.decision ? meter(t.decision.confidence) : ""}</td>
      <td class="right num ${t.direction === "in" ? "pos" : ""}">${signed(t.direction, t.amount)}</td>
      <td>${txStatus(t)}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">No transactions match this filter</td></tr>`}
    </tbody></table></div></section>`;
}

/* ---------- journal */
function tabJournal() {
  const r = S.run, m = r.metrics;
  const F = { all: () => true, review: (j) => j.status === "needs_review", proposed: (j) => j.status === "proposed", approved: (j) => j.status === "approved" };
  const list = r.entries.filter(F[S.jeFilter] || F.all);
  const high = r.entries.filter((j) => j.status === "proposed" && j.confidence >= 0.9 && j.balanced).length;
  return `${pageHead("Journal entries", "Entries are generated by code from the proposed accounts; the AI never writes amounts. Approving marks an entry ready for the ledger. This prototype has no posting endpoint at all.",
      `<button class="btn btn-primary" data-act="approve-high" ${high ? "" : "disabled"}>${ic("check")}Approve ${high} high-confidence</button>`)}
    <section class="panel" style="margin-bottom:16px"><div class="toolbar" style="border:0">
      <div class="seg" role="group" aria-label="Filter entries">${[["all", "All"], ["review", "Needs review"], ["proposed", "Proposed"], ["approved", "Approved"]].map(([k, l]) => `<button class="${S.jeFilter === k ? "on" : ""}" data-act="je-filter" data-k="${k}" aria-pressed="${S.jeFilter === k}">${l}<span class="c">${r.entries.filter(F[k]).length}</span></button>`).join("")}</div>
      <span class="spacer"></span><span class="totals num">Debits <b>${money(m.total_debits)}</b> · Credits <b>${money(m.total_credits)}</b></span>
      ${m.entries_balanced ? st("good", "Balanced") : st("critical", "Unbalanced")}</div></section>
    ${list.map((j) => jeCard(j)).join("") || `<div class="panel empty">No entries in this view</div>`}`;
}

function jeLines(j) {
  return `<table><thead><tr><th>Account</th><th class="amt">Debit</th><th class="amt">Credit</th></tr></thead><tbody>${j.lines.map((l) => `<tr class="${Number(l.credit) > 0 ? "cr" : ""}"><td>${acct(l.account_code)}${l.memo ? `<div class="sub">${esc(l.memo)}</div>` : ""}</td>
      <td class="amt">${Number(l.debit) ? money(l.debit) : ""}</td><td class="amt">${Number(l.credit) ? money(l.credit) : ""}</td></tr>`).join("")}</tbody></table>`;
}
function approveBtn(j) {
  if (j.status === "approved") return st("good", `Approved by ${j.approved_by}`);
  return `<button class="btn btn-sm" data-act="approve-je" data-id="${esc(j.id)}">${ic("check")}${j.status === "needs_review" ? "Confirm and approve" : "Approve"}</button>`;
}
function jeCard(j, mini = false) {
  const s = j.status === "approved" ? st("good", "Approved") : j.status === "needs_review" ? st("warning", "Needs review") : st("info", "Proposed");
  const notes = j.validation.filter((c) => c.name !== "Debits = credits" && c.name !== "Accounts exist");
  const src = j.source_txn_ids.map((x) => ref("txn", x)).join("") + (j.source_receipt_id ? ref("receipt", j.source_receipt_id) : "");
  return `<div class="je" id="je-${esc(j.id)}">
    ${mini ? "" : `<div class="je-h"><span class="je-id">${esc(j.id)}</span><span class="num sub">${dlong(j.date)}</span><span class="je-memo">${esc(j.memo)}</span>
      <span class="tag">${esc(cap(label(j.kind)))}</span>${j.method ? method(j.method) : ""}${j.kind !== "opening_balance" ? meter(j.confidence) : ""}${s}</div>`}
    ${jeLines(j)}
    <div class="je-f">${j.balanced ? ico("pass") : ico("fail")}<span class="num">Debits ${money(j.total_debits)} = credits ${money(j.total_credits)}</span>
      ${notes.map((c) => `<span>· ${esc(c.detail)}</span>`).join("")}<span class="spacer"></span>${mini ? "" : `<span class="refs">${src}</span>`}${approveBtn(j)}</div></div>`;
}

/* ---------- review */
function tabReview() {
  const r = S.run;
  const items = [
    ...r.transactions.filter((t) => t.status === "active" && t.decision && t.decision.needs_review).map((t) => ({ type: "txn", id: t.id, title: t.description, amount: t.amount, dir: t.direction, date: t.date, d: t.decision })),
    ...r.receipts.filter((x) => x.status === "active" && !x.matched_txn_id && x.decision).map((x) => ({ type: "receipt", id: x.id, title: `${x.merchant} (unmatched ${x.doc_kind})`, amount: x.total, dir: "out", date: x.date, d: x.decision })),
  ];
  const sevKind = { critical: "critical", warning: "warning", info: "info" };
  return `${pageHead("Review", "Items the system will not propose on its own, with the reason and, where useful, the exact question to ask the owner. Your corrections become client rules.")}
  <div class="cols-2">
    <section class="panel">${panelHead(`Review queue <span class="sub num" style="font-weight:400">${items.length}</span>`, "Open an item to see the evidence, then confirm or change the account.")}
      <ul class="queue panel-t">${items.map((it) => `<li>
          <div class="qi-h"><span class="qt" title="${esc(it.title)}">${esc(it.title)}</span><span class="num ${it.dir === "in" ? "pos" : ""}">${signed(it.dir, it.amount)}</span></div>
          <div class="sub" style="margin-top:2px">${dlong(it.date)} · Currently ${acct(it.d.account_code)} · ${method(it.d.method)}</div>
          <ul class="reasons">${it.d.review_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          ${it.d.question ? `<div class="ask">${ic("msg")}<div><b>Ask the owner</b>${esc(it.d.question)}</div></div>` : ""}
          <div class="qi-a"><button class="btn btn-sm" data-act="${it.type === "txn" ? "open-txn" : "open-receipt"}" data-id="${esc(it.id)}">Resolve${ic("arrow")}</button></div></li>`).join("") || `<li class="empty">Nothing is waiting for review</li>`}</ul>
    </section>
    <div class="vstack">
      <section class="panel">${panelHead(`Findings and exceptions <span class="sub num" style="font-weight:400">${r.findings.length}</span>`, "Generated by code from the verification, matching and ledger checks.")}
        <ul class="findings panel-t">${r.findings.map((f) => `<li>
          <div class="row wrap" style="gap:6px">${st(sevKind[f.severity], cap(f.severity))}<span class="tag">${esc(cap(label(f.category)))}</span></div>
          <div class="t">${esc(f.title)}</div><div class="d">${esc(f.detail)}</div>
          ${f.suggestion ? `<div class="sg">${ic("corner")}<span>${esc(f.suggestion)}</span></div>` : ""}
          ${f.refs.length ? `<div class="refs">${f.refs.slice(0, 14).map((x) => ref(x.type, x.id)).join("")}</div>` : ""}</li>`).join("")}</ul>
      </section>
      <section class="panel">${panelHead("Learned client rules", "When you correct a category and tick “remember”, it becomes a rule for this client. Next time it applies instantly, with no AI call and no cost.", `<button class="btn btn-sm btn-ghost" data-act="memory-reset">Reset</button>`)}
        <div id="memory" class="panel-t"><div class="sub" style="padding:0 20px 18px">Loading…</div></div></section>
    </div>
  </div>`;
}

async function loadMemory() {
  try {
    S.memory = await api("/api/memory");
    const el = $("#memory"); if (!el) return;
    el.innerHTML = S.memory.length ? `<div class="scroll-x"><table class="tbl compact"><thead><tr><th>Merchant</th><th>Direction</th><th>Account</th><th>Approved by</th></tr></thead><tbody>
      ${S.memory.map((m) => `<tr><td><b style="font-weight:500">${esc(m.merchant_key)}</b><div class="sub">${esc(m.example)}</div></td><td>${m.direction === "in" ? "Money in" : "Money out"}</td><td><span class="acct"><span class="code">${esc(m.account_code)}</span>${esc(m.account_name)}</span></td><td class="sub">${esc(m.approved_by)} · ${m.count}×</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="sub" style="padding:0 20px 20px">No learned rules yet. Open a transaction, change its account and tick “remember”.</div>`;
  } catch (_) { /* ignore */ }
}

/* ---------- financials */
function tabFinancials() {
  const r = S.run, p = r.pnl, tb = r.trial_balance, per = periodOf(r);
  const unrec = p.unrecognized_clearing.filter((c) => c.state !== "in_transit"), transit = p.unrecognized_clearing.filter((c) => c.state === "in_transit");
  const clearingNote = (unrec.length ? `<div class="note note-warn" style="margin-bottom:12px">${ic("alert")}<div><b>Incomplete by design: ${money(unrec.reduce((a, c) => a + Number(c.amount), 0))} of processor payouts not yet recognized as sales</b> (${unrec.map((c) => `${esc(c.name)} ${money(c.amount)}`).join(" · ")}).
    Payouts are net of fees, refunds and chargebacks and include sales tax, so they wait in clearing until the processor's sales report is uploaded. Booking them straight to sales would overstate revenue and understate fees and HST collected.</div></div>` : "")
    + (transit.length ? `<div class="note note-info" style="margin-bottom:16px">${ic("info")}<div><b>In transit:</b> ${transit.map((c) => `${esc(c.name)} ${money(Math.abs(Number(c.amount)))}`).join(" · ")}. Sales are recognized from the payout report; the deposit lands after the period ends, so the processor owes this amount at month-end.</div></div>` : "");
  const loc = r.by_location || {};
  const sec = (k, title) => p.sections[k].length ? `<tr class="sec"><td colspan="2">${title}</td></tr>${p.sections[k].map((x) => `<tr class="ln"><td>${acct(x.code)}</td><td class="amt">${fsAmt(x.amount)}</td></tr>`).join("")}<tr class="tot"><td>Total ${title.toLowerCase()}</td><td class="amt">${fsAmt(p.totals[k])}</td></tr>` : "";
  return `${pageHead("Financials", "Proposed and unaudited. Built only from the journal entries, then tied back to each statement's own closing balance.")}
  <section class="panel" style="margin-bottom:20px">${panelHead("Bank and card reconciliation", "General-ledger balance from the proposed entries against the closing balance printed on the statement.")}
    <div class="scroll-x panel-t"><table class="tbl" style="min-width:760px"><thead><tr><th style="min-width:240px">Account</th><th class="right">Opening</th><th class="right">Closing per statement</th><th class="right">Balance per GL</th><th class="right">Difference</th><th class="right">Rows</th><th>Status</th></tr></thead><tbody>
      ${r.reconciliation.map((x) => `<tr><td><b style="font-weight:500">${esc(x.name)}</b><div class="sub">GL ${esc(x.gl_code)} · ${esc(x.period || "")}${x.excluded_duplicates || x.transfer_mirrors ? ` · ${x.excluded_duplicates} duplicate, ${x.transfer_mirrors} mirror excluded` : ""}</div></td>
        <td class="right num">${money(x.opening)}</td><td class="right num">${money(x.statement_closing)}</td><td class="right num"><b style="font-weight:600">${money(x.gl_balance)}</b></td>
        <td class="right num ${Number(x.difference) ? "" : "diff-0"}">${x.statement_closing === null ? "—" : money(x.difference)}</td><td class="right num">${x.rows}</td>
        <td>${x.statement_closing === null ? st("warning", "No closing balance") : x.reconciled ? st("good", "Reconciled") : st("critical", "Difference")}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">No bank or card statement uploaded</td></tr>`}
    </tbody></table></div></section>
  <div class="cols-2">
    <section class="panel">${panelHead("Profit and loss", `${per ? esc(drange(per[0], per[1])) + " · " : ""}Proposed, unaudited`)}
      <div class="panel-b">${clearingNote}
        <table class="fs"><tbody>${sec("revenue", "Revenue")}${sec("cogs", "Cost of goods sold")}
          <tr class="gp"><td>Gross profit${unrec.length ? ` <span class="sub" style="font-weight:400">(margin not meaningful until sales are recognized)</span>` : p.gross_margin_pct !== null ? ` <span class="sub" style="font-weight:400">(${p.gross_margin_pct}% margin)</span>` : ""}</td><td class="amt">${fsAmt(p.gross_profit)}</td></tr>
          ${sec("expense", "Operating expenses")}${sec("other_income", "Other income")}
          <tr class="grand"><td>${Number(p.net_income) < 0 ? "Net loss" : "Net income"}</td><td class="amt">${fsAmt(p.net_income)}</td></tr></tbody></table></div>
    </section>
    <section class="panel">${panelHead("Trial balance", tb.includes_unapproved ? "Includes proposed entries that are not yet approved." : "All entries approved.", tb.balanced ? st("good", "Balanced") : st("critical", "Out of balance"))}
      <div class="tbl-wrap panel-t"><table class="tbl compact"><thead><tr><th>Account</th><th class="right">Debit</th><th class="right">Credit</th></tr></thead><tbody>
      ${tb.rows.map((x) => `<tr><td>${acct(x.code)}</td><td class="right num">${Number(x.debit) ? money(x.debit) : ""}</td><td class="right num">${Number(x.credit) ? money(x.credit) : ""}</td></tr>`).join("")}
      <tr class="dbl"><td>Total</td><td class="right num">${money(tb.total_debit)}</td><td class="right num">${money(tb.total_credit)}</td></tr></tbody></table></div>
    </section>
  </div>
  ${loc.locations && loc.locations.length ? locationPnl(loc, p) : ""}`;
}
function locationPnl(loc, p) {
  const L = loc.locations, T = loc.totals;
  const line = (name, k, cls = "") => `<tr class="${cls}"><td>${name}</td>${L.map((l) => `<td class="amt">${fsAmt(T[l][k])}</td>`).join("")}<td class="amt">${fsAmt(L.reduce((a, l) => a + Number(T[l][k]), 0))}</td></tr>`;
  const sharedRows = loc.rows.filter((x) => Number(x.shared));
  return `<section class="panel" style="margin-top:20px">${panelHead("Profit and loss by location", `Lines tagged to a location stay there. Shared costs are split by ${esc(loc.basis)} (${L.map((l) => `${esc(l)} ${loc.weights[l]}%`).join(", ")}). Locations add up to the company P&L to the cent.`,
      Math.abs(Number(loc.net_total) - Number(p.net_income)) < 0.005 ? st("good", "Ties to company P&L") : st("critical", "Does not tie"))}
    <div class="panel-b scroll-x"><table class="fs" style="min-width:520px"><thead><tr><th></th>${L.map((l) => `<th class="amt">${esc(l)}</th>`).join("")}<th class="amt">Company</th></tr></thead><tbody>
      ${line("Revenue", "revenue")}${line("Cost of goods sold", "cogs")}${line("Operating expenses", "expense")}${line("Other income", "other_income")}${line("Net income", "net", "grand")}</tbody></table>
      ${sharedRows.length ? `<details class="more" style="margin-top:14px"><summary>How ${plural(sharedRows.length, "shared account")} were allocated</summary>
        <table class="tbl compact" style="margin-top:8px"><thead><tr><th>Account</th><th class="right">Shared</th>${L.map((l) => `<th class="right">${esc(l)}</th>`).join("")}</tr></thead><tbody>
        ${sharedRows.map((x) => `<tr><td>${acct(x.code)}</td><td class="right num">${money(x.shared)}</td>${L.map((l) => `<td class="right num">${money(x.allocated[l])}</td>`).join("")}</tr>`).join("")}</tbody></table></details>` : ""}
    </div></section>`;
}

/* ---------- audit & cost */
function tabAudit() {
  const r = S.run, m = r.metrics, ev = r.audit;
  const ai = ev.filter((e) => e.model);
  const models = [...new Set(ai.map((e) => e.model))], prompts = [...new Set(ai.map((e) => e.prompt_version))];
  return `${pageHead("Audit & cost", "Every AI call is logged with its model, prompt version, input hash, tokens and cost. Human approvals and corrections are logged with the reviewer's name.", `<button class="btn" data-act="export">${ic("download")}Export JSON</button>`)}
  <div class="cols-2" style="margin-bottom:20px">
    <section class="panel">${panelHead("AI usage, this run")}
      <div class="panel-b"><div class="kv"><span class="k">Models</span><span>${models.map(esc).join(", ") || "None"}</span><span class="k">Prompt versions</span><span>${prompts.map(esc).join(", ") || "—"}</span>
        <span class="k">AI calls</span><span class="num">${m.ai_calls} (${ai.filter((e) => e.stage === "extract").length} extraction, ${m.ai_classify_calls} categorization, ${ai.filter((e) => ["analysis", "ask"].includes(e.stage)).length} Sol${m.web_searches ? `, ${m.web_searches} web searches` : ""})</span>
        <span class="k">Tokens</span><span class="num">${m.tokens_in.toLocaleString()} in · ${m.tokens_out.toLocaleString()} out (incl. thinking) · ${ai.reduce((a, e) => a + e.cache_read, 0).toLocaleString()} cache reads</span>
        <span class="k">Cost</span><span class="num"><b>$${Number(m.ai_cost_usd).toFixed(4)}</b></span>
        <span class="k">Sent to AI</span><span class="num">${m.ai_items} of ${m.active_transactions} transactions (${(m.active_transactions ? (100 * m.ai_items) / m.active_transactions : 0).toFixed(1)}%)</span>
        <span class="k">Engine</span><span>${esc(r.engine)}</span></div></div></section>
    <section class="panel">${costProjection()}</section></div>
  <section class="panel" style="margin-bottom:20px" id="eval-panel">${evalPanel()}</section>
  ${(r.research || []).length ? `<section class="panel" style="margin-bottom:20px">${panelHead("Supplier research", "Unknown merchants looked up on the web. Only the merchant name and country were sent; findings are evidence for a reviewer, not a decision.")}
    <div class="panel-t">${r.research.map((x) => `<div class="insight"><div class="tt"><span>${esc(x.merchant)}</span>${x.identified ? st("good", "Identified") : st("warning", "Not identified")}</div>
      <div class="tx">${esc(x.summary)}</div><div class="sub" style="margin-top:4px">Sent: ${esc(x.sent)} · ${plural(x.searches || 0, "search", "searches")}${x.cached ? " · cached" : ""}</div>
      ${(x.sources || []).length ? `<div class="refs">${x.sources.filter((u) => /^https?:\/\//i.test(u.url || "")).slice(0, 4).map((u) => `<a class="ref" href="${esc(u.url)}" target="_blank" rel="noopener noreferrer">${esc(String(u.title || u.url).slice(0, 48))}</a>`).join("")}</div>` : ""}
      <div class="refs">${(x.txn_ids || []).map((t) => ref("txn", t)).join("")}</div></div>`).join("")}</div></section>` : ""}
  <section class="panel">${panelHead("Audit trail", "Who or what did what, in order.")}
    <div class="tbl-wrap panel-t"><table class="tbl" style="min-width:900px"><thead><tr><th>Time</th><th>Stage</th><th>Actor</th><th>Action</th><th>Model and prompt</th><th class="right">Tokens</th><th class="right">Cost</th><th class="right">Latency</th></tr></thead><tbody>
    ${ev.map((e) => `<tr><td class="num sub">${esc((e.ts || "").slice(11, 19))}</td><td><span class="tag">${esc(STAGE_LABEL[e.stage] || cap(e.stage))}</span></td><td class="small">${esc(e.actor)}</td>
      <td><span style="font-weight:500">${esc(e.action)}</span><div class="sub" style="max-width:440px;white-space:pre-wrap">${esc(String(e.detail || "").slice(0, 400))}</div></td>
      <td class="small">${e.prompt_version ? `${esc(e.prompt_version)}<div class="sub mono">#${esc(e.input_hash)}</div>` : ""}</td>
      <td class="right num small">${e.model ? `${e.tokens_in.toLocaleString()} / ${e.tokens_out.toLocaleString()}` : ""}</td>
      <td class="right num small">${e.model ? "$" + e.cost_usd.toFixed(4) : ""}</td><td class="right num small">${e.latency_ms ? (e.latency_ms / 1000).toFixed(1) + "s" : ""}</td></tr>`).join("")}
    </tbody></table></div></section>`;
}

function evalPanel() {
  const ev = S.evalReport;
  if (!ev) return `${panelHead("Acceptance evaluation", "Loading the labelled test sets…")}<div class="panel-b"><div class="empty">Running the evaluation (rules only, no AI cost)…</div></div>`;
  if (ev.error) return `${panelHead("Acceptance evaluation")}<div class="panel-b"><div class="note note-warn">${ic("alert")}<div>${esc(ev.error)}</div></div></div>`;
  const fmt = (v) => (v.op === "==" ? String(v.value) : `${v.value}%`), tgt = (v) => (v.op === "==" ? `= ${v.target}` : `≥ ${v.target}%`);
  const ds = Object.entries(ev.datasets || {});
  return `${panelHead("Acceptance evaluation", `The engine re-run on ${plural(ds.length, "hand-labelled test set")} (${ds.map(([, d]) => esc(d.name)).join(", ")}), scored against the project's acceptance targets. ${esc(cap(ev.mode))}; run <code>python3 eval/run_eval.py --ai</code> to score the AI path.`, ev.passed ? st("good", "All targets met") : st("critical", "Target missed"))}
    <div class="panel-t"><table class="tbl compact"><thead><tr><th>Target</th><th class="right">Result</th><th class="right">Required</th><th>Status</th></tr></thead><tbody>
    ${Object.values(ev.verdict).map((v) => `<tr><td>${esc(v.label)}</td><td class="right num">${fmt(v)}</td><td class="right num sub">${tgt(v)}</td><td>${v.pass ? st("good", "Pass") : st("critical", "Fail")}</td></tr>`).join("")}</tbody></table>
    <p class="sub" style="padding:10px 20px 18px">${ds.map(([, d]) => `${esc(d.name)}: ${d.counts.correct} of ${d.counts.eligible} lines correct, ${d.counts.escalated} of ${d.counts.review_items} uncertain lines escalated`).join(" · ")}. These are small starter sets; accuracy on real client data must be measured on a larger labelled sample.</p></div>`;
}
async function loadEval() {
  if (S.evalReport) return;
  try { S.evalReport = await api("/api/eval"); } catch (e) { S.evalReport = { error: e.message }; }
  const el = $("#eval-panel"); if (el) el.innerHTML = evalPanel();
}

function costProjection() {
  const r = S.run, m = r.metrics, ev = r.audit.filter((e) => e.model);
  const model = (S.config.ai.classify_model || "claude-opus-5-5"), xmodel = (S.config.ai.extract_model || "claude-opus-5-5");
  const [pin, pout] = PRICES[model] || [4, 20], [xin, xout] = PRICES[xmodel] || [4, 20];
  const docOf = (e) => r.documents.find((d) => e.action.endsWith(d.filename));
  const rcptEv = ev.filter((e) => e.stage === "extract" && ["receipt", "invoice"].includes((docOf(e) || {}).kind));
  const stmtEv = ev.filter((e) => e.stage === "extract" && ["bank_statement", "credit_card_statement"].includes((docOf(e) || {}).kind));
  const stmtRows = stmtEv.reduce((a, e) => a + ((docOf(e) || {}).txn_ids || []).length, 0);
  const catEv = ev.filter((e) => e.stage === "categorize");
  const sum = (xs) => xs.reduce((a, e) => a + e.cost_usd, 0);
  const obs = (v, ok) => ({ v, src: ok ? "Observed in this run" : "Estimate" });
  const perRcpt = rcptEv.length ? obs(sum(rcptEv) / rcptEv.length, true) : obs((2200 * xin + 1400 * xout) / 1e6, false);
  const perRow = stmtRows ? obs(sum(stmtEv) / stmtRows, true) : obs((110 * xin + 90 * xout) / 1e6, false);
  const perItem = m.ai_items && catEv.length ? obs(sum(catEv) / m.ai_items, true) : obs((650 * pin + 380 * pout) / 1e6, false);
  const aiShare = m.active_transactions ? obs(1 - m.no_ai_rate / 100, true) : obs(0.25, false);
  const rows = [
    ["Extract 1,000 statement rows from PDF", 1000 * perRow.v, perRow.src, "$0 if the bank's CSV export is used"],
    [`Categorize ${Math.round(1000 * aiShare.v)} of 1,000 bank lines with AI (${Math.round(aiShare.v * 100)}% left after rules)`, 1000 * aiShare.v * perItem.v, `${perItem.src}; share ${aiShare.src.toLowerCase()}`, "falls as client memory grows"],
    ["Extract 100 receipts from photos or PDFs", 100 * perRcpt.v, perRcpt.src, ""],
    ["Categorize 100 receipts line by line", 100 * perItem.v * 1.6, perItem.src, "about 1.6× a bank line"],
  ];
  const total = rows.reduce((a, x) => a + x[1], 0);
  const haiku = PRICES["claude-haiku-5-5"];
  const cheaper = rows[1][1] * (haiku[0] / pin + haiku[1] / pout) / 2 + rows[3][1] * (haiku[0] / pin + haiku[1] / pout) / 2;
  return `${panelHead("Projected cost: 1,000 bank transactions and 100 receipts", `From this run's actual token usage where available, otherwise a stated estimate, at ${esc(model)} list prices.`)}
    <div class="panel-t"><table class="tbl cost"><tbody>${rows.map((x) => `<tr><td>${esc(x[0])}<div class="sub">${esc(x[2])}${x[3] ? " · " + esc(x[3]) : ""}</div></td><td class="right num">$${x[1].toFixed(2)}</td></tr>`).join("")}
      <tr class="dbl"><td>Total</td><td class="right num">$${total.toFixed(2)}</td></tr></tbody></table></div>
    <p class="sub" style="padding:4px 20px 20px">Levers: bank CSV exports instead of PDFs (statement extraction drops to $0), prompt caching of the chart of accounts across batches, and routing categorization to Claude Haiku 5.5, which would cut those two lines to roughly $${(rows[1][1] + rows[3][1] - cheaper > 0 ? cheaper : 0).toFixed(2)}, but only after it matches accuracy on the regression set.</p>`;
}

/* ------------------------------------------------------------------ DRAWER */
function openDrawer(type, id, keep = false) {
  S.drawer = { type, id };
  const body = $("#drawer-body");
  if (type === "txn") body.innerHTML = drawerTxn(S.T.get(id));
  else if (type === "receipt") body.innerHTML = drawerReceipt(S.R.get(id));
  else return;
  const dr = $("#drawer"), wasOpen = dr.classList.contains("open");
  dr.classList.add("open"); dr.setAttribute("aria-hidden", "false");
  if (!keep) $(".drawer-panel").scrollTop = 0;
  if (!wasOpen) $(".drawer-panel").focus({ preventScroll: true });
}
function closeDrawer() { S.drawer = null; const dr = $("#drawer"); dr.classList.remove("open"); dr.setAttribute("aria-hidden", "true"); }

const TRAIL_CLASS = { match: "ok", chosen: "ai", pass: "ok", proposed: "ok", confirmed: "ok", override: "ok", corrected: "warn", prior: "warn", warn: "warn", note: "warn", review: "warn", fail: "bad" };
const TRAIL_ICON = { verify: "shieldc", transfer: "swap", memory: "bookmark", rules: "scale", receipt: "receipt", ai: "cpu", guardrails: "shield", human: "user", final: "check" };
function trail(steps) {
  return `<ol class="trail">${steps.map((s) => `<li><span class="node ${s.stage === "ai" && s.outcome === "chosen" ? "ai" : TRAIL_CLASS[s.outcome] || ""}">${ic(TRAIL_ICON[s.stage] || "chev")}</span>
    <div class="ts"><b>${esc(STAGE_LABEL[s.stage] || cap(s.stage))}</b> · ${esc(label(s.outcome))}</div><div class="td">${esc(s.detail)}</div></li>`).join("")}</ol>`;
}
function accountSelect(current) {
  return `<select class="input" id="acct-select" aria-label="Account">${TYPE_ORDER.map(([t, n]) => {
    const opts = S.run.coa.filter((a) => a.type === t);
    return opts.length ? `<optgroup label="${n}">${opts.map((a) => `<option value="${esc(a.code)}" ${a.code === current ? "selected" : ""}>${esc(a.code)} · ${esc(a.name)}</option>`).join("")}</optgroup>` : "";
  }).join("")}</select>`;
}
function decisionSections(d, editable = false) {
  const a = S.A.get(d.account_code);
  return `<div class="dsec"><div class="row" style="margin-bottom:12px"><h3 style="margin:0;flex:1">Proposed account</h3>${editable ? `<button class="btn btn-sm" data-act="focus-change">${ic("edit")}Change</button>` : ""}</div>
      <div class="dec"><div><div class="dec-acct"><span class="code">${esc(d.account_code)}</span>${esc(a ? a.name : "Unknown account")}</div>
        <div class="sub" style="margin-top:4px">${esc(cap(label(d.nature)))} · ${method(d.method)}${d.rule_id ? ` · rule ${esc(d.rule_id)}` : ""}</div></div>${meter(d.confidence)}</div>
      ${d.reasoning ? `<p class="reason">${esc(d.reasoning)}</p>` : ""}
      ${d.question ? `<div class="ask">${ic("msg")}<div><b>Question for the owner</b>${esc(d.question)}</div></div>` : ""}
      ${d.ai ? `<div class="sub" style="margin-top:10px">AI: ${esc(d.ai.model)} · ${esc(d.ai.prompt_version)} · self-assessed ${pct(d.ai.raw_confidence)}${d.ai.alternative ? ` · alternative ${esc(d.ai.alternative)}` : ""}${d.ai.evidence && d.ai.evidence.length ? ` · evidence: ${d.ai.evidence.map(esc).join("; ")}` : ""}</div>` : ""}
    </div>
    <div class="dsec"><h3>How it was decided</h3>${trail(d.trail)}</div>
    ${d.factors.length ? `<div class="dsec"><h3>Confidence</h3><div class="factors">${d.factors.map((f, i) => `<div class="f"><span>${esc(f.label)}</span><span class="num ${i === 0 ? "" : f.delta >= 0 ? "up" : "down"}">${i === 0 ? pct(f.delta) : (f.delta >= 0 ? "+" : "−") + Math.abs(f.delta).toFixed(2)}</span></div>`).join("")}
      <div class="f"><span>Calibrated confidence</span><span class="num">${pct(d.confidence)}</span></div></div></div>` : ""}
    <div class="dsec"><h3>Guardrails, checked in code</h3><ul class="checklist">${d.guardrails.map((c) => `<li>${ico(c.status)}<div><b>${esc(c.name)}</b><div class="sub">${esc(c.detail)}</div></div></li>`).join("")}</ul></div>`;
}
function jeMini(id) {
  const j = S.J.get(id); if (!j) return "";
  return `<div class="dsec"><h3>Journal entry <span class="je-id" style="font-weight:400">${esc(j.id)}</span> <span class="sub" style="font-weight:400">· ${esc(cap(j.status.replace("_", " ")))}</span></h3>${jeCard(j, true)}</div>`;
}
function drawerHead(over, title, sub, amount, dir) {
  return `<div class="dh"><div class="dh-row"><div class="dh-t"><div class="over">${over}</div><h2 id="drawer-title">${esc(title)}</h2><div class="sub">${sub}</div></div>
    <div class="dh-amt num ${dir === "in" ? "pos" : ""}">${signed(dir, amount)}</div>
    <button class="btn btn-ghost icon-btn" data-act="close-drawer" aria-label="Close panel">${ic("x")}</button></div></div>`;
}
function drawerTxn(t) {
  if (!t) return "";
  const d = t.decision, doc = S.D.get(t.doc_id);
  const sa = S.run.statement_accounts.find((s) => s.key === t.account_key);
  let banner = "";
  if (t.status === "duplicate") banner = `<div class="note note-info">${ic("info")}<div>Same bank movement as ${ref("txn", t.linked_txn_id)} in another uploaded document, so it is excluded and not counted twice.</div></div>`;
  else if (t.status === "transfer_mirror") banner = `<div class="note note-info">${ic("swap")}<div>The receiving side of transfer ${ref("txn", t.linked_txn_id)}. One journal entry covers both statement lines.</div></div>`;
  else if (d && d.needs_review) banner = `<div class="note note-warn">${ic("alert")}<div><b>Needs review</b><ul>${d.review_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div></div>`;
  else if (d) banner = `<div class="note note-good">${ic("checkc")}<div><b>Proposed.</b> Passed every guardrail with ${pct(d.confidence)} confidence. Waiting for approval; nothing has been posted.</div></div>`;
  const twins = S.run.transactions.filter((x) => x.linked_txn_id === t.id && x.flags.includes("possible_duplicate")).map((x) => x.id);
  if (t.status === "active" && twins.length) banner += `<div class="note note-info">${ic("info")}<div>An identical charge (${twins.map((x) => ref("txn", x)).join(" ")}) appears later on the same statement. This one is treated as the original; the other is held for review as a possible double charge.</div></div>`;
  const rc = t.receipt_id && S.R.get(t.receipt_id);
  return `${drawerHead(`${ic(sa && sa.kind === "credit_card" ? "card" : "bank")}${esc(stmtLabel(t.account_key))} · ${esc(t.id)}`, t.description, `${dlong(t.date)} · ${esc(t.merchant)}`, t.amount, t.direction)}
    ${banner ? `<div class="dsec">${banner}</div>` : ""}
    ${d ? decisionSections(d, t.status === "active") : ""}
    ${t.je_id ? jeMini(t.je_id) : ""}
    ${rc ? `<div class="dsec"><h3>Receipt ${esc(rc.id)}</h3>${receiptBlock(rc)}</div>` : ""}
    ${t.status === "active" && d ? `<div class="dsec" id="change"><h3>Change the account</h3>${accountSelect(d.account_code)}
      <label class="check" style="margin-top:12px"><input type="checkbox" id="remember" checked><span>Remember for “${esc(t.merchant)}”, and apply it to similar transactions now and in future uploads</span></label>
      <div class="row wrap" style="margin-top:14px"><input class="input" id="reviewer" placeholder="Your name" aria-label="Your name" value="${esc(localStorage.getItem("metz_reviewer") || "")}" style="width:200px">
        <button class="btn btn-primary" data-act="save-decision" data-id="${esc(t.id)}">Save decision</button></div>
      <p class="sub" style="margin-top:10px">Your decision goes through the same guardrails as the AI's. A loan deposit, for example, can't be booked as revenue.</p></div>` : ""}
    <div class="dsec"><h3>Source</h3><div class="kv">
      <span class="k">Document</span><span>${doc ? `${esc(doc.filename)} ${ref("doc", doc.id)}` : "—"}</span>
      <span class="k">Location</span><span>${t.source.page ? `Page ${t.source.page}, ` : ""}row ${esc(t.source.row ?? "—")}</span>
      <span class="k">As printed</span><span class="mono">${esc(t.source.text || t.description)}</span>
      <span class="k">Running balance</span><span class="num">${money(t.balance)}</span>
      ${t.corrected ? `<span class="k">Correction</span><span>${esc(t.corrected)}</span>` : ""}</div>
      <button class="btn btn-sm" style="margin-top:14px" data-act="view-source" data-id="${esc(t.id)}">View in document${ic("arrow")}</button></div>`;
}
function drawerReceipt(rc) {
  if (!rc) return "";
  if (rc.matched_txn_id) return drawerTxn(S.T.get(rc.matched_txn_id));
  const d = rc.decision;
  return `${drawerHead(`${ic("receipt")}${esc(cap(rc.doc_kind))} · ${esc(rc.id)}`, rc.merchant, dlong(rc.date), rc.total, "out")}
    ${d ? decisionSections(d) : ""}<div class="dsec"><h3>${esc(cap(rc.doc_kind))}</h3>${receiptBlock(rc)}</div>${rc.je_id ? jeMini(rc.je_id) : ""}`;
}

/* ------------------------------------------------------------------ actions */
function go(tab) {
  S.tab = tab; closeDrawer();
  history.replaceState(null, "", `#run=${S.runId}&tab=${S.tab}`);
  renderResults(); window.scrollTo({ top: 0 });
}

async function act(a, el) {
  const id = el.dataset.id;
  switch (a) {
    case "home": case "new":
      closeDrawer(); history.replaceState(null, "", "/"); S.files = []; S.samples = []; renderHome(); window.scrollTo({ top: 0 }); break;
    case "open-run":
      closeDrawer(); clearTimeout(S.pollTimer); S.runId = id; S.tab = "overview"; S.docSel = null; S.blobs = {}; S.run = null;
      history.replaceState(null, "", `#run=${id}`); poll(); break;
    case "pick-files": $("#file-input").click(); break;
    case "remove-file":
      if (el.dataset.sample === "true") S.samples.splice(Number(el.dataset.i), 1); else S.files.splice(Number(el.dataset.i), 1);
      renderFiles(); break;
    case "use-samples":
      S.samples = el.dataset.names.split("|").filter(Boolean);
      if (!S.profile.business_name) { S.profile.business_name = "Northside Café Inc."; S.profile.owner_name = "Priya Shah"; renderHome(); }
      renderFiles(); toast(`Sample set added: ${plural(S.samples.length, "document")} for a two-location café`); break;
    case "run": startRun(); break;
    case "tab": if (S.run) go(el.dataset.tab); break;
    case "open-txn": openDrawer("txn", id); break;
    case "open-receipt": openDrawer("receipt", id); break;
    case "close-drawer": closeDrawer(); break;
    case "focus-change": { const c = $("#change"); if (c) { c.scrollIntoView({ behavior: "smooth", block: "start" }); $("#acct-select").focus({ preventScroll: true }); } break; }
    case "ref": {
      const type = el.dataset.type;
      if (type === "txn") openDrawer("txn", id);
      else if (type === "receipt") openDrawer("receipt", id);
      else if (type === "doc") { S.docSel = id; go("documents"); }
      else if (type === "je") { S.jeFilter = "all"; go("journal"); flash(`je-${id}`); }
      else if (type === "account") { S.showUnused = true; go("coa"); flash(`acct-${id}`); }
      break;
    }
    case "view-source": { const t = S.T.get(id); S.docSel = t.doc_id; go("documents"); flash(`src-${id}`); break; }
    case "doc-select": S.docSel = id; renderTab(); break;
    case "open-original": {
      if (!S.blobs[id]) { S.docSel = id; await loadPreview(); }
      if (S.blobs[id]) window.open(S.blobs[id], "_blank", "noopener"); else toast("The original file is not available", true);
      break;
    }
    case "tx-filter": S.txFilter = el.dataset.k; renderTab(); break;
    case "fact-group": S.factGroup = el.dataset.k; renderTab(); break;
    case "chart-table": S.chartTable = !S.chartTable; renderTab(); break;
    case "fact": {
      S.factGroup = "all";
      if (S.tab !== "analysis") go("analysis"); else renderTab();
      flash(`fact-${id}`); break;
    }
    case "ask-suggest": askSol(el.dataset.q); break;
    case "sol-regen": {
      if (S.asking) break;
      S.asking = true; renderTab();
      try {
        const res = await api(`/api/runs/${S.runId}/sol`, { method: "POST", body: {} });
        const v = res.sol.validation || {};
        toast(`Analysis rewritten ${res.sol.source === "ai" ? "by Claude" : "by rules"}: ${v.passed || 0} of ${v.checked || 0} statements passed the evidence check`);
      } catch (e) { toast(e.message, true); }
      S.asking = false; await refresh(); break;
    }
    case "je-filter": S.jeFilter = el.dataset.k; renderTab(); break;
    case "toggle-unused": S.showUnused = el.checked; renderTab(); break;
    case "approve-je": case "approve-high": {
      const who = localStorage.getItem("metz_reviewer") || "Reviewer";
      try {
        const res = await api(`/api/runs/${S.runId}/approve`, { method: "POST", body: a === "approve-high" ? { mode: "high_confidence", user: who } : { entry_ids: [id], user: who } });
        if (res.errors.length) toast(res.errors.join(" · "), true); else toast(`Approved ${plural(res.approved.length, "entry", "entries")}. Ready for the ledger service; nothing was posted by AI.`);
        await refresh();
      } catch (e) { toast(e.message, true); }
      break;
    }
    case "save-decision": {
      const code = $("#acct-select").value, remember = $("#remember").checked, who = ($("#reviewer").value || "").trim() || "Reviewer";
      localStorage.setItem("metz_reviewer", who);
      try {
        const res = await api(`/api/runs/${S.runId}/decisions`, { method: "POST", body: { txn_id: id, account_code: code, remember, user: who } });
        const n = res.updated.length - 1;
        toast(res.learned ? `Saved. Learned “${res.learned.merchant_key}” → ${res.learned.account_name}${n ? ` and applied it to ${plural(n, "similar transaction")}` : ""}. Journal and reconciliation rebuilt.` : "Saved. Journal and reconciliation rebuilt.");
        await refresh();
      } catch (e) { toast(e.message, true); }
      break;
    }
    case "coa-approve-all":
      try { await api(`/api/runs/${S.runId}/coa`, { method: "POST", body: { codes: null, user: localStorage.getItem("metz_reviewer") || "Reviewer" } }); toast("Chart of accounts approved"); await refresh(); } catch (e) { toast(e.message, true); }
      break;
    case "coa-rename": {
      const a0 = S.A.get(el.dataset.code); const name = prompt(`Rename account ${a0.code}`, a0.name);
      if (name && name.trim() && name !== a0.name) {
        try { await api(`/api/runs/${S.runId}/coa`, { method: "POST", body: { codes: [], rename: { [a0.code]: name }, user: localStorage.getItem("metz_reviewer") || "Reviewer" } }); await refresh(); toast(`Renamed ${a0.code} to “${name.trim()}”`); } catch (e) { toast(e.message, true); }
      }
      break;
    }
    case "memory-reset":
      if (confirm("Forget all learned rules for this client?")) { await api("/api/memory/reset", { method: "POST", body: {} }); loadMemory(); toast("Learned rules cleared"); }
      break;
    case "export": {
      try {
        const res = await api(`/api/runs/${S.runId}/export`, { raw: true });
        const url = URL.createObjectURL(await res.blob());
        const a2 = document.createElement("a"); a2.href = url; a2.download = `metz-run-${S.runId}.json`; a2.click(); setTimeout(() => URL.revokeObjectURL(url), 2000);
      } catch (e) { toast(e.message, true); }
      break;
    }
  }
}

function flash(elId) {
  setTimeout(() => { const el = document.getElementById(elId); if (el) { el.scrollIntoView({ behavior: "smooth", block: "center" }); el.classList.add("flash"); } }, 120);
}

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-act]");
  if (!el) return;
  if (el.tagName === "A") e.preventDefault();
  if (el.tagName === "INPUT" && el.type === "checkbox" && el.dataset.act !== "toggle-unused") return;
  act(el.dataset.act, el);
});
document.addEventListener("input", (e) => {
  if (e.target.id === "tx-search") {
    S.txSearch = e.target.value; const pos = e.target.selectionStart; renderTab();
    const s = $("#tx-search"); s.focus(); s.setSelectionRange(pos, pos);
  }
});
document.addEventListener("submit", (e) => {
  if (e.target.id === "ask-form") { e.preventDefault(); askSol($("#ask-q").value); }
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && S.drawer) closeDrawer(); });

/* hover tooltips for chart marks and meters */
const tipEl = document.createElement("div"); tipEl.className = "tip hidden"; tipEl.setAttribute("role", "tooltip"); document.body.appendChild(tipEl);
document.addEventListener("mousemove", (e) => {
  const t = e.target.closest("[data-tip]");
  if (!t) { tipEl.classList.add("hidden"); return; }
  tipEl.textContent = t.dataset.tip; tipEl.classList.remove("hidden");
  tipEl.style.left = Math.min(e.clientX + 14, window.innerWidth - 310) + "px"; tipEl.style.top = e.clientY + 16 + "px";
});

init();
