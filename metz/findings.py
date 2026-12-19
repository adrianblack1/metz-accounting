"""Findings (exceptions), close-readiness checklist and evidence-backed insights.

Every finding and insight links to the transactions / documents / accounts it is based on.
Insights state what CANNOT be concluded from the uploaded data instead of guessing.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from .models import Finding
from .money import ZERO, fmt, q

ITC_RATES = {"ON": Decimal("13"), "NB": Decimal("15"), "NL": Decimal("15"), "PE": Decimal("15"), "NS": Decimal("14")}


def collect(run, chart, entries, recon, pnl) -> list[Finding]:
    F: list[Finding] = []

    def add(sev, cat, title, detail, refs=None, suggestion=""):
        F.append(Finding(f"F{len(F) + 1:03d}", sev, cat, title, detail, refs or [], suggestion))

    # --- document / extraction problems
    for doc in run.documents:
        if doc.status == "error":
            add("critical", "extraction", f"Could not process {doc.filename}", doc.error or "", [{"type": "doc", "id": doc.id}])
        if doc.status == "duplicate":
            add("info", "duplicate", f"{doc.filename} is an exact copy of another upload", "Ignored (identical file hash).",
                [{"type": "doc", "id": doc.id}])
        for c in doc.checks:
            if c.status == "fail":
                add("critical", "verification", f"{doc.filename}: {c.name} failed", c.detail,
                    [{"type": "doc", "id": doc.id}] + [{"type": "txn", "id": x} for x in c.refs],
                    "Compare the flagged rows with the original document")
            elif c.status == "warn":
                add("warning", "verification", f"{doc.filename}: {c.name}", c.detail, [{"type": "doc", "id": doc.id}])
        if doc.legibility in {"partially_legible", "poor"}:
            add("warning", "extraction", f"{doc.filename} is {doc.legibility.replace('_', ' ')}",
                "Extraction may be incomplete; balance checks above show whether figures still reconcile.",
                [{"type": "doc", "id": doc.id}])
    for t in run.txns:
        if t.corrected:
            add("info", "verification", f"Extraction auto-corrected on {t.date}", t.corrected, [{"type": "txn", "id": t.id}])

    # --- duplicates
    overlap = [t for t in run.txns if t.status == "duplicate"]
    if overlap:
        add("info", "duplicate", f"{len(overlap)} transaction(s) appeared in two uploaded documents",
            "The same bank movement was uploaded twice (overlapping statements or the same statement in two formats). "
            "Copies are excluded so nothing is double-counted.", [{"type": "txn", "id": t.id} for t in overlap[:20]])
    for t in run.txns:
        if "possible_duplicate" in t.flags and t.status == "active":
            add("warning", "duplicate", f"Possible duplicate charge: {t.merchant} {fmt(t.amount)} on {t.date}",
                f"Identical merchant, amount and date as {t.linked_txn_id}. Both debits really left the account, so both "
                f"stay in the books (the bank must reconcile); if the supplier double-charged, request a refund and "
                f"reclassify one to a vendor receivable.",
                [{"type": "txn", "id": t.linked_txn_id}, {"type": "txn", "id": t.id}],
                "Check the supplier statement / invoice numbers")
    for r in run.receipts:
        if r.status == "duplicate":
            add("warning", "duplicate", f"Duplicate receipt: {r.merchant} {fmt(r.total)}", "Same merchant, date and total as another receipt; ignored.",
                [{"type": "receipt", "id": r.id}])

    # --- transfers / card payments
    pairs = [t for t in run.txns if t.decision and t.decision.method == "transfer-match"]
    if pairs:
        add("info", "transfer", f"{len(pairs)} internal transfer(s) matched across uploaded accounts",
            "Both sides found (e.g. card payment from chequing = payment received on the card). Booked once, kept off the P&L.",
            [{"type": "txn", "id": t.id} for t in pairs])
    for role, code in chart.roles.items():
        if role.startswith("cc:"):
            add("warning", "missing_document", f"Card ••{role[3:]} is paid from the bank but its statement was not uploaded",
                "Purchases on that card are not yet in the books; the payments sit in its liability account.",
                [{"type": "account", "id": code}], "Upload the card statement for the same period")
        if role.startswith("savings:"):
            add("info", "missing_document", f"Savings ••{role[8:]} statement not uploaded",
                "Transfers to it are recorded as an asset; upload it to reconcile.", [{"type": "account", "id": code}])
    b = defaultdict(lambda: ZERO)
    for je in entries:
        for ln in je.lines:
            b[ln.account_code] += ln.debit - ln.credit
    tc = chart.roles.get("transfer_clearing")
    if tc and q(b.get(tc, ZERO)) != ZERO:
        add("warning", "clearing", f"Transfers clearing holds {fmt(b[tc])}",
            "One side of an internal transfer is missing; upload the other account's statement.", [{"type": "account", "id": tc}])

    # --- clearing accounts (processors)
    for a in chart.sorted_accounts():
        if a.subtype == "clearing" and a.code != tc and q(b.get(a.code, ZERO)) != ZERO:
            src = a.name.replace(" Clearing", "")
            add("warning", "clearing", f"{a.name}: {fmt(abs(b[a.code]))} of payouts not yet recognized as sales",
                f"Payouts are net of fees, refunds and chargebacks (and include tax collected). Upload the {src} payout/sales report "
                f"to book gross sales, HST collected, processing fees and refunds; the clearing account should then return to zero.",
                [{"type": "account", "id": a.code}], f"Upload the {src} payout report for the period")

    # --- loans, capitalization, personal, suspense
    loans = [t for t in run.txns if t.decision and t.decision.nature == "loan_payment"]
    if loans:
        add("warning", "loan", f"{len(loans)} loan payment(s) need a principal / interest split",
            f"{fmt(sum(t.amount for t in loans))} booked to the loan liability for now. The interest portion is an expense; "
            "the lender statement or amortization schedule gives the split.", [{"type": "txn", "id": t.id} for t in loans],
            "Upload the loan statement")
    caps = [t for t in run.txns if t.decision and any(c.name == "Capitalization policy" for c in t.decision.guardrails)]
    for t in caps:
        c = next(c for c in t.decision.guardrails if c.name == "Capitalization policy")
        add("warning" if c.status == "warn" else "info", "capitalization", f"Capital asset decision: {t.merchant} {fmt(t.amount)}",
            c.detail + ". Capitalized assets are depreciated (CCA) rather than expensed.", [{"type": "txn", "id": t.id}])
    owner_out = chart.owner_out()
    personal = [t for t in run.txns if t.decision and t.decision.account_code == owner_out and t.direction == "out"]
    personal_lines = [(r, ln) for r in run.receipts for ln in r.lines if not ln.business_use]
    if personal or personal_lines:
        amt = sum((t.amount for t in personal), ZERO) + sum((ln.amount for _, ln in personal_lines), ZERO)
        add("info", "personal", f"Personal spending identified: {fmt(amt)}",
            f"Charged to {chart.name(owner_out)} (no ITC claimed). Keeping personal spending out of business expenses "
            "protects the deduction and the ITC claim.",
            [{"type": "txn", "id": t.id} for t in personal] + [{"type": "receipt", "id": r.id} for r, _ in personal_lines])
    sus = chart.roles.get("suspense")
    if sus and q(b.get(sus, ZERO)) != ZERO:
        items = [t for t in run.txns if t.decision and t.decision.account_code == sus]
        add("warning", "review", f"Suspense holds {fmt(abs(b[sus]))} across {len(items)} item(s)",
            "Items the system could not classify with confidence. They are parked, not guessed.",
            [{"type": "txn", "id": t.id} for t in items])

    # --- receipts
    for r in run.receipts:
        if r.status == "active" and not r.matched_txn_id:
            add("warning", "receipt", f"Receipt not matched: {r.merchant} {fmt(r.total)} ({r.date})",
                ("Card ••" + r.card_last4 + " is not among the uploaded statements. " if r.card_last4 else "")
                + "Recorded as paid personally (owed to the owner) pending confirmation.",
                [{"type": "receipt", "id": r.id}], "Upload that card's statement, or confirm it was paid personally")
        if r.status == "active" and r.tip is None and r.matched_txn_id:
            t = run.txn(r.matched_txn_id)
            if r.total is not None and t.amount != r.total:
                add("info", "receipt", f"{r.merchant}: card charged {fmt(t.amount)} vs receipt {fmt(r.total)}",
                    "Difference treated as a tip added at the terminal and spread over the business lines.",
                    [{"type": "receipt", "id": r.id}, {"type": "txn", "id": t.id}])
    prov = run.profile.get("province", "ON")
    if run.profile.get("country", "CA") == "CA" and run.profile.get("gst_registered", True) and prov in ITC_RATES:
        rate = ITC_RATES[prov]
        # exempt / zero-rated categories excluded: bank & card fees, interest, insurance, wages, and (for food
        # businesses) food & beverage purchases, which are mostly zero-rated basic groceries
        excluded = {"6010", "6020", "6030", "6040", "6150", "6155"}
        if chart.industry == "cafe_restaurant":
            excluded |= {"5000", "5010"}
        taxable_cost = [t for t in run.txns if t.status == "active" and t.direction == "out" and t.decision
                        and not t.receipt_id and chart.type_of(t.decision.account_code) in {"expense", "cogs"}
                        and t.amount >= 100 and t.decision.nature not in {"payroll", "fee", "interest"}
                        and t.decision.account_code not in excluded]
        if taxable_cost:
            base = sum((t.amount for t in taxable_cost), ZERO)
            itc = q(base * rate / (100 + rate))
            add("info", "tax", f"Up to {fmt(itc)} of HST input tax credits need receipts",
                f"{len(taxable_cost)} taxable purchases ≥ $100 ({fmt(base)}) have no receipt or invoice. CRA requires supporting "
                f"documents to claim the ITCs embedded in them, so they are booked tax-included for now. Exempt and "
                f"zero-rated categories (fees, insurance, wages{', food purchases' if chart.industry == 'cafe_restaurant' else ''}) are excluded.",
                [{"type": "txn", "id": t.id} for t in taxable_cost[:25]], "Upload the receipts / invoices")

    # --- ledger integrity
    unbalanced = [je for je in entries if not je.balanced]
    if unbalanced:
        add("critical", "ledger", f"{len(unbalanced)} unbalanced journal entr(y/ies) blocked",
            "Debits ≠ credits; blocked from approval.", [{"type": "je", "id": je.id} for je in unbalanced])
    for rc in recon:
        if rc["statement_closing"] is not None and not rc["reconciled"]:
            add("critical", "reconciliation", f"{rc['name']} does not reconcile ({fmt(rc['difference'])})",
                f"Statement closing {fmt(rc['statement_closing'])} vs GL {fmt(rc['gl_balance'])}.",
                [{"type": "account", "id": rc["gl_code"]}])
    obe = chart.roles.get("obe")
    if obe and q(b.get(obe, ZERO)) != ZERO:
        add("info", "opening", f"Opening Balance Equity {fmt(-b[obe])}",
            "Statement opening balances were booked against Opening Balance Equity. In onboarding these are replaced by the "
            "prior-year closing balance sheet so equity is correct.", [{"type": "account", "id": obe}],
            "Upload prior-year financial statements")
    # Liabilities with a DEBIT balance: remittances paid this period for a prior period's liability.
    for role, what in (("sales_tax", "GST/HST return"), ("payroll_liab", "payroll remittance (PD7A)"),
                       ("income_tax", "corporate tax instalment")):
        code = chart.roles.get(role)
        if code and q(b.get(code, ZERO)) > ZERO:
            src = [t for t in run.txns if t.status == "active" and t.decision and t.decision.account_code == code]
            add("info", "opening", f"{chart.name(code)} shows a debit balance of {fmt(b[code])}",
                f"Payments to the government this period ({len(src)} item(s)) settle a liability from an earlier period whose "
                f"opening balance is not in the uploaded documents, so the account looks overpaid. Nothing is wrong with the "
                f"entries; the opening balance is missing.", [{"type": "account", "id": code}] + [{"type": "txn", "id": t.id} for t in src],
                f"Load the opening trial balance or the last {what}")
    vetoes = [t for t in run.txns if t.decision and any("Guardrail veto" in r for r in t.decision.review_reasons)]
    if vetoes:
        add("warning", "guardrail", f"Guardrails vetoed {len(vetoes)} proposal(s)",
            "Code rejected a proposal that broke an accounting rule (e.g. loan or owner money as revenue). See each transaction's trail.",
            [{"type": "txn", "id": t.id} for t in vetoes])
    order = {"critical": 0, "warning": 1, "info": 2}
    F.sort(key=lambda f: order[f.severity])
    for i, f in enumerate(F, 1):
        f.id = f"F{i:03d}"
    return F


def close_readiness(run, chart, entries, recon, findings) -> dict:
    active = [t for t in run.txns if t.status == "active" and t.decision]
    review = [t for t in active if t.decision.needs_review]
    high = [t for t in active if not t.decision.needs_review and t.decision.confidence >= 0.9]
    docs_ok = [d for d in run.documents if d.status == "done"]
    stmt_docs = [d for d in run.documents if d.kind in {"bank_statement", "credit_card_statement"}]
    stmt_fail = [d for d in stmt_docs if any(c.status == "fail" for c in d.checks)]
    rcpts = [r for r in run.receipts if r.status == "active"]
    matched = [r for r in rcpts if r.matched_txn_id]
    b = defaultdict(lambda: ZERO)
    for je in entries:
        for ln in je.lines:
            b[ln.account_code] += ln.debit - ln.credit
    clearing = [a for a in chart.accounts.values() if a.subtype == "clearing" and q(b.get(a.code, ZERO)) != ZERO]
    loans = [t for t in active if t.decision.nature == "loan_payment"]
    sus = chart.roles.get("suspense")
    obe = chart.roles.get("obe")
    unbalanced = [je for je in entries if not je.balanced]
    items = [
        ("Source documents processed", len(docs_ok) == len(run.documents), f"{len(docs_ok)}/{len(run.documents)}"),
        ("Statement balances verified", bool(stmt_docs) and not stmt_fail,
         f"{len(stmt_docs) - len(stmt_fail)}/{len(stmt_docs)} statements prove opening + activity = closing"),
        ("Bank & card accounts reconciled to GL", bool(recon) and all(r["reconciled"] for r in recon),
         ", ".join(f"{r['name'].split('••')[-1] if '••' in r['name'] else r['name']}: {'✓' if r['reconciled'] else fmt(r['difference'])}" for r in recon)),
        ("Journal balanced (Dr = Cr)", not unbalanced, f"{len(entries)} entries, {len(unbalanced)} unbalanced"),
        ("Transactions categorized with high confidence", len(review) == 0, f"{len(high)}/{len(active)} high · {len(review)} need review"),
        ("Receipts matched to payments", len(matched) == len(rcpts), f"{len(matched)}/{len(rcpts)}"),
        ("Clearing accounts supported by processor reports", not clearing,
         ", ".join(f"{a.name} {fmt(abs(b[a.code]))}" for a in clearing) or "none open"),
        ("Loan payments split principal / interest", not loans, f"{len(loans)} pending" if loans else "none"),
        ("Suspense account is zero", not (sus and q(b.get(sus, ZERO)) != ZERO), fmt(abs(b.get(sus, ZERO))) if sus else "0.00"),
        ("Entries reviewed & approved by a person", bool(entries) and all(je.status == "approved" for je in entries),
         f"{sum(1 for je in entries if je.status == 'approved')}/{len(entries)} approved"),
        ("Opening balances tied to prior-year financials", not (obe and q(b.get(obe, ZERO)) != ZERO),
         "needs prior-year balance sheet" if obe and q(b.get(obe, ZERO)) != ZERO else "n/a"),
    ]
    done = sum(1 for _, ok, _ in items if ok)
    return {"score": round(done / len(items) * 100), "items": [{"label": l, "ok": ok, "detail": d} for l, ok, d in items]}


def insights(run, chart, entries, pnl, recon) -> list[dict]:
    """Sol preview: statements grounded in computed numbers, each with evidence and limits."""
    out = []
    active = [t for t in run.txns if t.status == "active" and t.decision]
    spend: dict[str, Decimal] = defaultdict(lambda: ZERO)
    refs: dict[str, list[str]] = defaultdict(list)
    for t in active:
        if t.direction == "out" and chart.type_of(t.decision.account_code) in {"expense", "cogs"}:
            spend[t.decision.account_code] += t.amount
            refs[t.decision.account_code].append(t.id)
    total = sum(spend.values(), ZERO)
    if total:
        top = sorted(spend.items(), key=lambda kv: -kv[1])[:5]
        out.append({"title": "Where the money went",
                    "text": "; ".join(f"{chart.name(c)} {fmt(v)} ({v / total * 100:.0f}%)" for c, v in top) + f" of {fmt(total)} operating spend.",
                    "evidence": [x for c, _ in top for x in refs[c][:4]], "confidence": "computed", "kind": "spend"})
    banks = [r for r in recon if r["kind"] == "bank" and r["opening"] is not None and r["statement_closing"] is not None]
    owner_in = [t for t in active if t.decision.nature in {"owner_contribution", "loan_proceeds"} and t.direction == "in"]
    for r in banks:
        change = r["statement_closing"] - r["opening"]
        inj = sum((t.amount for t in owner_in if run.accounts[t.account_key].gl_code == r["gl_code"]), ZERO)
        text = f"{r['name']} moved from {fmt(r['opening'])} to {fmt(r['statement_closing'])} ({'+' if change >= 0 else '−'}{fmt(abs(change))})."
        if inj:
            text += (f" That includes {fmt(inj)} of owner/loan money; without it the balance would have "
                     f"{'fallen' if change - inj < 0 else 'risen'} by {fmt(abs(change - inj))}. Operations consumed cash this period."
                     if change - inj < 0 else f" That includes {fmt(inj)} of owner/loan money.")
        out.append({"title": "Cash movement", "text": text, "evidence": [t.id for t in owner_in], "confidence": "computed", "kind": "cash"})
    fixed = defaultdict(lambda: ZERO)
    for t in active:
        if t.direction == "out" and t.decision.account_code in {"6080", "6150"} | {chart.roles.get("loan", "")}:
            fixed[chart.name(t.decision.account_code)] += t.amount
    if fixed:
        out.append({"title": "Fixed commitments this period",
                    "text": ", ".join(f"{k} {fmt(v)}" for k, v in fixed.items()) + f" = {fmt(sum(fixed.values()))}. These recur regardless of sales volume.",
                    "evidence": [t.id for t in active if t.decision.account_code in {"6080", "6150", chart.roles.get('loan', '')}][:12],
                    "confidence": "computed", "kind": "fixed"})
    dups = [t for t in active if "possible_duplicate" in t.flags]
    if dups:
        out.append({"title": "Money to recover", "text": f"{fmt(sum(t.amount for t in dups))} in likely duplicate supplier charges.",
                    "evidence": [t.id for t in dups] + [t.linked_txn_id for t in dups], "confidence": "needs confirmation", "kind": "recover"})
    cogs = pnl["totals"]["cogs"]
    clearing = sum((c["amount"] for c in pnl["unrecognized_clearing"]), ZERO)
    cash_sales = pnl["totals"]["revenue"]
    if cogs and (clearing or cash_sales):
        base = clearing + cash_sales
        out.append({"title": "Indicative cost ratio",
                    "text": f"Direct costs {fmt(cogs)} are {cogs / base * 100:.0f}% of net payouts + cash sales ({fmt(base)}). "
                            "Indicative only: payouts are net of fees/refunds and include sales tax; opening/closing inventory is unknown.",
                    "evidence": [], "confidence": "indicative", "kind": "margin"})
    limits = []
    if pnl["unrecognized_clearing"]:
        limits.append("gross sales, tax collected and processing fees (needs the processor payout report)")
    if any(t.decision.nature == "payroll" for t in active):
        limits.append("true labour cost - bank shows net pay only (needs the payroll register)")
    if any(t.decision.nature == "loan_payment" for t in active):
        limits.append("interest cost of the loan (needs the lender statement)")
    if limits:
        out.append({"title": "What I can't conclude yet", "text": "Not enough evidence for: " + "; ".join(limits) + ".",
                    "evidence": [], "confidence": "limitation", "kind": "limits"})
    return out
