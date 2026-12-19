"""Deterministic verification of extracted data. The AI transcribes; this code proves.

Statements: running-balance chain, opening + activity = closing, printed totals, period.
  * A row whose direction was mis-read is auto-corrected only when the printed running
    balance *proves* the opposite direction (and the correction is logged).
  * Breaks are classified: isolated misprint vs amount error; differences divisible by 9
    are flagged as likely digit transpositions.
Receipts: line items = subtotal, subtotal + taxes + tip = total, tax-rate plausibility for the
  province, and CRA input-tax-credit documentation requirements.
"""
from __future__ import annotations

import re
from decimal import Decimal

from .models import Check, Receipt, StatementAccount, Txn
from .money import ZERO, fmt, q

CA_RATES: dict[str, dict[str, Decimal]] = {
    "ON": {"HST": Decimal("13")}, "NB": {"HST": Decimal("15")}, "NL": {"HST": Decimal("15")},
    "PE": {"HST": Decimal("15")}, "NS": {"HST": Decimal("14")},
    "BC": {"GST": Decimal("5"), "PST": Decimal("7")}, "MB": {"GST": Decimal("5"), "PST": Decimal("7")},
    "SK": {"GST": Decimal("5"), "PST": Decimal("6")}, "QC": {"GST": Decimal("5"), "QST": Decimal("9.975")},
    "AB": {"GST": Decimal("5")}, "YT": {"GST": Decimal("5")}, "NT": {"GST": Decimal("5")}, "NU": {"GST": Decimal("5")},
}
TOL = Decimal("0.02")


def delta(t: Txn, kind: str) -> Decimal:
    """Effect of a transaction on the statement balance (bank: in +; card: charges +)."""
    if kind == "credit_card":
        return t.amount if t.direction == "out" else -t.amount
    return t.amount if t.direction == "in" else -t.amount


def check_statement(sa: StatementAccount, rows: list[Txn], printed: dict) -> list[Check]:
    checks: list[Check] = []
    kind = sa.kind
    n = len(rows)
    checks.append(Check("Rows extracted", "pass" if n else "fail",
                        f"{n} transaction rows with date, description, amount and direction" if n else "No transaction rows found"))
    with_bal = [t for t in rows if t.balance is not None]

    # ---- running balance chain ----
    breaks: list[tuple[int, Txn, Decimal]] = []
    corrected: list[Txn] = []
    if with_bal:
        prev = sa.opening_balance
        for i, t in enumerate(rows):
            if t.balance is None:
                prev = (prev + delta(t, kind)) if prev is not None else None
                continue
            if prev is None:
                prev = t.balance
                continue
            expected = q(prev + delta(t, kind))
            if expected != t.balance:
                flipped = q(prev - delta(t, kind))
                if flipped == t.balance:
                    t.direction = "in" if t.direction == "out" else "out"
                    t.corrected = (f"Direction corrected to money {'in' if t.direction == 'in' else 'out'}: "
                                   f"the printed running balance ({fmt(t.balance)}) proves it")
                    corrected.append(t)
                else:
                    breaks.append((i, t, q(t.balance - expected)))
            prev = t.balance
        verified = len(with_bal) - len(breaks)
        if not breaks:
            checks.append(Check("Running balance chain", "pass",
                                f"All {len(with_bal)} printed running balances recompute exactly"
                                + (f" ({len(corrected)} direction(s) auto-corrected)" if corrected else "")))
        else:
            details, refs = [], []
            skip = set()
            for j, (i, t, diff) in enumerate(breaks):
                if i in skip:
                    continue
                nxt = breaks[j + 1] if j + 1 < len(breaks) else None
                if nxt and nxt[0] == i + 1 and q(nxt[2] + diff) == ZERO:
                    details.append(f"Row {t.source.row}: printed balance off by {fmt(diff)} but the next row "
                                   f"is consistent again → misprinted balance, amounts are fine")
                    skip.add(nxt[0])
                else:
                    hint = " - divisible by 9, consistent with a digit transposition" if (abs(diff) * 100) % 9 == 0 else ""
                    details.append(f"Row {t.source.row} ({t.description[:40]}): amount does not reconcile to the "
                                   f"balance column, difference {fmt(diff)}{hint}")
                refs.append(t.id)
            checks.append(Check("Running balance chain", "fail",
                                f"{verified}/{len(with_bal)} balances verified. " + " | ".join(details), refs))
            for _, t, _ in breaks:
                if "balance_break" not in t.flags:
                    t.flags.append("balance_break")
    else:
        checks.append(Check("Running balance chain", "info", "No running-balance column - verified against totals only"))

    # ---- opening + activity = closing ----
    activity = q(sum((delta(t, kind) for t in rows), ZERO))
    if sa.opening_balance is not None and sa.closing_balance is not None:
        computed = q(sa.opening_balance + activity)
        diff = q(sa.closing_balance - computed)
        label = "Opening + charges − payments = closing" if kind == "credit_card" else "Opening + deposits − withdrawals = closing"
        if diff == ZERO:
            checks.append(Check(label, "pass", f"{fmt(sa.opening_balance)} {'+' if activity >= 0 else '−'} "
                                               f"{fmt(abs(activity))} = {fmt(sa.closing_balance)} ✓"))
        else:
            hint = " (divisible by 9 → possible transposition)" if (abs(diff) * 100) % 9 == 0 else ""
            checks.append(Check(label, "fail", f"Computed closing {fmt(computed)} vs printed {fmt(sa.closing_balance)}: "
                                               f"difference {fmt(diff)}{hint}. Missing or mis-read rows likely."))
    else:
        checks.append(Check("Opening/closing balance", "warn", "Statement opening or closing balance not available"))

    # ---- printed totals ----
    tin = q(sum((t.amount for t in rows if t.direction == "in"), ZERO))
    tout = q(sum((t.amount for t in rows if t.direction == "out"), ZERO))
    for key, computed, label in (("total_money_in", tin, "Total money in"), ("total_money_out", tout, "Total money out")):
        printed_val = printed.get(key)
        if printed_val is not None:
            ok = abs(printed_val - computed) <= TOL
            checks.append(Check(f"{label} vs printed summary", "pass" if ok else "fail",
                                f"Computed {fmt(computed)} vs printed {fmt(printed_val)}" + ("" if ok else f" (diff {fmt(printed_val - computed)})")))

    # ---- period ----
    if sa.period_start and sa.period_end:
        outside = [t for t in rows if not (sa.period_start <= t.date <= sa.period_end)]
        checks.append(Check("Dates within statement period", "warn" if outside else "pass",
                            f"{len(outside)} row(s) dated outside {sa.period_start} – {sa.period_end}" if outside
                            else f"All rows within {sa.period_start} – {sa.period_end}", [t.id for t in outside]))
    return checks


