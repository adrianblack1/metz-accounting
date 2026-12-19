"""Findings (exceptions) and the close-readiness checklist.

Every finding links to the transactions / documents / accounts / entries it is based on.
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
    reported = {p.processor for p in run.payouts}
    for a in chart.sorted_accounts():
        if a.subtype != "clearing" or a.code == tc:
            continue
        src = a.name.replace(" Clearing", "")
        bal = q(b.get(a.code, ZERO))
        if src in reported:
            rows = [p for p in run.payouts if p.processor == src]
            transit = [p for p in rows if not p.matched_txn_id]
            transit_amt = q(sum((p.net for p in transit), ZERO))
            orphans = [t for t in run.txns if t.status == "active" and "payout_unmatched" in t.flags
                       and t.decision and t.decision.account_code == a.code]
            settled = len({p.payout_id for p in rows if p.matched_txn_id})
            add("info", "clearing", f"{src}: {settled} payout(s) settled against the bank",
                f"Gross sales, tax collected, tips, refunds/chargebacks and fees were booked from the {src} report; each "
                f"matched deposit clears its payout to zero.", [{"type": "account", "id": a.code}]
                + [{"type": "je", "id": p.je_id} for p in rows if p.je_id][:12])
            if transit:
                add("info", "clearing", f"{src} payout(s) in transit at period end: {fmt(transit_amt)}",
                    f"{', '.join(sorted({p.payout_id for p in transit}))} reported by {src} but not yet in the bank statement. "
                    f"The clearing account holds them as money owed by {src}; they should arrive in the next statement.",
                    [{"type": "account", "id": a.code}] + [{"type": "je", "id": p.je_id} for p in transit if p.je_id],
                    "Confirm the deposit on the next bank statement")
            for t in orphans:
                add("warning", "clearing", f"{src} deposit not in the payout report: {fmt(t.amount)} on {t.date}",
                    "The deposit cannot be explained by the uploaded report (different period or a missing page), so its "
                    "sales, tax and fees are not yet recognized.", [{"type": "txn", "id": t.id}],
                    f"Upload the {src} report covering {t.date}")
            if q(bal - transit_amt) != ZERO:
                add("warning", "clearing", f"{a.name} is out by {fmt(q(bal - transit_amt))} after the report",
                    "After settled payouts and in-transit payouts the account should be zero.", [{"type": "account", "id": a.code}])
        elif bal != ZERO:
            add("warning", "clearing", f"{a.name}: {fmt(abs(bal))} of payouts not yet recognized as sales",
                f"Payouts are net of fees, refunds and chargebacks (and include tax collected). Upload the {src} payout/sales report "
                f"to book gross sales, HST collected, processing fees and refunds; the clearing account should then return to zero.",
                [{"type": "account", "id": a.code}], f"Upload the {src} payout report for the period")

    # --- loans, capitalization, personal, suspense
    loans = [t for t in run.txns if t.decision and t.decision.nature == "loan_payment" and t.status == "active"]
    split = [t for t in loans if _loan_split(entries, t)]
    for t in split:
        je = next(je for je in entries if je.id == t.je_id)
        interest = next(ln.debit for ln in je.lines if ln.account_code == "6030")
        add("info", "loan", f"Loan payment split estimated: interest {fmt(interest)} of {fmt(t.amount)}",
            "Interest = opening principal × annual rate ÷ 12, with the rate printed on the prior balance sheet line. "
            "The lender statement confirms the exact split.", [{"type": "txn", "id": t.id}, {"type": "je", "id": je.id}],
            "Confirm with the lender statement")
    loans = [t for t in loans if t not in split]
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
        items = [t for t in run.txns if t.status == "active" and t.decision and t.decision.account_code == sus]
        rcpts = [r for r in run.receipts if r.status == "active" and not r.matched_txn_id and r.decision
                 and r.decision.account_code == sus]
        add("warning", "review", f"Suspense holds {fmt(abs(b[sus]))} across {len(items) + len(rcpts)} item(s)",
            "Items the system could not classify with confidence. They are parked, not guessed.",
            [{"type": "txn", "id": t.id} for t in items] + [{"type": "receipt", "id": r.id} for r in rcpts])

    # --- receipts
    for r in run.receipts:
        if r.doc_kind == "sales_invoice":
            continue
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
    for je in entries:
        if je.kind != "opening_balance" or je.method != "prior-statements":
            continue
        for c in je.validation:
            if c.name.startswith("Tie-out") and c.status == "fail":
                add("critical", "opening", f"Opening balance does not tie: {c.name[8:]}", c.detail + ". Either the prior "
                    "balance sheet or the statement is wrong, so the account cannot reconcile.", [{"type": "je", "id": je.id}],
                    "Compare the prior balance sheet with the statement's opening balance")
        ties = [c for c in je.validation if c.name.startswith("Tie-out")]
        if ties and all(c.status == "pass" for c in ties):
            add("info", "opening", f"Opening balances come from the prior balance sheet ({len(ties)} account(s) tie out)",
                "Every uploaded statement's opening balance equals the prior balance sheet, so equity starts correct and no "
                "Opening Balance Equity is needed.", [{"type": "je", "id": je.id}])
    for r in run.receipts:
        if r.status == "active" and r.doc_kind == "sales_invoice":
            if r.matched_txn_id:
                add("info", "receivable", f"Invoice {r.invoice_number} paid by {r.customer}",
                    f"{fmt(r.total)} collected on {run.txn(r.matched_txn_id).date}; receivable cleared.",
                    [{"type": "receipt", "id": r.id}, {"type": "txn", "id": r.matched_txn_id}])
            else:
                add("info", "receivable", f"Open receivable: {r.customer} {fmt(r.total)}"
                    + (f", due {r.due_date}" if r.due_date else ""),
                    f"Invoice {r.invoice_number} dated {r.date} is recognized as revenue (accrual) and sits in Accounts "
                    f"Receivable until the customer pays.", [{"type": "receipt", "id": r.id}] + ([{"type": "je", "id": r.je_id}] if r.je_id else []),
                    "Follow up before the due date")
    tips = "2350" if chart.get("2350") else None
    if tips and q(b.get(tips, ZERO)) < ZERO:
        add("info", "payroll", f"Tips payable to staff: {fmt(-b[tips])}",
            "Card tips collected through the processor belong to staff; they are a liability until paid out through payroll.",
            [{"type": "account", "id": tips}], "Pay out with the next payroll run")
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
    rcpts = [r for r in run.receipts if r.status == "active" and r.doc_kind != "sales_invoice"]
    matched = [r for r in rcpts if r.matched_txn_id]
    b = defaultdict(lambda: ZERO)
    for je in entries:
        for ln in je.lines:
            b[ln.account_code] += ln.debit - ln.credit
    transit = defaultdict(lambda: ZERO)
    for p in run.payouts:
        if not p.matched_txn_id:
            transit[chart.roles.get(f"clearing:{p.processor}")] += p.net
    clearing = [a for a in chart.accounts.values() if a.subtype == "clearing"
                and q(b.get(a.code, ZERO) - transit.get(a.code, ZERO)) != ZERO]
    loans = [t for t in active if t.decision.nature == "loan_payment" and not _loan_split(entries, t)]
    opening = [je for je in entries if je.kind == "opening_balance" and je.method == "prior-statements"]
    ties_ok = bool(opening) and all(c.status != "fail" for je in opening for c in je.validation)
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
         ", ".join(f"{a.name} {fmt(abs(b[a.code]))}" for a in clearing)
         or ("in-transit payouts only" if any(transit.values()) else "none open")),
        ("Loan payments split principal / interest", not loans, f"{len(loans)} pending" if loans else "none"),
        ("Suspense account is zero", not (sus and q(b.get(sus, ZERO)) != ZERO), fmt(abs(b.get(sus, ZERO))) if sus else "0.00"),
        ("Entries reviewed & approved by a person", bool(entries) and all(je.status == "approved" for je in entries),
         f"{sum(1 for je in entries if je.status == 'approved')}/{len(entries)} approved"),
        ("Opening balances tied to prior-year financials", ties_ok and not (obe and q(b.get(obe, ZERO)) != ZERO),
         "tied to the prior balance sheet" if ties_ok else "needs prior-year balance sheet"),
    ]
    done = sum(1 for _, ok, _ in items if ok)
    return {"score": round(done / len(items) * 100), "items": [{"label": l, "ok": ok, "detail": d} for l, ok, d in items]}


def _loan_split(entries, t) -> bool:
    return bool(t.je_id) and any(je.id == t.je_id and any(ln.account_code == "6030" for ln in je.lines) for je in entries)
