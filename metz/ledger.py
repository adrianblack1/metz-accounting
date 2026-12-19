"""Journal entries, trial balance, P&L and reconciliation - pure deterministic code.

The AI never produces debit/credit amounts. It proposes an account (or one per receipt
line); this module turns that into balanced entries using Decimal cents, allocating tax
and rounding with a largest-remainder method so every entry balances to the cent.
Entries are PROPOSALS: status is 'proposed' or 'needs_review' until a human approves.
There is no code path that posts to a ledger.
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from datetime import timedelta

from . import settlement
from .coa import Chart
from .history import adopt
from .models import Check, JournalEntry, JournalLine, Receipt, Txn
from .money import ZERO, allocate, fmt, q

PNL_TYPES = {"revenue", "cogs", "expense", "other_income"}
RATE = re.compile(r"(\d{1,2}(?:\.\d{1,3})?)\s*%")


def _line(chart: Chart, code: str, debit=ZERO, credit=ZERO, memo="", location="") -> JournalLine:
    loc = location if chart.type_of(code) in PNL_TYPES else ""
    return JournalLine(code, chart.name(code), q(debit), q(credit), memo, loc)


def opening_statement(run):
    """The prior balance sheet / trial balance that opens the period (latest one dated before it)."""
    starts = [sa.period_start for sa in run.accounts.values() if sa.period_start]
    first = min(starts) if starts else None
    cands = [s for s in run.statements if s.kind in {"balance_sheet", "trial_balance"} and s.as_of
             and (first is None or s.as_of < first)]
    return max(cands, key=lambda s: s.as_of) if cands else None


def _opening_from_statement(run, chart: Chart, st) -> tuple[JournalEntry, set[str]]:
    by_code: dict[str, Decimal] = defaultdict(lambda: ZERO)  # debit-positive
    pnl_net = ZERO
    for ln in st.lines:
        if not ln.account_code:
            continue
        if ln.section == "asset":
            by_code[ln.account_code] += ln.amount
        elif ln.section in {"liability", "equity"}:
            by_code[ln.account_code] -= ln.amount
        else:  # trial balance income/expense lines close to retained earnings
            pnl_net += ln.amount if ln.section in {"revenue", "other_income"} else -ln.amount
    if pnl_net:
        by_code[adopt(chart, "3900", "Year-to-date result in the opening trial balance")] -= pnl_net
    lines = []
    for code, amt in sorted(by_code.items()):
        amt = q(amt)
        if amt > 0:
            lines.append(_line(chart, code, debit=amt, memo="per prior balance sheet"))
        elif amt < 0:
            lines.append(_line(chart, code, credit=-amt, memo="per prior balance sheet"))
    diff = q(sum((ln.debit - ln.credit for ln in lines), ZERO))
    label = f"{'trial balance' if st.kind == 'trial_balance' else 'balance sheet'} as at {st.as_of:%b %d, %Y}"
    je = JournalEntry("", st.as_of + timedelta(days=1), f"Opening balances per {label}", lines, "opening_balance",
                      method="prior-statements", confidence=1.0)
    if diff:
        obe = chart.ensure("obe", "Prior balance sheet does not balance - difference held for review")
        je.lines.append(_line(chart, obe, debit=-diff if diff < 0 else ZERO, credit=diff if diff > 0 else ZERO,
                              memo="balance-sheet difference"))
        je.validation.append(Check("Prior balance sheet balances", "fail", f"Out by {fmt(diff)} - held in Opening Balance Equity"))
    je.validation.append(Check("Source", "info", f"{len(st.lines)} line(s) from the uploaded {label}"))
    covered = set(by_code)
    for sa in run.accounts.values():
        if sa.gl_code not in covered or sa.opening_balance is None:
            continue
        gl = by_code[sa.gl_code] if sa.kind == "bank" else -by_code[sa.gl_code]
        ok = q(gl) == q(sa.opening_balance)
        je.validation.append(Check(f"Tie-out {chart.name(sa.gl_code)}", "pass" if ok else "fail",
                                   f"prior balance sheet {fmt(gl)} vs statement opening {fmt(sa.opening_balance)}"
                                   + ("" if ok else f" - difference {fmt(q(sa.opening_balance - gl))}")))
    gap = min((sa.period_start for sa in run.accounts.values() if sa.period_start), default=None)
    if gap and (gap - st.as_of).days > 1:
        je.validation.append(Check("Cut-off", "warn", f"Balance sheet is {(gap - st.as_of).days - 1} day(s) before the "
                                                      f"statements start; activity in between is not in the books"))
    return je, covered


def loan_terms(run, chart: Chart) -> dict[str, dict]:
    """Opening principal and annual rate per loan account, read from the prior balance sheet line."""
    st = opening_statement(run)
    out = {}
    if not st:
        return out
    loan_codes = {chart.roles.get("loan"), chart.roles.get("loc")} - {None}
    for ln in st.lines:
        if ln.account_code in loan_codes:
            m = RATE.search(ln.name)
            rate = Decimal(m.group(1)) if m else (Decimal(str(run.profile["loan_rate"])) if run.profile.get("loan_rate") else None)
            out[ln.account_code] = {"principal": ln.amount, "rate": rate, "source": f"'{ln.name}' on the prior balance sheet",
                                    "from_name": bool(m)}
    return out


MEALS = re.compile(r"meal|entertainment", re.I)


def receipt_split(r: Receipt, pay_amount: Decimal, chart: Chart, profile: dict) -> tuple[list[JournalLine], list[str]]:
    """Debit lines for a receipt paid with `pay_amount` (the bank amount is authoritative).

    * Each tax line is allocated to the taxable lines (or all lines if unknown).
    * Recoverable tax (GST/HST/QST for a registrant) on BUSINESS lines -> ITC/ITR account.
    * Non-recoverable tax (PST, US sales tax) and tax on PERSONAL lines stay in the cost.
    * Any difference between the receipt and the payment (tip added at the terminal,
      rounding) is spread over the business lines and disclosed.
    """
    notes: list[str] = []
    lines = [ln for ln in r.lines if ln.amount != ZERO]
    if not lines:
        return [], ["Receipt has no line items - single-account entry"]
    per_line = {ln.index: {"net": ln.amount, "itc": defaultdict(lambda: ZERO), "cost_tax": ZERO} for ln in lines}
    explicit = any(ln.taxable is not None for ln in lines)
    canada = (profile.get("country") or "CA") == "CA"
    meals = {ln.index for ln in lines if canada and ln.account_code and MEALS.search(chart.name(ln.account_code) or "")}
    meals_blocked = ZERO
    for tax in r.taxes:
        base = [ln for ln in lines if ln.taxable] if explicit else [ln for ln in lines if ln.amount > 0]
        if not base:
            base = [ln for ln in lines if ln.amount > 0]
        parts = allocate(tax.amount, [ln.amount for ln in base])
        role = "qst" if tax.kind == "QST" else "sales_tax"
        # ETA s.236: only 50% of the GST/HST on meals & entertainment is recoverable.
        meal_parts = [(ln, part) for ln, part in zip(base, parts)
                      if tax.recoverable and ln.business_use and ln.index in meals and part]
        if meal_parts:
            meal_tax = sum((part for _, part in meal_parts), ZERO)
            claim = allocate(q(meal_tax / 2), [part for _, part in meal_parts])
            for (ln, part), c in zip(meal_parts, claim):
                per_line[ln.index]["itc"][role] += c
                per_line[ln.index]["cost_tax"] += part - c
            meals_blocked += meal_tax - q(meal_tax / 2)
        meal_ids = {ln.index for ln, _ in meal_parts}
        for ln, part in zip(base, parts):
            if ln.index in meal_ids:
                continue
            if tax.recoverable and ln.business_use:
                per_line[ln.index]["itc"][role] += part
            else:
                per_line[ln.index]["cost_tax"] += part
    if meals_blocked:
        notes.append(f"Meals & entertainment: only 50% of the sales tax is claimable (ETA s.236) - {fmt(meals_blocked)} "
                     f"stays in the expense; the expense is also only 50% deductible for income tax (ITA s.67.1), "
                     f"a year-end adjustment")
    if r.tip:
        biz = [ln for ln in lines if ln.business_use] or lines
        for ln, part in zip(biz, allocate(r.tip, [ln.amount for ln in biz])):
            per_line[ln.index]["cost_tax"] += part
        notes.append(f"Tip {fmt(r.tip)} added to the cost of the business lines")

    debit_by_acct: dict[str, Decimal] = defaultdict(lambda: ZERO)
    memo_by_acct: dict[str, list[str]] = defaultdict(list)
    itc_by_role: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for ln in lines:
        pl = per_line[ln.index]
        debit_by_acct[ln.account_code] += pl["net"] + pl["cost_tax"]
        memo_by_acct[ln.account_code].append(ln.description[:28])
        for role, amt in pl["itc"].items():
            itc_by_role[role] += amt
    receipt_total = q(sum(debit_by_acct.values(), ZERO) + sum(itc_by_role.values(), ZERO))
    diff = q(pay_amount - receipt_total)
    if diff != ZERO:
        biz_accts = [a for a in debit_by_acct if a != chart.owner_out()] or list(debit_by_acct)
        for a, part in zip(biz_accts, allocate(diff, [debit_by_acct[a] for a in biz_accts])):
            debit_by_acct[a] += part
        notes.append(f"Payment {fmt(pay_amount)} vs receipt total {fmt(receipt_total)}: difference {fmt(diff)} "
                     f"spread over business lines (tip at terminal / rounding)")
    out = []
    for code, amt in sorted(debit_by_acct.items(), key=lambda kv: -kv[1]):
        memo = ", ".join(memo_by_acct[code][:3]) + ("…" if len(memo_by_acct[code]) > 3 else "")
        if amt >= 0:
            out.append(_line(chart, code, debit=amt, memo=memo))
        else:
            out.append(_line(chart, code, credit=-amt, memo=memo))
    for role, amt in itc_by_role.items():
        if amt:
            label = "QST input tax refund (ITR)" if role == "qst" else "GST/HST input tax credit (ITC)"
            out.append(_line(chart, chart.ensure(role), debit=amt, memo=label))
    return out, notes


def build_entries(run, chart: Chart) -> list[JournalEntry]:
    profile = run.profile
    entries: list[JournalEntry] = []
    n = 0

    def new_id() -> str:
        nonlocal n
        n += 1
        return f"JE-{n:04d}"

    terms = loan_terms(run, chart)
    for t in run.txns:
        if "loan_split" in t.flags:
            t.flags.remove("loan_split")

    # opening balances: the prior balance sheet when uploaded; otherwise statement openings -> OBE
    covered: set[str] = set()
    st = opening_statement(run)
    if st:
        je, covered = _opening_from_statement(run, chart, st)
        je.id = new_id()
        entries.append(je)
    for sa in run.accounts.values():
        ob = sa.opening_balance
        if ob is None or ob == ZERO or sa.gl_code in covered:
            continue
        obe = chart.ensure("obe", "Statement opening balances; to be replaced by prior-year closing balances")
        if sa.kind == "bank":
            lines = [_line(chart, sa.gl_code, debit=ob), _line(chart, obe, credit=ob)] if ob > 0 else \
                    [_line(chart, obe, debit=-ob), _line(chart, sa.gl_code, credit=-ob)]
        else:
            lines = [_line(chart, obe, debit=ob), _line(chart, sa.gl_code, credit=ob)] if ob > 0 else \
                    [_line(chart, sa.gl_code, debit=-ob), _line(chart, obe, credit=-ob)]
        entries.append(JournalEntry(new_id(), sa.period_start, f"Opening balance - {chart.name(sa.gl_code)}", lines,
                                    "opening_balance", method="statement", confidence=1.0))

    for t in sorted((t for t in run.txns if t.status == "active" and t.decision), key=lambda x: (x.date, x.id)):
        sa = run.accounts[t.account_key]
        d = t.decision
        stmt = sa.gl_code
        notes: list[str] = []
        lines: list[JournalLine] = []
        receipt = run.receipt(t.receipt_id) if t.receipt_id else None
        loc = t.location
        if receipt and receipt.doc_kind == "sales_invoice":
            lines = [_line(chart, stmt, debit=t.amount, memo=t.description[:40]),
                     _line(chart, d.account_code, credit=t.amount, memo=f"{receipt.customer} pays {receipt.invoice_number}")]
        elif receipt and receipt.lines and all(ln.account_code for ln in receipt.lines) and t.direction == "out":
            debit_lines, notes = receipt_split(receipt, t.amount, chart, profile)
            for ln in debit_lines:
                ln.location = loc if chart.type_of(ln.account_code) in PNL_TYPES else ""
            lines = debit_lines + [_line(chart, stmt, credit=t.amount, memo=t.description[:40])]
        elif t.direction == "out" and d.nature == "loan_payment" and d.account_code in terms and terms[d.account_code]["rate"]:
            lt = terms[d.account_code]
            interest = q(lt["principal"] * lt["rate"] / 100 / 12)
            interest = min(interest, t.amount)
            principal = q(t.amount - interest)
            lt["principal"] = q(lt["principal"] - principal)
            lines = [_line(chart, d.account_code, debit=principal, memo="principal"),
                     _line(chart, "6030", debit=interest, memo=f"interest {lt['rate']}% ÷ 12", location=loc),
                     _line(chart, stmt, credit=t.amount, memo=t.description[:40])]
            notes = [f"Blended payment split: interest {fmt(interest)} = opening principal × {lt['rate']}% ÷ 12 "
                     f"({lt['source']}); principal {fmt(principal)}. Estimated - confirm against the lender statement."]
            t.flags.append("loan_split")
        elif t.direction == "out":
            lines = [_line(chart, d.account_code, debit=t.amount, memo=t.merchant, location=loc),
                     _line(chart, stmt, credit=t.amount, memo=t.description[:40])]
        else:
            lines = [_line(chart, stmt, debit=t.amount, memo=t.description[:40]),
                     _line(chart, d.account_code, credit=t.amount, memo=t.merchant, location=loc)]
        kind = "transfer" if d.method == "transfer-match" else "transaction"
        src = [t.id] + ([t.linked_txn_id] if kind == "transfer" and t.linked_txn_id else [])
        je = JournalEntry(new_id(), t.date, f"{t.merchant or t.description}" + (f" - receipt {receipt.id}" if receipt else ""),
                          lines, kind, source_txn_ids=src, source_receipt_id=receipt.id if receipt else None,
                          status="needs_review" if d.needs_review else "proposed", confidence=d.confidence, method=d.method)
        je.validation.extend(Check("Note", "info", x) for x in notes)
        entries.append(je)
        t.je_id = je.id
        if kind == "transfer":
            run.txn(t.linked_txn_id).je_id = je.id
        if receipt:
            receipt.je_id = je.id

    # receipts/invoices with no matching payment
    for r in run.receipts:
        if r.status != "active" or r.doc_kind == "sales_invoice" or r.matched_txn_id or not r.decision or r.total is None:
            continue
        pm = (r.payment_method or "").upper()
        if r.doc_kind == "invoice":
            credit_code, why = "2000", "Unpaid supplier invoice → Accounts Payable"
        elif "CASH" in pm:
            credit_code, why = chart.ensure("cash", "Cash purchases with receipts"), "Paid in cash"
        else:
            credit_code = chart.owner_in()
            why = (f"Paid with card ••{r.card_last4} that is not among the uploaded statements" if r.card_last4
                   else "No matching payment") + " → treated as paid personally (owed to the owner)"
        debit_lines, notes = receipt_split(r, r.total, chart, profile)
        if not debit_lines:
            debit_lines = [_line(chart, r.decision.account_code, debit=r.total)]
        lines = debit_lines + [_line(chart, credit_code, credit=r.total, memo=why)]
        je = JournalEntry(new_id(), r.date, f"{r.merchant} - {r.doc_kind} {r.id} (no matching payment)", lines,
                          "receipt_only", source_receipt_id=r.id, status="needs_review",
                          confidence=r.decision.confidence, method=r.decision.method)
        je.validation.append(Check("Payment source", "info", why))
        je.validation.extend(Check("Note", "info", x) for x in notes)
        entries.append(je)
        r.je_id = je.id

    for je in processor_entries(run, chart):
        je.id = new_id()
        entries.append(je)
    for je in sales_invoice_entries(run, chart):
        je.id = new_id()
        entries.append(je)
    for je in entries:
        validate_entry(je, chart)
    return entries


def processor_entries(run, chart: Chart) -> list[JournalEntry]:
    out = []
    for p in sorted(run.payouts, key=lambda x: (x.date, x.payout_id, x.location)):
        clearing = chart.ensure(f"clearing:{p.processor}", f"{p.processor} payout report uploaded")
        delivery = p.processor in settlement.DELIVERY_NAMES
        sales = "4050" if delivery and chart.get("4050") else "4000"
        fee_acct = "6220" if delivery and chart.get("6220") else "6020"
        contra = adopt(chart, "4090", f"{p.processor} refunds, discounts and chargebacks", "detected")
        rtax = settlement.refund_tax(p)
        tax_code = chart.ensure("sales_tax", f"Tax collected per the {p.processor} report") if (p.tax or rtax) else None
        tips_code = adopt(chart, "2350", f"Card tips collected through {p.processor}", "detected") if p.tips else None
        loc = p.location
        memo = f"{p.processor} {p.payout_id}" + (f" · {loc}" if loc else "")
        lines = [_line(chart, clearing, debit=p.net, memo=f"net payout {p.payout_id}")]
        if p.fees:
            lines.append(_line(chart, fee_acct, debit=p.fees, memo="processing fees", location=loc))
        if p.discounts:
            lines.append(_line(chart, contra, debit=p.discounts, memo="discounts", location=loc))
        if p.refunds:
            lines.append(_line(chart, contra, debit=q(p.refunds - rtax), memo="refunds (net of tax)", location=loc))
        if rtax:
            lines.append(_line(chart, tax_code, debit=rtax, memo="tax on refunds"))
        if p.chargebacks:
            lines.append(_line(chart, contra, debit=p.chargebacks, memo="chargebacks", location=loc))
        lines.append(_line(chart, sales, credit=p.gross_sales, memo="gross sales", location=loc))
        if p.tax:
            lines.append(_line(chart, tax_code, credit=p.tax, memo="tax collected"))
        if p.tips:
            lines.append(_line(chart, tips_code, credit=p.tips, memo="tips owed to staff"))
        je = JournalEntry("", p.date, memo, [ln for ln in lines if ln.debit or ln.credit], "processor_report",
                          source_txn_ids=[p.matched_txn_id] if p.matched_txn_id else [], source_payout_id=p.id,
                          method="processor-report", confidence=1.0)
        je.validation.append(Check("Source", "info", f"{p.processor} report row {p.source.row}: {p.source.text[:90]}"))
        je.validation.append(Check("Settled by deposit", "pass" if p.matched_txn_id else "warn",
                                   f"bank {p.matched_txn_id}" if p.matched_txn_id else "no deposit yet - in transit at period end"))
        p.je_id = je.id
        out.append(je)
    return out


def _sales_account(chart: Chart, description: str) -> str:
    words = {w for w in re.split(r"[^a-z]+", description.lower()) if len(w) > 3}
    for a in chart.sorted_accounts():
        if a.type == "revenue" and a.subtype != "contra_revenue" and words & {w for w in re.split(r"[^a-z]+", a.name.lower()) if len(w) > 3}:
            return a.code
    return "4000"


def sales_invoice_entries(run, chart: Chart) -> list[JournalEntry]:
    out = []
    for r in run.receipts:
        if r.status != "active" or r.doc_kind != "sales_invoice" or r.total is None:
            continue
        ar = adopt(chart, "1100", f"Sales invoices issued ({r.invoice_number or r.id})", "detected")
        lines = [_line(chart, ar, debit=r.total, memo=f"{r.customer} · {r.invoice_number or ''}".strip(" ·"))]
        credits: dict[str, Decimal] = defaultdict(lambda: ZERO)
        main = max(r.lines, key=lambda ln: ln.amount) if r.lines else None
        code = _sales_account(chart, main.description) if main else "4000"  # one revenue stream per invoice
        for ln in r.lines:
            ln.account_code = code
            credits[code] += ln.amount
        for code, amt in credits.items():
            lines.append(_line(chart, code, credit=amt, memo="revenue on invoice date (accrual)"))
        tax = q(sum((t.amount for t in r.taxes), ZERO))
        if tax:
            lines.append(_line(chart, chart.ensure("sales_tax", "Tax charged on sales invoices"), credit=tax, memo="tax charged"))
        diff = q(r.total - sum((ln.credit for ln in lines), ZERO))
        if diff and lines[1:]:
            lines[1].credit = q(lines[1].credit + diff)
        paid = run.txn(r.matched_txn_id) if r.matched_txn_id else None
        je = JournalEntry("", r.date, f"Sales invoice {r.invoice_number or r.id} - {r.customer}", lines, "sales_invoice",
                          source_receipt_id=r.id, method="sales-invoice", confidence=0.95)
        je.validation.append(Check("Collection", "pass" if paid else "info",
                                   f"Paid by {paid.id} on {paid.date}" if paid else
                                   f"Open receivable{f', due {r.due_date}' if r.due_date else ''}"))
        r.je_id = je.id
        out.append(je)
    return out


def pnl_by_location(run, entries: list[JournalEntry], chart: Chart) -> dict:
    """P&L per location: direct lines stay where they are; shared lines are allocated by net-sales share
    (or equally) with largest-remainder cents, so locations always add up to the company P&L."""
    locs = list(run.locations)
    if len(locs) < 2:
        return {}
    direct: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    shared: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for je in entries:
        if je.kind == "opening_balance":
            continue
        for ln in je.lines:
            typ = chart.type_of(ln.account_code)
            if typ not in PNL_TYPES:
                continue
            amt = (ln.credit - ln.debit) if typ in {"revenue", "other_income"} else (ln.debit - ln.credit)
            if ln.location in locs:
                direct[ln.account_code][ln.location] += amt
            else:
                shared[ln.account_code] += amt
    sales = {l: sum((direct[c][l] for c in direct if chart.type_of(c) == "revenue"), ZERO) for l in locs}
    basis = run.profile.get("allocation") or "sales"
    if basis == "sales" and sum(sales.values(), ZERO) > 0:
        weights = [max(sales[l], ZERO) for l in locs]
        basis_label = "share of directly recorded sales"
    else:
        weights, basis_label = [Decimal(1)] * len(locs), "equal split"
    wsum = sum(weights, ZERO)
    rows = []
    totals = {l: {k: ZERO for k in PNL_TYPES} for l in locs}
    order = ["revenue", "cogs", "expense", "other_income"]
    for code in sorted(set(direct) | set(shared), key=lambda c: (order.index(chart.type_of(c)), c)):
        typ = chart.type_of(code)
        alloc = dict(zip(locs, allocate(q(shared.get(code, ZERO)), weights))) if shared.get(code) else {l: ZERO for l in locs}
        tot = {l: q(direct[code][l] + alloc[l]) for l in locs}
        for l in locs:
            totals[l][typ] += tot[l]
        rows.append({"code": code, "name": chart.name(code), "type": typ, "shared": q(shared.get(code, ZERO)),
                     "direct": {l: q(direct[code][l]) for l in locs}, "allocated": alloc, "total": tot})
    summary = {l: {**{k: q(v) for k, v in totals[l].items()},
                   "net": q(totals[l]["revenue"] + totals[l]["other_income"] - totals[l]["cogs"] - totals[l]["expense"])}
               for l in locs}
    return {"locations": locs, "basis": basis_label, "weights": {l: round(float(w / wsum * 100), 1) for l, w in zip(locs, weights)},
            "rows": rows, "totals": summary,
            "net_total": q(sum((summary[l]["net"] for l in locs), ZERO))}


def validate_entry(je: JournalEntry, chart: Chart) -> None:
    dr, cr = je.total_debits, je.total_credits
    je.balanced = dr == cr and dr > 0
    je.validation.insert(0, Check("Debits = credits", "pass" if je.balanced else "fail", f"Dr {fmt(dr)} / Cr {fmt(cr)}"))
    unknown = [ln.account_code for ln in je.lines if chart.get(ln.account_code) is None]
    je.validation.insert(1, Check("Accounts exist", "fail" if unknown else "pass",
                                  f"Unknown: {', '.join(unknown)}" if unknown else f"{len(je.lines)} lines, all accounts in chart"))
    neg = [ln for ln in je.lines if ln.debit < 0 or ln.credit < 0 or (ln.debit and ln.credit)]
    if neg:
        je.validation.insert(2, Check("Line sanity", "fail", "Negative or two-sided line"))
    if not je.balanced or unknown or neg:
        je.status = "needs_review"


def trial_balance(entries: list[JournalEntry], chart: Chart) -> dict:
    dr: dict[str, Decimal] = defaultdict(lambda: ZERO)
    cr: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for je in entries:
        for ln in je.lines:
            dr[ln.account_code] += ln.debit
            cr[ln.account_code] += ln.credit
    rows = []
    for a in chart.sorted_accounts():
        if a.code not in dr and a.code not in cr:
            continue
        net = q(dr[a.code] - cr[a.code])
        rows.append({"code": a.code, "name": a.name, "type": a.type, "debit": net if net > 0 else ZERO,
                     "credit": -net if net < 0 else ZERO})
    tdr = q(sum((r["debit"] for r in rows), ZERO))
    tcr = q(sum((r["credit"] for r in rows), ZERO))
    return {"rows": rows, "total_debit": tdr, "total_credit": tcr, "balanced": tdr == tcr,
            "includes_unapproved": any(je.status != "approved" for je in entries)}


def balances(entries: list[JournalEntry]) -> dict[str, Decimal]:
    """Debit-positive net balance per account."""
    b: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for je in entries:
        for ln in je.lines:
            b[ln.account_code] += ln.debit - ln.credit
    return b


def profit_and_loss(entries: list[JournalEntry], chart: Chart) -> dict:
    b = balances([je for je in entries if je.kind != "opening_balance"])
    sections = {"revenue": [], "cogs": [], "expense": [], "other_income": []}
    for a in chart.sorted_accounts():
        if a.type not in sections or a.code not in b or b[a.code] == ZERO:
            continue
        amt = -b[a.code] if a.type in {"revenue", "other_income"} else b[a.code]
        sections[a.type].append({"code": a.code, "name": a.name, "amount": q(amt)})
    tot = {k: q(sum((r["amount"] for r in v), ZERO)) for k, v in sections.items()}
    gross = q(tot["revenue"] - tot["cogs"])
    net = q(gross - tot["expense"] + tot["other_income"])
    # processor clearing: CREDIT balance = payouts received but not yet recognized as sales (no report);
    # DEBIT balance = payouts reported but not yet deposited (in transit - a receivable from the processor)
    clearing = [{"code": a.code, "name": a.name, "amount": q(-b[a.code]),
                 "state": "unrecognized" if b[a.code] < 0 else "in_transit"} for a in chart.sorted_accounts()
                if a.subtype == "clearing" and a.code != chart.roles.get("transfer_clearing") and q(b.get(a.code, ZERO)) != ZERO]
    return {"sections": sections, "totals": tot, "gross_profit": gross, "net_income": net,
            "gross_margin_pct": float(round(gross / tot["revenue"] * 100, 1)) if tot["revenue"] else None,
            "unrecognized_clearing": clearing}


def reconcile(run, entries: list[JournalEntry], chart: Chart) -> list[dict]:
    b = balances(entries)
    out = []
    for sa in run.accounts.values():
        gl = b.get(sa.gl_code, ZERO)
        gl_natural = q(gl if sa.kind == "bank" else -gl)
        stmt = sa.closing_balance
        rows = [t for t in run.txns if t.account_key == sa.key]
        out.append({
            "account_key": sa.key, "gl_code": sa.gl_code, "name": chart.name(sa.gl_code), "kind": sa.kind,
            "period": f"{sa.period_start} – {sa.period_end}" if sa.period_start else "",
            "opening": sa.opening_balance, "statement_closing": stmt, "gl_balance": gl_natural,
            "difference": q(stmt - gl_natural) if stmt is not None else None,
            "reconciled": stmt is not None and q(stmt - gl_natural) == ZERO,
            "rows": len(rows), "excluded_duplicates": sum(1 for t in rows if t.status == "duplicate"),
            "transfer_mirrors": sum(1 for t in rows if t.status == "transfer_mirror"),
        })
    return out