def classify_tax(label: str, country: str, province: str, registered: bool) -> tuple[str, bool]:
    L = (label or "").upper()
    if country != "CA":
        return "US_SALES", False
    if "HST" in L:
        kind = "HST"
    elif re.search(r"\bQST\b|\bTVQ\b", L):
        kind = "QST"
    elif re.search(r"\bGST\b|\bTPS\b", L):
        kind = "GST"
    elif re.search(r"\bPST\b|\bRST\b|\bTVP\b", L):
        kind = "PST"
    else:
        rates = CA_RATES.get(province, {})
        kind = "HST" if "HST" in rates else "GST"
    recoverable = registered and kind in {"GST", "HST", "QST"}
    return kind, recoverable


def check_receipt(r: Receipt, profile: dict) -> list[Check]:
    checks: list[Check] = []
    country, prov = profile.get("country", "CA"), profile.get("province", "ON")
    registered = bool(profile.get("gst_registered", True))
    for t in r.taxes:
        t.kind, t.recoverable = classify_tax(t.label, country, prov, registered)
        if r.doc_kind == "sales_invoice":
            t.recoverable = False  # tax on our own sales is collected for the government, not an input tax credit

    lines_sum = q(sum((ln.amount for ln in r.lines), ZERO))
    if r.lines and r.subtotal is not None:
        ok = abs(lines_sum - r.subtotal) <= TOL
        checks.append(Check("Line items = subtotal", "pass" if ok else "warn",
                            f"{len(r.lines)} lines sum to {fmt(lines_sum)} vs subtotal {fmt(r.subtotal)}"
                            + ("" if ok else f" (diff {fmt(r.subtotal - lines_sum)}: missing line, discount or mis-read)")))
    tax_total = q(sum((t.amount for t in r.taxes), ZERO))
    base = r.subtotal if r.subtotal is not None else (lines_sum if r.lines else None)
    if base is not None and r.total is not None:
        computed = q(base + tax_total + (r.tip or ZERO))
        ok = abs(computed - r.total) <= TOL
        checks.append(Check("Subtotal + tax + tip = total", "pass" if ok else "fail",
                            f"{fmt(base)} + {fmt(tax_total)} tax" + (f" + {fmt(r.tip)} tip" if r.tip else "")
                            + f" = {fmt(computed)} vs printed total {fmt(r.total)}"))
    elif r.total is None:
        checks.append(Check("Total present", "fail", "No total found on the document"))

    # tax plausibility
    if country == "CA" and r.taxes and base:
        expected = CA_RATES.get(prov, {})
        explicit = any(ln.taxable is not None for ln in r.lines)
        taxable_base = q(sum((ln.amount for ln in r.lines if ln.taxable), ZERO)) if explicit else base
        for t in r.taxes:
            exp_rate = expected.get(t.kind) or (Decimal("5") if t.kind == "GST" else None)
            if not exp_rate or not taxable_base:
                continue
            eff = (t.amount / taxable_base * 100).quantize(Decimal("0.01"))
            exp_amt = q(taxable_base * exp_rate / 100)
            if abs(exp_amt - t.amount) <= Decimal("0.05"):
                checks.append(Check(f"{t.kind} rate check", "pass",
                                    f"{fmt(t.amount)} = {exp_rate}% of taxable {fmt(taxable_base)}"
                                    + (" (zero-rated items excluded)" if explicit and taxable_base != base else "")))
            else:
                status = "info" if not explicit else "warn"
                checks.append(Check(f"{t.kind} rate check", status,
                                    f"Effective {eff}% vs {exp_rate}% expected in {prov}"
                                    + ("; likely a mix of zero-rated (basic groceries) and taxable items" if not explicit else "")))
        # CRA ITC documentation (Input Tax Credit Information Regulations, thresholds since 2021)
        if registered and r.total is not None and any(t.recoverable for t in r.taxes):
            if r.total >= Decimal("100") and not r.supplier_tax_id:
                checks.append(Check("ITC documentation", "warn",
                                    "Purchase ≥ $100 without the supplier's GST/HST registration number - CRA can deny the ITC"))
            elif r.total >= Decimal("500"):
                checks.append(Check("ITC documentation", "info",
                                    "≥ $500: CRA also expects the buyer's name, payment terms and item descriptions"))
            else:
                checks.append(Check("ITC documentation", "pass",
                                    "Supplier GST/HST number present" if r.supplier_tax_id else "Under $100: name, date and total suffice"))
    if r.date is None:
        checks.append(Check("Date present", "warn", "No date found - matching relies on amount and merchant only"))
    return checks
