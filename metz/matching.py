"""Duplicates, internal transfers and receipt-to-payment matching.

Two very different kinds of 'duplicate':
  * The SAME bank movement seen twice (same statement uploaded as PDF and CSV, overlapping
    statement periods). Only one is real -> the copy is excluded from the books.
  * Two identical debits on ONE statement. Both really left the bank, so both stay in the
    books (otherwise the bank would not reconcile); the second is flagged as a likely
    duplicate vendor charge to recover.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from . import merchants
from .rules import CARD_PAYMENT_IN, CARD_PAYMENT_OUT, OWN_TRANSFER

TRANSFER_WINDOW_DAYS = 4


def dedupe(run) -> dict:
    stats = {"overlap_removed": 0, "possible_duplicates": 0, "duplicate_receipts": 0, "duplicate_files": 0}
    # same bank movement in two different documents for the same account
    seen: dict[tuple, str] = {}
    for t in sorted(run.txns, key=lambda x: (x.account_key, x.date, x.doc_id)):
        key = (t.account_key, t.date, t.direction, t.amount, t.merchant_key, t.balance)
        if key in seen and run.txn(seen[key]).doc_id != t.doc_id:
            t.status = "duplicate"
            t.linked_txn_id = seen[key]
            t.flags.append("overlap_duplicate")
            stats["overlap_removed"] += 1
        else:
            seen.setdefault(key, t.id)
    # identical debits within one statement
    groups: dict[tuple, list] = defaultdict(list)
    for t in run.txns:
        if t.status == "active" and t.direction == "out":
            groups[(t.doc_id, t.date, t.amount, t.merchant_key)].append(t)
    for g in groups.values():
        for t in g[1:]:
            t.flags.append("possible_duplicate")
            t.linked_txn_id = g[0].id
            stats["possible_duplicates"] += 1
    # duplicate receipts
    rseen: dict[tuple, str] = {}
    for r in run.receipts:
        key = (r.merchant_key, r.date, r.total)
        if r.total is not None and key in rseen:
            r.status = "duplicate"
            stats["duplicate_receipts"] += 1
        else:
            rseen[key] = r.id
    return stats


def _looks_like_transfer(desc: str) -> bool:
    d = desc.upper()
    return bool(CARD_PAYMENT_OUT.search(d) or CARD_PAYMENT_IN.search(d) or OWN_TRANSFER.search(d))


def match_transfers(run) -> int:
    """Pair money leaving one uploaded account with the same amount arriving in another."""
    active = [t for t in run.txns if t.status == "active"]
    outs = [t for t in active if t.direction == "out"]
    # 'in' on a bank = money arriving; 'in' on a card = payment received (reduces the balance)
    ins = [t for t in active if t.direction == "in"]
    used: set[str] = set()
    pairs = 0
    for o in sorted(outs, key=lambda x: x.date):
        best, best_score = None, 0.0
        for i in ins:
            if i.id in used or i.account_key == o.account_key or i.amount != o.amount:
                continue
            days = abs((i.date - o.date).days)
            if days > TRANSFER_WINDOW_DAYS:
                continue
            evidence = 0.0
            if _looks_like_transfer(o.description) or _looks_like_transfer(i.description):
                evidence += 0.3
            other_last4 = run.accounts[i.account_key].last4
            mine_last4 = run.accounts[o.account_key].last4
            if other_last4 in o.description or mine_last4 in i.description:
                evidence += 0.3
            if evidence == 0:
                continue  # equal amounts alone are not enough (could be a sale and a purchase)
            score = 0.55 + evidence - 0.03 * days
            if score > best_score:
                best, best_score = i, score
        if best is not None and best_score >= 0.6:
            o.linked_txn_id, best.linked_txn_id = best.id, o.id
            best.status = "transfer_mirror"
            used.add(best.id)
            pairs += 1
    return pairs


def match_receipts(run) -> int:
    cands = [t for t in run.txns if t.status == "active" and t.direction == "out"]
    scored = []
    for r in run.receipts:
        if r.status != "active" or r.total is None or r.doc_kind == "sales_invoice":
            continue
        for t in cands:
            reasons, score = [], 0.0
            diff = t.amount - r.total
            if diff == 0:
                score += 0.5
                reasons.append(f"amount exact ({t.amount:,.2f})")
            elif Decimal("0") < diff <= r.total * Decimal("0.30") and not r.tip:
                score += 0.3
                reasons.append(f"paid {diff:,.2f} more than receipt total - tip added at payment?")
            elif abs(diff) <= Decimal("0.05"):
                score += 0.42
                reasons.append(f"amount within {abs(diff):.2f}")
            else:
                continue
            if r.date:
                days = (t.date - r.date).days
                if days == 0:
                    score += 0.25
                    reasons.append("same day")
                elif 0 < days <= 3:
                    score += 0.2
                    reasons.append(f"posted {days} day(s) after purchase")
                elif -1 <= days <= 6:
                    score += 0.08
                    reasons.append(f"{days:+d} days")
            sim = merchants.similarity(r.merchant, t.description)
            score += 0.25 * sim
            if sim >= 0.5:
                reasons.append(f"merchant name similarity {sim:.0%}")
            acct = run.accounts.get(t.account_key)
            if r.card_last4 and acct and acct.last4 == r.card_last4:
                score += 0.1
                reasons.append(f"card ••{r.card_last4} matches the statement account")
            scored.append((score, r, t, reasons))
    matched_r, matched_t, n = set(), set(), 0
    for score, r, t, reasons in sorted(scored, key=lambda x: -x[0]):
        if score < 0.6 or r.id in matched_r or t.id in matched_t:
            continue
        r.matched_txn_id, r.match_score, r.match_reasons = t.id, round(min(score, 1.0), 2), reasons
        t.receipt_id = r.id
        matched_r.add(r.id)
        matched_t.add(t.id)
        n += 1
    return n
