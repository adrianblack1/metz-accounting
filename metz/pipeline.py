"""Pipeline orchestration, human decisions and approvals."""
from __future__ import annotations

import hashlib
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import ENGINE_VERSION, analytics, history, ingest, ledger, matching, settlement, sol
from .categorize import Categorizer
from .coa import Chart, INDUSTRIES, infer_industry
from .findings import close_readiness, collect
from .llm import ClaudeClient, LLMError
from .models import Decision, Document, TrailStep, now_iso
from .store import MemoryStore, Run
from .validate import check_receipt, check_statement

NATURE_BY_TYPE = {"revenue": "revenue", "other_income": "interest", "cogs": "cost_of_goods_sold",
                  "expense": "operating_expense", "asset": "asset_purchase", "liability": "internal_transfer",
                  "equity": "owner_contribution"}


def add_document(run: Run, filename: str, data: bytes, mime: str = "") -> Document:
    doc = Document(id=run.next_id("D"), filename=filename, mime=mime, size=len(data),
                   sha256=hashlib.sha256(data).hexdigest())
    run.documents.append(doc)
    run.files[doc.id] = data
    return doc


def _timed(run: Run, key: str, fn):
    run.set_stage(key, "running")
    t0 = time.time()
    detail = fn() or ""
    run.set_stage(key, "done", detail, int((time.time() - t0) * 1000))


def process(run: Run, llm: ClaudeClient, memory: MemoryStore) -> None:
    run.status = "running"
    run.audit_note("pipeline", "Run started", f"{len(run.documents)} document(s); AI {'enabled' if llm.enabled else 'disabled: ' + llm.reason}")
    try:
        _timed(run, "ingest", lambda: _ingest(run, llm))
        _timed(run, "verify", lambda: _verify(run))
        _timed(run, "match", lambda: _match(run))
        _timed(run, "coa", lambda: _coa(run, llm))
        _timed(run, "categorize", lambda: _categorize(run, llm, memory))
        _timed(run, "journal", lambda: _journal(run))
        _timed(run, "reconcile", lambda: _reconcile(run))
        _timed(run, "analysis", lambda: _analysis(run, llm))
        run.status = "done"
        run.audit_note("pipeline", "Run complete", "All outputs are proposals; nothing was posted")
    except Exception as e:  # surfaced to the UI, never swallowed
        run.status = "error"
        run.error = f"{type(e).__name__}: {e}"
        for s in run.stages:
            if s["status"] == "running":
                s["status"] = "error"
        run.audit_note("pipeline", "Run failed", traceback.format_exc()[-1500:])
    run.version += 1


# ---------------------------------------------------------------- stages
def _kv(d: dict) -> str:
    return " · ".join(f"{str(k).replace('_', ' ')}: {v}" for k, v in d.items())


def _ingest(run: Run, llm: ClaudeClient) -> str:
    seen: dict[str, str] = {}
    ai_jobs = []
    extractions: dict[str, dict] = {}
    for doc in run.documents:
        data = run.files[doc.id]
        if doc.sha256 in seen:
            doc.status, doc.kind = "duplicate", "duplicate"
            doc.notes.append(f"Identical to {seen[doc.sha256]} - ignored")
            continue
        seen[doc.sha256] = doc.id
        fmt_ = ingest.detect_format(doc.filename, data)
        doc.status = "extracting"
        try:
            if fmt_ in {"csv", "xlsx"}:
                rows = ingest.read_csv_rows(data) if fmt_ == "csv" else ingest.read_xlsx_rows(data)
                ex = ingest.parse_any_table(rows, doc.filename)
                extractions[doc.id] = ex
                doc.method = f"{fmt_}-parser (deterministic, no AI cost)"
                n = (len(ex.get("transactions") or []) or len(ex.get("payouts") or []) or len(ex.get("gl_rows") or [])
                     or len((ex.get("financial_statement") or {}).get("lines") or []))
                run.audit_note("ingest", f"Parsed {doc.filename}", f"{ex['document_type'].replace('_', ' ')}: {n} rows",
                               actor="table-parser")
            elif fmt_ in {"pdf", "png", "jpeg", "gif", "webp", "raster"}:
                cached = None if llm.enabled else ingest.cached_sample_extraction(doc.sha256)
                if cached:
                    extractions[doc.id] = cached
                    doc.method = "offline replay of a bundled sample (no AI call made)"
                    doc.notes.append("AI is not configured on this server; this known sample was replayed from its recorded extraction")
                elif llm.enabled:
                    ai_jobs.append((doc, data, fmt_))
                else:
                    raise LLMError(f"Reading PDFs and images needs the AI step: {llm.reason}")
            elif fmt_ == "heic":
                raise ValueError("HEIC photos are not supported - export as JPG or PDF")
            else:
                raise ValueError("Unsupported file type - use PDF, JPG/PNG, CSV or XLSX")
        except Exception as e:
            doc.status, doc.error = "error", str(e)

    def work(job):
        doc, data, fmt_ = job
        return doc, ingest.ai_extract(llm, doc, data, fmt_)

    if ai_jobs:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(work, j) for j in ai_jobs]
            for (doc, _, _), fut in zip(ai_jobs, futures):
                try:
                    _, (ex, event) = fut.result()
                    run.add_audit(event)
                    extractions[doc.id] = ex
                    doc.method = f"Claude vision extraction ({event.model}, {event.prompt_version})"
                except Exception as e:
                    doc.status, doc.error = "error", str(e)
    for doc in run.documents:  # materialize in upload order -> stable ids
        if doc.id in extractions and doc.status != "error":
            try:
                ingest.materialize(run, doc, extractions[doc.id])
                doc.status = "done"
            except Exception as e:
                doc.status, doc.error = "error", f"Could not interpret extraction: {e}"
    ok = sum(1 for d in run.documents if d.status == "done")
    return f"{ok}/{len(run.documents)} documents · {len(run.txns)} transactions · {len(run.receipts)} receipts"


