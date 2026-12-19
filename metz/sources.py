"""Parsers for the non-statement financial documents (deterministic, no AI cost for CSV/XLSX).

  * POS / payment-processor payout reports (Square, Stripe, Shopify, Moneris, Toast, Clover, ...)
  * Prior financial statements: balance sheet, income statement, trial balance
  * Accounting exports: general-ledger detail from QuickBooks / Xero / Sage (history to learn from)

Each parser returns the same extraction shape Claude produces for a PDF of the same document,
so materialization, validation and traceability (document, row, raw text) are identical.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .models import Check, FinancialStatement, Payout, SourceRef, StatementLine
from .money import ZERO, parse_amount, q
from .rules import DELIVERY, PROCESSORS

SECTIONS = ("asset", "liability", "equity", "revenue", "cogs", "expense", "other_income")


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (h or "").lower())).strip()


def _find(header: list[str], names: list[str], used: set[int]) -> int | None:
    normed = [_norm(c) for c in header]
    for n in names:  # exact first, in priority order
        for i, h in enumerate(normed):
            if i not in used and h == n:
                return i
    for n in names:
        if len(n) < 4:
            continue
        for i, h in enumerate(normed):
            if i not in used and h and n in h:
                return i
    return None


def _columns(header: list[str], spec: dict[str, list[str]]) -> dict[str, int]:
    used: set[int] = set()
    out: dict[str, int] = {}
    for key, names in spec.items():
        i = _find(header, names, used)
        if i is not None:
            out[key] = i
            used.add(i)
    return out


PAYOUT_COLS = {
    "payout_id": ["payout id", "deposit id", "transfer id", "settlement id", "batch id", "payout"],
    "date": ["payout date", "deposit date", "transfer date", "settlement date", "date"],
    "location": ["location", "store", "site", "outlet", "business location"],
    "net_sales": ["net sales"],
    "gross_sales": ["gross sales", "gross"],
    "discounts": ["discounts", "discount", "comps"],
    "tax": ["tax collected", "sales tax", "gst hst", "tax", "hst", "gst"],
    "tips": ["tips", "tip", "gratuity", "gratuities"],
    "refunds": ["refunds", "returns", "refunds returns"],
    "chargebacks": ["chargebacks", "chargeback", "disputes"],
    "fees": ["processing fees", "fees", "fee"],
    "net": ["net payout", "payout amount", "deposit amount", "net total", "net amount", "net deposit"],
}
FS_COLS = {
    "code": ["account code", "account number", "account no", "code", "no", "number"],
    "name": ["account name", "account", "description", "line item", "name"],
    "section": ["section", "type", "account type", "category", "class"],
    "debit": ["debit", "debits"],
    "credit": ["credit", "credits"],
    "amount": ["amount", "balance", "total", "closing balance", "ending balance", "value"],
}
GL_COLS = {
    "location": ["location", "class", "department", "dept", "site"],
    "date": ["date", "transaction date", "posting date", "txn date"],
    "account": ["account", "account name", "gl account", "split"],
    "description": ["description", "memo", "memo description", "name", "payee", "details"],
    "debit": ["debit", "debits"],
    "credit": ["credit", "credits"],
    "amount": ["amount", "net amount"],
}


def _header_row(rows: list[list[str]], need) -> tuple[int, dict] | None:
    for i, row in enumerate(rows[:25]):
        if need(row):
            return i, row
    return None


def detect_table_kind(rows: list[list[str]], filename: str) -> str:
    """bank (default) | processor_report | financial_statement | gl_export"""
    stem = Path(filename).stem.lower()
    for row in rows[:25]:
        h = {_norm(c) for c in row if c and c.strip()}
        joined = " | ".join(h)
        has_fees = any(x in h for x in ("fees", "processing fees", "fee"))
        has_net = any(x in joined for x in ("net payout", "payout amount", "net total", "deposit amount", "net deposit"))
        has_sales = any("sales" in x for x in h)
        if has_fees and has_net and has_sales:
            return "processor_report"
        has_date = any(x in h for x in GL_COLS["date"] + ["posted date"])
        has_account = any(x in h for x in ("account", "account name", "gl account"))
        has_money = bool(h & {"debit", "credit", "amount", "balance", "total", "debits", "credits"})
        if has_date and has_account and has_money:
            return "gl_export"
        if has_account and has_money and not has_date:
            return "financial_statement"
    if re.search(r"balance.?sheet|income.?statement|trial.?balance|financial.?statement|profit.?(and|&).?loss", stem):
        return "financial_statement"
    if re.search(r"payout|settlement|sales.?summary", stem):
        return "processor_report"
    return "bank"


def processor_name(text: str) -> str:
    up = text.upper()
    for pat, name in PROCESSORS + DELIVERY:
        if pat.search(up):
            return name
    return "Payment processor"


def _money(row: list[str], cols: dict, key: str) -> str | None:
    if key not in cols or cols[key] >= len(row):
        return None
    v = parse_amount(row[cols[key]])
    return None if v is None else str(v)


# ---------------------------------------------------------------- processor report
def parse_processor_report(rows: list[list[str]], filename: str, parse_date) -> dict:
    found = _header_row(rows, lambda r: "net" in " ".join(_norm(c) for c in r) and any(_norm(c) in {"fees", "processing fees", "fee"} for c in r))
    if not found:
        raise ValueError("Payout report: could not find the header row (payout date, sales, fees, net payout)")
    hi, header = found
    cols = _columns(header, PAYOUT_COLS)
    if "net" not in cols or "date" not in cols:
        raise ValueError("Payout report needs a payout date and a net payout column")
    preamble = " ".join(" ".join(c for c in r if c) for r in rows[:hi])
    payouts = []
    for n, r in enumerate(rows[hi + 1:], start=1):
        if not any(c.strip() for c in r):
            continue
        cell = lambda k: (r[cols[k]].strip() if k in cols and cols[k] < len(r) else "")  # noqa: E731
        d = parse_date(cell("date"))
        if d is None or re.match(r"total", cell("payout_id") or cell("location"), re.I):
            continue
        payouts.append({"payout_id": cell("payout_id") or f"{d.isoformat()}-{n}", "date": d.isoformat(),
                        "location": cell("location") or None,
                        **{k: _money(r, cols, k) for k in ("gross_sales", "discounts", "net_sales", "tax", "tips",
                                                         "refunds", "chargebacks", "fees", "net")},
                        "row": n, "raw_text": ", ".join(c for c in r if c)})
    if not payouts:
        raise ValueError("Payout report has no dated payout rows")
    return {"document_type": "processor_report", "legibility": "clear",
            "issuer": processor_name(f"{Path(filename).stem.replace('_', ' ')} {preamble}"),
            "statement": None, "transactions": [], "receipt": None, "payouts": payouts,
            "financial_statement": None, "notes": []}


# ---------------------------------------------------------------- financial statements
_SECTION_WORDS = [
    ("other_income", r"other income|non.?operating income|interest income"),
    ("cogs", r"cost of (goods|sales)|cost of revenue|direct costs|cogs"),
    ("revenue", r"revenue|sales|income from operations|^income$"),
    ("expense", r"expenses?|operating costs|overheads?"),
    ("asset", r"assets?"),
    ("liability", r"liabilit"),
    ("equity", r"equity|shareholders|owner'?s? capital|capital and reserves"),
]


def section_of(text: str) -> str | None:
    t = (text or "").strip().lower()
    t = {"other income": "other income"}.get(t, t)
    for sec, pat in _SECTION_WORDS:
        if re.search(pat, t):
            return sec
    return None


def _statement_dates(text: str, parse_date) -> tuple[str, date | None, date | None, date | None]:
    low = text.lower()
    kind = ("trial_balance" if "trial balance" in low else
            "income_statement" if re.search(r"income statement|profit (and|&) loss|statement of (operations|earnings|income)|p&l", low) else
            "balance_sheet" if re.search(r"balance sheet|financial position", low) else "")
    as_of = start = end = None
    m = re.search(r"(?:as at|as of)\s+([A-Za-z]+\.? \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})", text, re.I)
    if m:
        as_of = parse_date(m.group(1).replace(".", ""))
    m = re.search(r"(?:year|period)\s+ended\s+([A-Za-z]+\.? \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})", text, re.I)
    if m:
        end = parse_date(m.group(1).replace(".", ""))
        if end:
            start = date(end.year - 1, end.month, end.day) + timedelta(days=1)
    m = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:to|-|–)\s*(\d{4}-\d{2}-\d{2})", text)
    if m:
        start, end = parse_date(m.group(1)), parse_date(m.group(2))
    return kind, as_of, start, end


def parse_financial_statement(rows: list[list[str]], filename: str, parse_date) -> dict:
    found = _header_row(rows, lambda r: any(_norm(c) in {"account", "account name", "description", "line item"} for c in r)
                        and any(_norm(c) in {"amount", "balance", "total", "debit", "credit", "debits", "credits"}
                                or re.fullmatch(r"(fy ?)?\d{4}", _norm(c)) for c in r))
    if not found:
        raise ValueError("Financial statement: could not find an account / amount header row")
    hi, header = found
    cols = _columns(header, FS_COLS)
    if "amount" not in cols and "debit" not in cols:  # e.g. a column headed "2025" / "FY2025"
        for i, c in enumerate(header):
            if re.fullmatch(r"(fy ?)?\d{4}", _norm(c)) and i not in cols.values():
                cols["amount"] = i
                break
    preamble = " ".join(" ".join(c for c in r if c) for r in rows[:hi])
    kind, as_of, start, end = _statement_dates(f"{preamble} {Path(filename).stem.replace('_', ' ')}", parse_date)
    if not kind:
        kind = "trial_balance" if "debit" in cols else "balance_sheet"
    if not as_of and not end:  # fall back to a date in the file name
        m = re.search(r"(\d{4}-\d{2}-\d{2})", filename)
        if m:
            as_of = parse_date(m.group(1))
        m = re.search(r"fy ?(\d{4})", filename, re.I)
        if m and kind == "income_statement":
            end = date(int(m.group(1)), 12, 31)
            start = date(int(m.group(1)), 1, 1)
    lines, current = [], None
    for n, r in enumerate(rows[hi + 1:], start=1):
        cell = lambda k: (r[cols[k]].strip() if k in cols and cols[k] < len(r) else "")  # noqa: E731
        name = cell("name")
        if not name:
            continue
        sec_cell = section_of(cell("section")) if cell("section") else None
        if "debit" in cols or "credit" in cols:
            dr, cr = parse_amount(cell("debit")) or ZERO, parse_amount(cell("credit")) or ZERO
            amount, is_tb = (dr - cr) if (dr or cr) else None, True
        else:
            amount, is_tb = parse_amount(cell("amount")), False
        if amount is None:  # a heading row such as "ASSETS" or "Operating expenses"
            current = section_of(name) or current
            continue
        if re.match(r"(total|net (income|loss|earnings|profit)|gross (profit|margin))\b", name, re.I):
            continue
        section = sec_cell or current or section_of(name)
        if is_tb:  # trial balance: debit-positive -> natural sign of the section
            amount = amount if section in {"asset", "expense", "cogs", None} else -amount
        lines.append({"code": cell("code") or None, "name": name, "section": section, "amount": str(q(amount)),
                      "row": n, "raw_text": ", ".join(c for c in r if c)})
    if not lines:
        raise ValueError("Financial statement has no account lines")
    return {"document_type": "financial_statement", "legibility": "clear", "issuer": None, "statement": None,
            "transactions": [], "receipt": None, "payouts": [],
            "financial_statement": {"kind": kind, "as_of": as_of.isoformat() if as_of else None,
                                    "period_start": start.isoformat() if start else None,
                                    "period_end": end.isoformat() if end else None, "lines": lines},
            "notes": []}


# ---------------------------------------------------------------- general-ledger export
def parse_gl_export(rows: list[list[str]], filename: str, parse_date) -> dict:
    found = _header_row(rows, lambda r: any(_norm(c) in GL_COLS["date"] for c in r)
                        and any(_norm(c) in {"account", "account name", "gl account"} for c in r))
    if not found:
        raise ValueError("Ledger export: could not find the header row (date, account, description, amount)")
    hi, header = found
    cols = _columns(header, GL_COLS)
    out = []
    for n, r in enumerate(rows[hi + 1:], start=1):
        cell = lambda k: (r[cols[k]].strip() if k in cols and cols[k] < len(r) else "")  # noqa: E731
        d = parse_date(cell("date"))
        if d is None or not cell("account"):
            continue
        if "debit" in cols or "credit" in cols:
            dr, cr = parse_amount(cell("debit")) or ZERO, parse_amount(cell("credit")) or ZERO
        else:
            a = parse_amount(cell("amount")) or ZERO
            dr, cr = (a, ZERO) if a >= 0 else (ZERO, -a)
        out.append({"date": d.isoformat(), "account": cell("account"), "description": cell("description"),
                    "location": cell("location"),
                    "debit": str(dr), "credit": str(cr), "row": n, "raw_text": ", ".join(c for c in r if c)})
    if not out:
        raise ValueError("Ledger export has no dated rows")
    return {"document_type": "gl_export", "legibility": "clear", "issuer": None, "statement": None,
            "transactions": [], "receipt": None, "payouts": [], "financial_statement": None, "gl_rows": out,
            "notes": []}


# ---------------------------------------------------------------- materialize
def _d(v) -> Decimal:
    return parse_amount(v) if v not in (None, "") else ZERO


def materialize_payouts(run, doc, ex: dict, parse_date) -> None:
    processor = ex.get("issuer") or "Payment processor"
    n_before = len(run.payouts)
    for p in ex.get("payouts") or []:
        d = parse_date(p.get("date"))
        net = parse_amount(p.get("net"))
        if d is None or net is None:
            doc.notes.append(f"Row {p.get('row')}: payout skipped (no date or net amount)")
            continue
        net_sales = parse_amount(p.get("net_sales"))
        gross, disc = _d(p.get("gross_sales")), _d(p.get("discounts"))
        if net_sales is None:
            net_sales = q(gross - disc)
        po = Payout(id=run.next_id("P"), doc_id=doc.id, processor=processor, payout_id=str(p.get("payout_id") or ""),
                    date=d, location=(p.get("location") or "").strip(), gross_sales=gross or net_sales + disc,
                    discounts=disc, net_sales=net_sales, tax=_d(p.get("tax")), tips=_d(p.get("tips")),
                    refunds=_d(p.get("refunds")), chargebacks=_d(p.get("chargebacks")), fees=_d(p.get("fees")),
                    net=net, source=SourceRef(doc.id, p.get("page"), p.get("row"), p.get("raw_text") or ""))
        expected = q(po.net_sales + po.tax + po.tips - po.refunds - po.chargebacks - po.fees)
        po.checks.append(Check("Payout arithmetic", "pass" if abs(expected - po.net) <= Decimal("0.01") else "fail",
                               f"net sales {po.net_sales} + tax {po.tax} + tips {po.tips} − refunds {po.refunds} − "
                               f"chargebacks {po.chargebacks} − fees {po.fees} = {expected} vs payout {po.net}"))
        run.payouts.append(po)
    mine = run.payouts[n_before:]
    bad = [p for p in mine if any(c.status == "fail" for c in p.checks)]
    if mine:
        doc.checks.append(Check("Payout arithmetic", "fail" if bad else "pass",
                                f"{len(mine) - len(bad)} of {len(mine)} rows: net sales + tax + tips − refunds − chargebacks − fees "
                                f"= payout" + (f"; rows that do not add up: {', '.join(p.payout_id for p in bad[:5])}" if bad else "")))
    doc.summary = {"processor": processor, "payouts": len({p.payout_id for p in mine}), "rows": len(mine),
                   "locations": sorted({p.location for p in mine if p.location}),
                   "net_sales": str(q(sum((p.net_sales for p in mine), ZERO))),
                   "tax": str(q(sum((p.tax for p in mine), ZERO))), "tips": str(q(sum((p.tips for p in mine), ZERO))),
                   "refunds": str(q(sum((p.refunds + p.chargebacks for p in mine), ZERO))),
                   "fees": str(q(sum((p.fees for p in mine), ZERO))), "net": str(q(sum((p.net for p in mine), ZERO))),
                   "period": [min(p.date for p in mine).isoformat(), max(p.date for p in mine).isoformat()] if mine else None}


def materialize_statement(run, doc, ex: dict, parse_date) -> None:
    fs = ex.get("financial_statement") or {}
    lines = []
    for ln in fs.get("lines") or []:
        amt = parse_amount(ln.get("amount"))
        if amt is None or not ln.get("name"):
            continue
        sec = ln.get("section") if ln.get("section") in SECTIONS else (section_of(ln.get("name")) or "expense")
        lines.append(StatementLine(name=ln["name"].strip(), section=sec, amount=amt, code=ln.get("code") or "",
                                   source=SourceRef(doc.id, ln.get("page"), ln.get("row"), ln.get("raw_text") or "")))
    st = FinancialStatement(id=run.next_id("FS"), doc_id=doc.id, kind=fs.get("kind") or "balance_sheet",
                            as_of=parse_date(fs.get("as_of")), period_start=parse_date(fs.get("period_start")),
                            period_end=parse_date(fs.get("period_end")), lines=lines)
    tot = {s: q(sum((ln.amount for ln in lines if ln.section == s), ZERO)) for s in SECTIONS}
    if st.kind in {"balance_sheet", "trial_balance"}:
        diff = q(tot["asset"] - tot["liability"] - tot["equity"]
                 - (tot["revenue"] + tot["other_income"] - tot["cogs"] - tot["expense"] if st.kind == "trial_balance" else ZERO))
        st.checks.append(Check("Assets = liabilities + equity", "pass" if diff == ZERO else "fail",
                               f"assets {tot['asset']:,.2f} vs liabilities {tot['liability']:,.2f} + equity {tot['equity']:,.2f}"
                               + (f" (difference {diff:,.2f})" if diff else "")))
    else:
        net = q(tot["revenue"] + tot["other_income"] - tot["cogs"] - tot["expense"])
        st.checks.append(Check("Income statement totals", "info",
                               f"revenue {tot['revenue']:,.2f} − cost of sales {tot['cogs']:,.2f} − expenses {tot['expense']:,.2f}"
                               f" + other income {tot['other_income']:,.2f} = net income {net:,.2f}"))
    run.statements.append(st)
    doc.checks.extend(st.checks)
    doc.summary = {"statement_id": st.id, "kind": st.kind, "as_of": st.as_of.isoformat() if st.as_of else None,
                   "period": [st.period_start.isoformat(), st.period_end.isoformat()] if st.period_start and st.period_end else None,
                   "lines": len(lines), "totals": {k: str(v) for k, v in tot.items() if v}}


def materialize_gl(run, doc, ex: dict) -> None:
    rows = []
    for r in ex.get("gl_rows") or []:
        rows.append({**r, "doc_id": doc.id})
    run.gl_rows.extend(rows)
    dates = sorted(r["date"] for r in rows)
    doc.summary = {"rows": len(rows), "accounts": len({r["account"] for r in rows}),
                   "period": [dates[0], dates[-1]] if dates else None}
