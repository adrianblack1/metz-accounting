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

from .coa import Chart
from .models import Check, JournalEntry, JournalLine, Receipt, Txn
from .money import ZERO, allocate, fmt, q


def _line(chart: Chart, code: str, debit=ZERO, credit=ZERO, memo="") -> JournalLine:
    return JournalLine(code, chart.name(code), q(debit), q(credit), memo)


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

    # opening balances (from the statements) -> Opening Balance Equity, to be tied to prior-year financials
    for sa in run.accounts.values():
        ob = sa.opening_balance
        if ob is None or ob == ZERO:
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
        if receipt and receipt.lines and all(ln.account_code for ln in receipt.lines) and t.direction == "out":
            debit_lines, notes = receipt_split(receipt, t.amount, chart, profile)
            lines = debit_lines + [_line(chart, stmt, credit=t.amount, memo=t.description[:40])]
        elif t.direction == "out":
            lines = [_line(chart, d.account_code, debit=t.amount, memo=t.merchant), _line(chart, stmt, credit=t.amount, memo=t.description[:40])]
        else:
            lines = [_line(chart, stmt, debit=t.amount, memo=t.description[:40]), _line(chart, d.account_code, credit=t.amount, memo=t.merchant)]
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
        if r.status != "active" or r.matched_txn_id or not r.decision or r.total is None:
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

    for je in entries:
        validate_entry(je, chart)
    return entries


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
    # processor clearing accounts carry a CREDIT balance = net payouts not yet matched to gross sales
    clearing = [{"code": a.code, "name": a.name, "amount": q(-b[a.code])} for a in chart.sorted_accounts()
                if a.subtype == "clearing" and a.code != chart.roles.get("transfer_clearing") and b.get(a.code, ZERO) != ZERO]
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