def _verify(run: Run) -> str:
    fails = 0
    for doc in run.documents:
        if doc.status != "done":
            continue
        if doc.kind in {"bank_statement", "credit_card_statement"}:
            rows = [run.txn(t) for t in doc.txn_ids]
            doc.checks = check_statement(run.doc_statements[doc.id], rows, run.doc_printed_totals.get(doc.id, {}))
        elif doc.kind in {"receipt", "invoice", "sales_invoice"} and doc.receipt_id:
            doc.checks = check_receipt(run.receipt(doc.receipt_id), run.profile)
        fails += sum(1 for c in doc.checks if c.status == "fail")
    passed = sum(1 for d in run.documents for c in d.checks if c.status == "pass")
    run.audit_note("verify", "Deterministic verification", f"{passed} checks passed, {fails} failed")
    return f"{passed} checks passed · {fails} failed"


def _match(run: Run) -> str:
    run.match_stats = matching.dedupe(run)
    run.match_stats["transfer_pairs"] = matching.match_transfers(run)
    run.match_stats["receipts_matched"] = matching.match_receipts(run)
    if run.payouts:
        ps = settlement.match_payouts(run)
        run.match_stats.update({"payouts_matched": ps["matched"], "payouts_in_transit": ps["in_transit"],
                                "deposits_without_report": ps["unmatched_deposits"]})
    if any(r.doc_kind == "sales_invoice" for r in run.receipts):
        run.match_stats["customer_payments"] = settlement.match_sales_invoices(run)
    locs = settlement.detect_locations(run)
    s = run.match_stats
    run.audit_note("match", "Duplicates / transfers / receipts / payouts", _kv(s)
                   + (f" · locations: {', '.join(locs)}" if len(locs) > 1 else ""))
    extra = f" · {s['payouts_matched']}/{s['payouts_matched'] + s['payouts_in_transit']} payout(s) matched" if run.payouts else ""
    return (f"{s['transfer_pairs']} transfer pair(s) · {s['receipts_matched']} receipt match(es) · "
            f"{s['possible_duplicates']} possible duplicate(s)" + extra)


def _coa(run: Run, llm: ClaudeClient | None = None) -> str:
    descs = [t.description for t in run.txns] + [r.merchant for r in run.receipts] + \
            [ln.description for r in run.receipts for ln in r.lines]
    inferred = infer_industry(descs, run.profile.get("business_name", ""))
    chosen = run.profile.get("industry") or "auto"
    if chosen != "auto" and chosen in INDUSTRIES:
        run.industry = {**inferred, "key": chosen, "label": INDUSTRIES[chosen], "source": "profile",
                        "inferred_key": inferred["key"], "inferred_label": inferred["label"], "confidence": 1.0}
    else:
        run.industry = {**inferred, "source": "inferred"}
    chart = Chart(run.profile, run.industry["key"])
    chart.seed_template()
    for sa in run.accounts.values():
        chart.add_statement_account(sa)
    for proc in sorted({p.processor for p in run.payouts}):
        chart.ensure(f"clearing:{proc}", f"{proc} payout report uploaded")
    run.chart = chart
    run.audit_note("coa", "Chart of accounts seeded", f"{run.industry['label']} template + {len(run.accounts)} statement account(s)")
    h = history.apply_history(run, chart, llm) if (run.statements or run.gl_rows) else {}
    extra = ""
    if h:
        extra = f" · {h['mapped']} prior-statement line(s) mapped"
        if h.get("classifier", {}).get("rows"):
            extra += f" · learned {h['classifier']['rows']} ledger rows"
    return f"{run.industry['label']} ({run.industry['source']}) · {len(chart.accounts)} accounts" + extra


