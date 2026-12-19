"""Processor settlements, accounts receivable and location detection (deterministic).

Processor payouts: the bank deposit is NET (sales + tax + tips - refunds - chargebacks - fees).
The deposit clears the processor's clearing account; the payout report then books the gross
picture into the same clearing account, which returns to zero for every settled payout:

    Dr Processor clearing        net payout
    Dr Merchant fees             fees
    Dr Refunds & chargebacks     refunds (net of their tax) + chargebacks + discounts
    Dr GST/HST payable           tax on refunds
        Cr Sales                 gross sales
        Cr GST/HST payable       tax collected
        Cr Tips payable          card tips owed to staff

A payout in the report with no deposit yet = money in transit (clearing keeps a debit balance:
a receivable from the processor). A processor deposit with no report = sales not yet recognized.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from . import merchants
from .money import ZERO, q
from .rules import DELIVERY, PROCESSORS

DELIVERY_NAMES = {n for _, n in DELIVERY}


def _proc_pattern(name: str):
    for pat, n in PROCESSORS + DELIVERY:
        if n == name:
            return pat
    return re.compile(re.escape(name.upper()))


def payout_groups(run) -> dict[tuple[str, str], list]:
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for p in run.payouts:
        groups[(p.processor, p.payout_id)].append(p)
    return groups


def match_payouts(run) -> dict:
    """Pair each payout (all its location rows) with the bank deposit that settled it."""
    stats = {"payouts": 0, "matched": 0, "in_transit": 0, "unmatched_deposits": 0}
    groups = payout_groups(run)
    stats["payouts"] = len(groups)
    used: set[str] = set()
    deposits = [t for t in run.txns if t.status == "active" and t.direction == "in"
                and run.accounts[t.account_key].kind == "bank"]
    for (proc, pid), rows in sorted(groups.items(), key=lambda kv: kv[1][0].date):
        pat = _proc_pattern(proc)
        net = q(sum((p.net for p in rows), ZERO))
        when = rows[0].date
        best = None
        for t in deposits:
            if t.id in used or not pat.search(t.description.upper()):
                continue
            ref = pid and len(pid) >= 5 and pid.upper() in t.description.upper().replace(" ", "")
            if t.amount == net and (ref or timedelta(0) <= t.date - when <= timedelta(days=4)):
                best = (t, "payout id in the bank description" if ref else f"same amount, {(t.date - when).days} day(s) after payout")
                if ref:
                    break
        if best:
            t, why = best
            used.add(t.id)
            t.payout_id = pid
            for p in rows:
                p.matched_txn_id = t.id
            stats["matched"] += 1
            t_flags = getattr(t, "flags", [])
            if "payout_matched" not in t_flags:
                t_flags.append("payout_matched")
            for p in rows:
                p.checks.append(_check("Matched to bank deposit", "pass", f"{t.id} {t.date} {t.amount:,.2f} - {why}"))
        else:
            stats["in_transit"] += 1
            for p in rows:
                p.checks.append(_check("Matched to bank deposit", "warn",
                                       f"No deposit of {net:,.2f} in the uploaded bank statements - in transit or missing"))
    procs = {p.processor for p in run.payouts}
    for t in deposits:
        if t.id in used:
            continue
        for proc in procs:
            if _proc_pattern(proc).search(t.description.upper()):
                stats["unmatched_deposits"] += 1
                t.flags.append("payout_unmatched")
    return stats


def _check(name, status, detail):
    from .models import Check
    return Check(name, status, detail)


def match_sales_invoices(run) -> int:
    """Customer payments: an incoming deposit equal to an open sales invoice, on or after its date."""
    n = 0
    open_inv = [r for r in run.receipts if r.status == "active" and r.doc_kind == "sales_invoice" and r.total]
    cands = [t for t in run.txns if t.status == "active" and t.direction == "in" and not t.receipt_id
             and not t.payout_id and run.accounts[t.account_key].kind == "bank"]
    for r in sorted(open_inv, key=lambda x: x.date or x.id):
        best, score = None, 0.0
        for t in cands:
            if t.receipt_id or t.amount != r.total or (r.date and not (0 <= (t.date - r.date).days <= 120)):
                continue
            s = 0.6 + 0.4 * merchants.similarity(r.customer or "", t.description)
            if s > score:
                best, score = t, s
        if best and score >= 0.6:
            best.receipt_id, r.matched_txn_id = r.id, best.id
            r.match_score, r.match_reasons = round(score, 2), [f"amount exact ({r.total:,.2f})", f"received {best.date}"]
            n += 1
    return n


def detect_locations(run) -> list[str]:
    """Locations come from the processor report and the profile; transactions mentioning one are tagged."""
    names = [x.strip() for x in str(run.profile.get("locations") or "").split(",") if x.strip()]
    for p in run.payouts:
        if p.location and p.location not in names:
            names.append(p.location)
    run.locations = names
    if len(names) < 2:
        return names
    for t in run.txns:
        up = t.description.upper()
        for loc in names:
            if re.search(r"\b" + re.escape(loc.upper()) + r"\b", up):
                t.location = loc
                break
    return names


def refund_tax(p) -> Decimal:
    if not p.refunds or not p.net_sales or not p.tax:
        return ZERO
    rate = p.tax / p.net_sales
    return q(p.refunds * rate / (1 + rate))