def _categorize(run: Run, llm: ClaudeClient, memory: MemoryStore) -> str:
    cat = Categorizer(run, run.chart, llm, memory, run.tenant_id)
    run.cat_stats = cat.categorize()
    s = run.cat_stats
    run.audit_note("categorize", "Categorization complete", _kv(s), actor=f"{ENGINE_VERSION} + rules")
    decided = [t.decision for t in run.txns if t.status == "active" and t.decision]
    counts: dict[str, int] = {}
    for d in decided:
        counts[d.method] = counts.get(d.method, 0) + 1
    names = {"transfer-match": "transfer match", "ar-match": "invoice payment", "memory": "memory", "rule": "rules",
             "history": "client history", "ai": "AI", "ai+rule": "AI + rule", "ai+research": "AI + research",
             "receipt+ai": "receipt + AI", "fallback": "unresolved", "human": "human"}
    parts = [f"{names.get(k, k)} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
    loose = [r.decision for r in run.receipts if r.status == "active" and not r.matched_txn_id and r.decision]
    if loose:
        parts.append(f"{len(loose)} unmatched receipt(s)")
    to_review = sum(1 for d in decided + loose if d.needs_review)
    return " · ".join(parts + [f"{to_review} to review"])


def _journal(run: Run) -> str:
    run.entries = ledger.build_entries(run, run.chart)
    _restore_approvals(run)
    bal = sum(1 for je in run.entries if je.balanced)
    run.audit_note("journal", "Journal entries generated", f"{len(run.entries)} entries, {bal} balanced; status = proposed (not posted)")
    return f"{len(run.entries)} entries · {bal} balanced"


def _reconcile(run: Run) -> str:
    chart = run.chart
    run.recon = ledger.reconcile(run, run.entries, chart)
    run.tb = ledger.trial_balance(run.entries, chart)
    run.pnl = ledger.profit_and_loss(run.entries, chart)
    run.findings = collect(run, chart, run.entries, run.recon, run.pnl)
    run.readiness = close_readiness(run, chart, run.entries, run.recon, run.findings)
    run.by_location = ledger.pnl_by_location(run, run.entries, chart)
    _usage(run)
    run.analytics = analytics.build(run)
    if run.sol:  # after a human decision: the rules narrative refreshes; an AI narrative is flagged stale
        if run.sol.get("source") == "ai":
            run.sol["stale"] = run.sol.get("facts_hash") != sol.facts_hash(run.analytics)
        else:
            run.sol = sol.analyze(run, None)
    rec = sum(1 for r in run.recon if r["reconciled"])
    return f"{rec}/{len(run.recon)} accounts reconciled · {len(run.findings)} findings · readiness {run.readiness['score']}%"


def _analysis(run: Run, llm: ClaudeClient) -> str:
    run.sol = sol.analyze(run, llm)
    v = run.sol.get("validation") or {}
    return (f"{len(run.analytics.get('facts', []))} verified facts · "
            + ("Claude narrative" if run.sol.get("source") == "ai" else "rules narrative")
            + f" · {v.get('passed', 0)}/{v.get('checked', 0)} statements passed validation")


def regenerate_sol(run: Run, llm: ClaudeClient) -> dict:
    with run.lock:
        run.sol = sol.analyze(run, llm)
        run.version += 1
        return run.sol


def _usage(run: Run) -> None:
    for a in run.chart.accounts.values():
        a.usage_count, a.usage_amount, a.examples = 0, a.usage_amount * 0, []
    for je in run.entries:
        if je.kind == "opening_balance":
            continue
        for ln in je.lines:
            a = run.chart.get(ln.account_code)
            if a is None:
                continue
            a.usage_count += 1
            a.usage_amount += max(ln.debit, ln.credit)
            ex = (ln.memo or "")[:30]
            if ex and ex not in a.examples and len(a.examples) < 3:
                a.examples.append(ex)


# ---------------------------------------------------------------- approvals & human decisions
def _signature(je) -> str:
    return "|".join(f"{ln.account_code}:{ln.debit}:{ln.credit}" for ln in je.lines)


def _approval_key(je) -> str:
    return ",".join(je.source_txn_ids) or (je.source_receipt_id or je.memo)


def _restore_approvals(run: Run) -> None:
    for je in run.entries:
        a = run.approvals.get(_approval_key(je))
        if a and a["signature"] == _signature(je) and je.balanced:
            je.status, je.approved_by, je.approved_at = "approved", a["by"], a["at"]


def recompute(run: Run) -> None:
    with run.lock:
        _journal(run)
        _reconcile(run)
        run.version += 1


def approve_entries(run: Run, je_ids: list[str], user: str) -> tuple[list[str], list[str]]:
    approved, errors = [], []
    sus = run.chart.roles.get("suspense")
    with run.lock:
        for je in run.entries:
            if je.id not in je_ids:
                continue
            if not je.balanced:
                errors.append(f"{je.id}: unbalanced entries can never be approved")
                continue
            if sus and any(ln.account_code == sus for ln in je.lines):
                errors.append(f"{je.id}: choose an account instead of Suspense first")
                continue
            je.status, je.approved_by, je.approved_at = "approved", user, now_iso()
            run.approvals[_approval_key(je)] = {"signature": _signature(je), "by": user, "at": je.approved_at}
            for tid in je.source_txn_ids:
                t = run.txn(tid)
                if t and t.decision and t.decision.needs_review:
                    t.decision.trail.append(TrailStep("human", "confirmed", f"Reviewed and approved by {user}"))
                    t.decision.needs_review = False
            approved.append(je.id)
        run.audit_note("approval", f"{len(approved)} entr(y/ies) approved by {user}",
                       "Approval = ready for posting by the ledger service. The AI service has no posting capability.",
                       actor=user)
        _reconcile(run)
        run.version += 1
    return approved, errors


def human_decision(run: Run, memory: MemoryStore, txn_id: str, account_code: str, remember: bool, user: str) -> dict:
    chart = run.chart
    with run.lock:
        t = run.txn(txn_id)
        if t is None or t.status != "active":
            raise ValueError("Unknown or inactive transaction")
        acct = chart.get(account_code)
        if acct is None:
            raise ValueError("Unknown account")
        old = t.decision
        nature = old.nature if old and chart.type_of(old.account_code) == acct.type else NATURE_BY_TYPE.get(acct.type, "unknown")
        d = Decision(account_code, nature, "human", 1.0, reasoning=f"Set by {user}",
                     trail=(list(old.trail) if old else []) + [TrailStep("human", "override",
                            f"{user}: {old.account_code + ' ' + chart.name(old.account_code) if old else '—'} → {account_code} {acct.name}")])
        cat = Categorizer(run, chart, None, memory, run.tenant_id)
        d.guardrails = cat.guardrails(t, d, t.amount, t.direction)
        fails = [c for c in d.guardrails if c.status == "fail"]
        if fails:
            raise ValueError("Guardrail: " + fails[0].detail + " - humans are held to the same accounting rules")
        t.decision = d
        if t.receipt_id:
            r = run.receipt(t.receipt_id)
            for ln in r.lines:
                if ln.business_use:
                    ln.account_code = account_code
        updated = [t.id]
        learned = None
        if remember:
            learned = memory.remember(run.tenant_id, t.merchant_key, t.direction, account_code, acct.name, nature, user,
                                      t.description)
            for o in run.txns:
                if o.id == t.id or o.status != "active" or o.merchant_key != t.merchant_key or o.direction != t.direction:
                    continue
                if o.decision and o.decision.method in {"human", "transfer-match"}:
                    continue
                od = Decision(account_code, nature, "memory", 0.97,
                              reasoning=f"Learned from {user}'s decision on {t.id} ('{t.merchant}' → {acct.name})",
                              trail=(list(o.decision.trail) if o.decision else []) + [
                                  TrailStep("memory", "match", f"Applied the rule learned from {t.id}")])
                od.guardrails = cat.guardrails(o, od, o.amount, o.direction)
                if any(c.status == "fail" for c in od.guardrails):
                    continue
                if "possible_duplicate" in o.flags:
                    od.review_reasons.append(f"Possible duplicate charge - identical to {o.linked_txn_id}")
                    od.needs_review = True
                o.decision = od
                updated.append(o.id)
        run.audit_note("review", f"{user} set {t.id} → {account_code} {acct.name}",
                       (f"Remembered for '{t.merchant}' ({len(updated) - 1} similar updated)" if remember else "One-off decision"),
                       actor=user)
        recompute(run)
        return {"updated": updated, "learned": learned}


def approve_coa(run: Run, codes: list[str] | None, user: str, rename: dict | None = None) -> int:
    n = 0
    with run.lock:
        for a in run.chart.accounts.values():
            if rename and a.code in rename and rename[a.code].strip():
                a.name = rename[a.code].strip()[:80]
                n += 1
            if codes is None or a.code in codes:
                if a.status != "approved":
                    a.status = "approved"
                    n += 1
        run.audit_note("coa", f"Chart of accounts updated by {user}", f"{n} change(s)", actor=user)
        recompute(run)
    return n
