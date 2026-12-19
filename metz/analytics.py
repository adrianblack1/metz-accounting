"""Financial intelligence - the deterministic half of Sol.

Every figure Sol may talk about is computed here, in code, from the reconciled entries and the
uploaded source documents. Each fact carries:
    id       stable identifier Sol must cite (e.g. "pnl.net_income")
    value    the number (float) and unit (cad | pct | pp | days | count | text)
    display  exactly how the number is written ("$6,722.42", "31.4%")
    basis    how it was computed, in words
    refs     links to the accounts / transactions / entries / documents it comes from
    status   verified (from reconciled books) | estimated (method stated) | incomplete (data missing)
    caveat   what the figure does NOT tell you
The language model never computes; it only explains facts, and code rejects any sentence whose
numbers are not in the facts it cites (see sol.py).
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from .ledger import PNL_TYPES, balances, opening_statement
from .money import ZERO, q

LABOUR = ("6150", "6155")
FIXED = ("6080", "6040", "6110", "6100", "6130")


def _f(d) -> float:
    return float(q(Decimal(d))) if d is not None else 0.0


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


def _display(value, unit: str) -> str:
    if unit == "cad":
        return _money(value)
    if unit == "pct":
        return f"{value:.1f}%"
    if unit == "pp":
        return f"{value:+.1f} pts"
    if unit == "days":
        return f"{value:.0f} days"
    if unit == "count":
        return f"{int(value)}"
    return str(value)


class Facts:
    def __init__(self):
        self.items: list[dict] = []
        self.ids: set[str] = set()

    def add(self, fid: str, group: str, label: str, value, unit: str, basis: str, refs=None, status="verified",
            caveat: str = "", display: str | None = None, severity: str | None = None) -> dict:
        if fid in self.ids:
            return next(f for f in self.items if f["id"] == fid)
        v = round(float(value), 2) if isinstance(value, (int, float, Decimal)) else value
        fact = {"id": fid, "group": group, "label": label, "value": v, "unit": unit,
                "display": display if display is not None else _display(v, unit), "basis": basis,
                "refs": (refs or [])[:25], "status": status, "caveat": caveat}
        if severity:
            fact["severity"] = severity
        self.items.append(fact)
        self.ids.add(fid)
        return fact

    def get(self, fid: str) -> dict | None:
        return next((f for f in self.items if f["id"] == fid), None)


def _sentence(text: str) -> str:
    """Upper-case the first letter only (str.capitalize would lower-case HST, POS, Uber Eats...)."""
    return text[:1].upper() + text[1:]


def _pct(a, b) -> float | None:
    return float(Decimal(a) / Decimal(b) * 100) if b and Decimal(b) != 0 else None


def build(run) -> dict:
    chart, pnl = run.chart, run.pnl
    F = Facts()
    starts = [sa.period_start for sa in run.accounts.values() if sa.period_start]
    ends = [sa.period_end for sa in run.accounts.values() if sa.period_end]
    p0, p1 = (min(starts), max(ends)) if starts and ends else (None, None)
    days = (p1 - p0).days + 1 if p0 and p1 else 30
    period = {"start": p0.isoformat() if p0 else None, "end": p1.isoformat() if p1 else None, "days": days,
              "label": f"{p0:%b %d} – {p1:%b %d, %Y}" if p0 and p1 else "uploaded period"}
    entries = [je for je in run.entries if je.kind != "opening_balance"]
    b_all = balances(run.entries)
    unapproved = sum(1 for je in run.entries if je.status != "approved")
    st_note = "Built from proposed entries that a person has not approved yet." if unapproved else ""

    def acct_refs(types):
        return [{"type": "account", "id": a.code} for a in chart.sorted_accounts()
                if a.type in types and q(b_all.get(a.code, ZERO)) != ZERO]

    # ------------------------------------------------------------ performance
    tot = pnl.get("totals", {})
    rev, cogs, opex, oth = (Decimal(tot.get(k, 0)) for k in ("revenue", "cogs", "expense", "other_income"))
    net = Decimal(pnl.get("net_income", 0))
    cash_sales = [t for t in run.txns if t.status == "active" and t.decision and t.decision.rule_id == "R20"]
    rev_cav = []
    if cash_sales:
        rev_cav.append(f"includes {len(cash_sales)} cash deposit(s) booked tax-included until a POS Z-report splits the HST")
    unrec = [c for c in pnl.get("unrecognized_clearing", []) if c.get("state") == "unrecognized"]
    if unrec:
        rev_cav.append("excludes " + ", ".join(f"{c['name'].replace(' Clearing', '')} payouts of {_money(_f(c['amount']))}"
                                               for c in unrec) + " not yet recognized (no payout report)")
    F.add("pnl.revenue", "performance", "Revenue", _f(rev), "cad", "Sum of revenue accounts net of refunds and discounts",
          acct_refs({"revenue"}), "incomplete" if unrec else "verified", _sentence("; ".join(rev_cav)))
    F.add("pnl.cogs", "performance", "Cost of goods sold", _f(cogs), "cad", "Sum of cost-of-sales accounts (purchases in the period)",
          acct_refs({"cogs"}), caveat="Purchases, not usage: no closing inventory count was provided" if chart.get("1200") else "")
    F.add("pnl.gross_profit", "performance", "Gross profit", _f(rev - cogs), "cad", "Revenue − cost of goods sold",
          acct_refs({"revenue", "cogs"}))
    if rev:
        F.add("pnl.gross_margin", "performance", "Gross margin", _pct(rev - cogs, rev), "pct", "Gross profit ÷ revenue")
    F.add("pnl.opex", "performance", "Operating expenses", _f(opex), "cad", "Sum of operating-expense accounts",
          acct_refs({"expense"}))
    F.add("pnl.other_income", "performance", "Other income", _f(oth), "cad", "Interest and other non-operating income",
          acct_refs({"other_income"}))
    F.add("pnl.net_income", "performance", "Net income" if net >= 0 else "Net loss", _f(net), "cad",
          "Revenue − cost of goods sold − operating expenses + other income", acct_refs(PNL_TYPES),
          "incomplete" if unrec else "verified", st_note)
    if rev:
        F.add("pnl.net_margin", "performance", "Net margin", _pct(net, rev), "pct", "Net income ÷ revenue")
    for sec in ("revenue", "cogs", "expense", "other_income"):
        for row in pnl.get("sections", {}).get(sec, []):
            a = chart.get(row["code"])
            F.add(f"acct.{row['code']}", "accounts", row["name"], _f(row["amount"]), "cad",
                  f"{a.type if a else sec} account {row['code']} for the period", [{"type": "account", "id": row["code"]}])
            if sec == "revenue" and rev:
                F.add(f"acct.{row['code']}.share", "accounts", f"{row['name']} share of revenue",
                      _pct(row["amount"], rev), "pct", f"{row['name']} ÷ revenue")

    # ------------------------------------------------------------ locations
    bl = run.by_location or {}
    if bl:
        basis = f"Direct lines by location; shared costs allocated by {bl['basis']} (" + \
                " / ".join(f"{k} {v:.1f}%" for k, v in bl["weights"].items()) + ")"
        F.add("loc.basis", "locations", "Location allocation basis", basis, "text", basis, display=basis,
              status="estimated", caveat="Allocation is a management view; it does not change the company totals")
        for loc, t in bl["totals"].items():
            key = loc.lower().replace(" ", "_")
            F.add(f"loc.{key}.revenue", "locations", f"{loc} revenue", _f(t["revenue"]), "cad",
                  "Revenue recorded for the location (processor report)", status="verified")
            F.add(f"loc.{key}.net", "locations", f"{loc} net income after allocation", _f(t["net"]), "cad", basis,
                  status="estimated")
            if t["revenue"]:
                F.add(f"loc.{key}.margin", "locations", f"{loc} net margin after allocation", _pct(t["net"], t["revenue"]),
                      "pct", "Location net ÷ location revenue", status="estimated")
            direct = sum((r["direct"][loc] for r in bl["rows"] if r["type"] in {"cogs", "expense"}), Decimal(0))
            if direct:
                F.add(f"loc.{key}.direct_costs", "locations", f"{loc} costs recorded directly", _f(direct), "cad",
                      "Cost lines tagged to the location (processor fees, refunds, suppliers by location history)")

    # ------------------------------------------------------------ cost & margin
    labour = sum((Decimal(r["amount"]) for r in pnl.get("sections", {}).get("expense", []) if r["code"] in LABOUR), ZERO)
    net_pay_only = any(t.decision and t.decision.rule_id == "R12" for t in run.txns if t.status == "active")
    lab_cav = "Bank shows net pay; gross wages, withholdings and employer costs come from the payroll register" if net_pay_only else ""
    if rev:
        F.add("cost.cogs_pct", "costs", "Cost of goods sold as % of revenue", _pct(cogs, rev), "pct", "COGS ÷ revenue",
              acct_refs({"cogs"}))
    if labour:
        F.add("cost.labour", "costs", "Labour cost", _f(labour), "cad", "Wages + employer payroll costs",
              [{"type": "account", "id": c} for c in LABOUR if chart.get(c)], "estimated" if net_pay_only else "verified", lab_cav)
        if rev:
            F.add("cost.labour_pct", "costs", "Labour as % of revenue", _pct(labour, rev), "pct", "Labour cost ÷ revenue",
                  status="estimated" if net_pay_only else "verified", caveat=lab_cav)
            F.add("cost.prime_pct", "costs", "Prime cost (COGS + labour) as % of revenue", _pct(cogs + labour, rev), "pct",
                  "(COGS + labour) ÷ revenue", status="estimated" if net_pay_only else "verified", caveat=lab_cav)
    rent = Decimal(next((r["amount"] for r in pnl.get("sections", {}).get("expense", []) if r["code"] == "6080"), 0))
    if rent and rev:
        F.add("cost.occupancy_pct", "costs", "Rent as % of revenue", _pct(rent, rev), "pct", "Rent & occupancy ÷ revenue",
              [{"type": "account", "id": "6080"}])
    if run.payouts:
        gross_in = sum((p.net_sales + p.tax + p.tips for p in run.payouts), ZERO)
        fees = sum((p.fees for p in run.payouts), ZERO)
        if gross_in:
            F.add("cost.fee_rate", "costs", "Effective card-processing fee rate", _pct(fees, gross_in), "pct",
                  "Processor fees ÷ card receipts (sales + tax + tips) in the payout report",
                  [{"type": "doc", "id": run.payouts[0].doc_id}])
        cb = [p for p in run.payouts if p.chargebacks or p.refunds]
        if cb:
            F.add("cost.refunds", "costs", "Refunds and chargebacks (processor)", _f(sum((p.refunds + p.chargebacks for p in cb), ZERO)),
                  "cad", "Refunds + chargebacks in the payout report", [{"type": "je", "id": p.je_id} for p in cb if p.je_id])
    expenses = sorted(pnl.get("sections", {}).get("expense", []), key=lambda r: -Decimal(r["amount"]))
    for i, r in enumerate(expenses[:3], 1):
        F.add(f"cost.top{i}", "costs", f"Largest expense #{i}: {r['name']}", _f(r["amount"]), "cad",
              f"Ranked operating-expense accounts; {r['name']} is #{i}", [{"type": "account", "id": r["code"]}])

    # ------------------------------------------------------------ prior-year trend
    py = next((s for s in run.statements if s.kind == "income_statement"), None)
    if py:
        months = max(1, round(((py.period_end - py.period_start).days + 1) / 30.44)) if py.period_start and py.period_end else 12
        pyt = defaultdict(lambda: ZERO)
        py_acct = defaultdict(lambda: ZERO)
        for ln in py.lines:
            pyt[ln.section] += ln.amount
            if ln.account_code:
                py_acct[ln.account_code] += ln.amount
        lbl = f"FY{py.period_end.year}" if py.period_end else "prior year"
        cav = f"{lbl} monthly average (annual ÷ {months}); monthly detail is not available, so seasonality is not controlled"
        ref = [{"type": "doc", "id": next((d.id for d in run.documents if d.summary.get("statement_id") == py.id), "")}]
        py_rev = pyt["revenue"] / months
        F.add("py.revenue_month", "trends", f"{lbl} average monthly revenue", _f(py_rev), "cad",
              f"{lbl} revenue ÷ {months}", ref, "estimated", cav)
        if py_rev:
            F.add("trend.revenue_vs_py", "trends", f"Revenue vs {lbl} monthly average", _pct(rev - py_rev, py_rev), "pct",
                  f"(this period − {lbl} monthly average) ÷ {lbl} monthly average", ref, "estimated", cav,
                  display=f"{_pct(rev - py_rev, py_rev):+.1f}%")
        if pyt["revenue"]:
            py_cogs_pct = _pct(pyt["cogs"], pyt["revenue"])
            F.add("py.cogs_pct", "trends", f"{lbl} COGS as % of revenue", py_cogs_pct, "pct", f"{lbl} COGS ÷ revenue", ref)
            if rev:
                F.add("trend.cogs_pct_vs_py", "trends", f"COGS % vs {lbl}", _pct(cogs, rev) - py_cogs_pct, "pp",
                      f"this period's COGS % − {lbl} COGS %", ref, "estimated")
            py_lab = sum((py_acct[c] for c in LABOUR), ZERO)
            if py_lab:
                F.add("py.labour_pct", "trends", f"{lbl} labour as % of revenue", _pct(py_lab, pyt["revenue"]), "pct",
                      f"{lbl} wages + employer costs ÷ revenue", ref)
                if labour and rev:
                    F.add("trend.labour_pct_vs_py", "trends", f"Labour % vs {lbl}", _pct(labour, rev) - _pct(py_lab, pyt["revenue"]),
                          "pp", f"this period's labour % − {lbl} labour %", ref, "estimated", lab_cav)
            py_net = pyt["revenue"] + pyt["other_income"] - pyt["cogs"] - pyt["expense"]
            F.add("py.net_month", "trends", f"{lbl} average monthly net income", _f(py_net / months), "cad",
                  f"{lbl} net income ÷ {months}", ref, "estimated", cav)
        for r in pnl.get("sections", {}).get("expense", []):
            base = py_acct.get(r["code"], ZERO) / months
            cur = Decimal(r["amount"])
            if base > 0 and cur - base > 300 and cur > base * Decimal("1.5"):
                F.add(f"anom.spike.{r['code']}", "anomalies", f"{r['name']} above {lbl} monthly average",
                      _pct(cur - base, base), "pct", f"{r['name']} this period ({_money(_f(cur))}) vs {lbl} monthly "
                      f"average ({_money(_f(base))})", [{"type": "account", "id": r["code"]}], "estimated", cav,
                      display=f"{_pct(cur - base, base):+.1f}%", severity="medium")

    # ------------------------------------------------------------ weekly series (for the chart)
    weeks: dict = defaultdict(lambda: {"revenue": ZERO, "spend": ZERO})
    for je in entries:
        if not je.date:
            continue
        wk = je.date - timedelta(days=je.date.weekday())
        for ln in je.lines:
            typ = chart.type_of(ln.account_code)
            if typ == "revenue":
                weeks[wk]["revenue"] += ln.credit - ln.debit
            elif typ in {"cogs", "expense"}:
                weeks[wk]["spend"] += ln.debit - ln.credit
    series = [{"week": k.isoformat(), "label": f"{k:%b %d}", "revenue": _f(v["revenue"]), "spend": _f(v["spend"])}
              for k, v in sorted(weeks.items())]
    if series:
        top = max(series, key=lambda s: s["spend"])
        F.add("trend.peak_spend_week", "trends", f"Highest-spend week (week of {top['label']})", top["spend"], "cad",
              "Weekly cost of goods sold + operating expenses by entry date")

    # ------------------------------------------------------------ cash flow
    banks = [sa for sa in run.accounts.values() if sa.kind == "bank"]
    op_in = op_out = inv = fin = moved = ZERO
    refs_inv, refs_fin = [], []
    for t in run.txns:
        sa = run.accounts.get(t.account_key)
        if t.status != "active" or not t.decision or not sa or sa.kind != "bank":
            continue
        d = t.decision
        a = chart.get(d.account_code)
        signed = t.amount if t.direction == "in" else -t.amount
        if d.nature == "internal_transfer" and a and a.subtype in {"bank", "cash"}:
            moved += signed
        elif d.nature in {"asset_purchase"} or (a and a.subtype == "fixed_asset"):
            inv += signed
            refs_inv.append({"type": "txn", "id": t.id})
        elif d.nature in {"loan_payment", "loan_proceeds", "owner_contribution", "owner_draw_personal"} or \
                (a and a.subtype in {"loan", "shareholder", "capital", "drawings"}):
            fin += signed
            refs_fin.append({"type": "txn", "id": t.id})
        elif signed > 0:
            op_in += signed
        else:
            op_out += -signed
    if banks:
        opening = sum((sa.opening_balance or ZERO for sa in banks), ZERO)
        closing = sum((sa.closing_balance or ZERO for sa in banks), ZERO)
        brefs = [{"type": "account", "id": sa.gl_code} for sa in banks]
        F.add("cash.opening", "cash", "Cash in uploaded bank accounts at the start", _f(opening), "cad",
              "Statement opening balances", brefs)
        F.add("cash.closing", "cash", "Cash in uploaded bank accounts at the end", _f(closing), "cad",
              "Statement closing balances (reconciled to the ledger)", brefs)
        F.add("cash.net_change", "cash", "Change in bank cash", _f(closing - opening), "cad", "Closing − opening", brefs)
        F.add("cash.operating", "cash", "Operating cash flow", _f(op_in - op_out), "cad",
              "Customer receipts and processor payouts − payments to suppliers, staff, landlord, tax authority and the card",
              brefs, "verified", "Loan interest is included in financing with the loan payment")
        F.add("cash.investing", "cash", "Investing cash flow (equipment)", _f(inv), "cad", "Capital purchases paid from the bank", refs_inv)
        F.add("cash.financing", "cash", "Financing cash flow", _f(fin), "cad",
              "Loan payments and money from / to the owner", refs_fin)
        if moved:
            F.add("cash.moved_to_savings", "cash", "Moved to accounts without an uploaded statement", _f(-moved), "cad",
                  "Transfers to the business's own savings / cash (not spending)")
        daily_out = op_out / days if days else ZERO
        if daily_out:
            F.add("cash.daily_burn", "cash", "Average daily operating outflow", _f(daily_out), "cad",
                  f"Operating payments ÷ {days} days", status="estimated")
            F.add("cash.days_on_hand", "cash", "Days of operating payments covered by bank cash", float(closing / daily_out), "days",
                  "Closing bank cash ÷ average daily operating outflow", brefs, "estimated",
                  "Ignores money in transit, savings and new sales; a planning signal, not a forecast",
                  severity="high" if closing / daily_out < 15 else ("medium" if closing / daily_out < 30 else None))
    fixed = sum((Decimal(r["amount"]) for r in pnl.get("sections", {}).get("expense", []) if r["code"] in FIXED), ZERO)
    loan_pay = sum((t.amount for t in run.txns if t.status == "active" and t.decision and t.decision.nature == "loan_payment"), ZERO)
    if fixed or loan_pay:
        F.add("cash.fixed_commitments", "cash", "Recurring fixed commitments this period", _f(fixed + loan_pay), "cad",
              "Rent, insurance, telecom, software, utilities and loan payments", [{"type": "account", "id": c} for c in FIXED if chart.get(c)],
              "estimated", "Assumes the same commitments repeat next month")

    # ------------------------------------------------------------ balance sheet / working capital
    def bal(code, credit=False):
        v = b_all.get(code, ZERO) if code else ZERO
        return q(-v if credit else v)

    def add_bs(fid, code, label, credit, basis, caveat=""):
        if code and chart.get(code) and bal(code, credit) != ZERO:
            F.add(fid, "balance", label, _f(bal(code, credit)), "cad", basis, [{"type": "account", "id": code}], caveat=caveat)

    add_bs("bs.ar", "1100", "Owed by customers (accounts receivable)", False, "Open sales invoices")
    add_bs("bs.ap", "2000", "Owed to suppliers (accounts payable)", True, "Unpaid supplier invoices",
           "Opening payables from the prior balance sheet are assumed still open until supplier payments are matched"
           if opening_statement(run) else "")
    add_bs("bs.sales_tax", chart.roles.get("sales_tax"), "GST/HST owed for the period", True,
           "Tax collected − input tax credits claimed − remittances", "Set aside for the next return; ITCs without receipts are not claimed")
    add_bs("bs.tips", "2350", "Tips owed to staff", True, "Card tips collected through the processor")
    add_bs("bs.loan", chart.roles.get("loan"), "Loan balance", True, "Prior balance + borrowing − principal repaid")
    add_bs("bs.shareholder", chart.roles.get("shareholder"), "Owed to the shareholder", True,
           "Shareholder loan balance (money the owner put in, net of withdrawals and personal items)")
    for c in pnl.get("unrecognized_clearing", []):
        state = c.get("state")
        F.add(f"bs.clearing.{c['code']}", "balance",
              f"{c['name'].replace(' Clearing', '')} payouts in transit" if state == "in_transit"
              else f"{c['name'].replace(' Clearing', '')} payouts not yet recognized as sales",
              abs(_f(c["amount"])), "cad",
              "Processor payouts reported but not yet deposited" if state == "in_transit"
              else "Net payouts received with no payout report", [{"type": "account", "id": c["code"]}],
              "verified" if state == "in_transit" else "incomplete")

    # ------------------------------------------------------------ anomalies
    for t in run.txns:
        if t.status == "active" and "possible_duplicate" in t.flags:
            F.add(f"anom.dup.{t.id}", "anomalies", f"Possible duplicate charge: {t.merchant}", _f(t.amount), "cad",
                  f"Same merchant, amount and date as {t.linked_txn_id}", [{"type": "txn", "id": t.linked_txn_id},
                                                                       {"type": "txn", "id": t.id}], severity="high")
    out_by_acct = defaultdict(list)
    for t in run.txns:
        if t.status == "active" and t.direction == "out" and t.decision:
            out_by_acct[t.decision.account_code].append(t)
    all_out = [t.amount for ts in out_by_acct.values() for t in ts]
    med = Decimal(statistics.median(all_out)) if all_out else ZERO
    hist = getattr(run, "history_model", None)
    for code, ts in out_by_acct.items():
        if chart.type_of(code) not in {"cogs", "expense"} and (chart.get(code) is None or chart.get(code).subtype != "fixed_asset"):
            continue  # tax remittances, transfers, loans and owner money are not spending anomalies
        amts = [t.amount for t in ts]
        m = Decimal(statistics.median(amts))
        mad = Decimal(statistics.median([abs(x - m) for x in amts])) if len(amts) >= 3 else ZERO
        for t in ts:
            robust = mad and (t.amount - m) / (Decimal("1.4826") * mad) > Decimal("3.5")
            new_vendor = hist is not None and hist.n and hist.predict(t.description, "out") is None
            big = med and t.amount >= max(Decimal("1000"), med * 5)
            if robust or (big and new_vendor):
                why = "unusually large for its account (robust z-score > 3.5)" if robust else \
                      f"first payment to this vendor in the client's history and over 5× the median payment ({_money(_f(med))})"
                F.add(f"anom.large.{t.id}", "anomalies", f"Unusual payment: {t.merchant}", _f(t.amount), "cad", why,
                      [{"type": "txn", "id": t.id}], severity="medium")
    personal = [t for t in run.txns if t.status == "active" and t.decision and t.direction == "out"
                and t.decision.account_code == chart.owner_out() and t.decision.nature == "owner_draw_personal"]
    if personal:
        F.add("anom.personal", "anomalies", "Personal spending paid by the business", _f(sum((t.amount for t in personal), ZERO)),
              "cad", "Items classified as personal (charged to the owner, no tax credit)", [{"type": "txn", "id": t.id} for t in personal],
              severity="low")

    # ------------------------------------------------------------ risks
    if net < 0:
        F.add("risk.net_loss", "risks", "The period ran at a loss", _f(net), "cad", "Net income below zero",
              acct_refs(PNL_TYPES), "incomplete" if unrec else "verified", severity="high")
    sus = chart.roles.get("suspense")
    if sus and q(b_all.get(sus, ZERO)) != ZERO:
        F.add("risk.suspense", "risks", "Unclassified amount in suspense", abs(_f(b_all[sus])), "cad",
              "Items parked for a human decision", [{"type": "account", "id": sus}], severity="medium")
    review = [t for t in run.txns if t.status == "active" and t.decision and t.decision.needs_review]
    if review:
        F.add("risk.review_queue", "risks", "Transactions waiting for review", len(review), "count",
              "Proposals below the confidence threshold or flagged by a rule", [{"type": "txn", "id": t.id} for t in review],
              severity="medium")
    unrecon = [r for r in run.recon if not r["reconciled"]]
    if unrecon:
        F.add("risk.unreconciled", "risks", "Accounts that do not reconcile", len(unrecon), "count",
              "Statement closing ≠ ledger balance", [{"type": "account", "id": r["gl_code"]} for r in unrecon], severity="high")

    # ------------------------------------------------------------ close readiness
    rd = run.readiness or {}
    if rd:
        open_items = [i for i in rd.get("items", []) if not i["ok"]]
        F.add("close.score", "close", "Close readiness", rd.get("score", 0), "pct", "Share of close checklist items complete")
        F.add("close.open_items", "close", "Close checklist items still open", len(open_items), "count",
              "; ".join(i["label"] for i in open_items) or "none")
        F.add("close.unapproved", "close", "Entries not yet approved", unapproved, "count",
              "Proposed journal entries without a person's approval", status="verified")

    # ------------------------------------------------------------ limitations (what the data cannot tell)
    lim = []
    for c in unrec:
        src = c["name"].replace(" Clearing", "")
        lim.append((f"lim.report.{c['code']}", f"No {src} payout report: its sales, fees and commissions are not in revenue or expenses",
                    [{"type": "account", "id": c["code"]}]))
    if net_pay_only:
        lim.append(("lim.payroll", "Payroll is net pay from the bank; gross wages and employer costs need the payroll register", []))
    for role, code in chart.roles.items():
        if role.startswith("savings:") or role.startswith("cc:"):
            lim.append((f"lim.missing.{code}", f"{chart.name(code)}: statement not uploaded, so its activity is unknown",
                        [{"type": "account", "id": code}]))
    if chart.get("1200") and q(b_all.get("1200", ZERO)) != ZERO:
        lim.append(("lim.inventory", "No closing inventory count: cost of goods sold is purchases, not what was used", []))
    fixed_assets = [a for a in chart.accounts.values() if a.subtype == "fixed_asset" and q(b_all.get(a.code, ZERO)) != ZERO]
    if fixed_assets and not any(r["code"] == "6900" for r in pnl.get("sections", {}).get("expense", [])):
        lim.append(("lim.depreciation", "No depreciation booked for the period yet (a period-end adjustment)", []))
    if days <= 31 and not py:
        lim.append(("lim.single_period", "One month of data and no prior-year statements: no trend comparison is possible", []))
    if unapproved:
        lim.append(("lim.unapproved", f"{unapproved} entries are proposals until a person approves them", []))
    for fid, text, refs in lim:
        F.add(fid, "limitations", text, text, "text", "Data coverage check", refs, "incomplete", display=text)

    return {"period": period, "facts": F.items, "series": series, "generated_from": {
        "entries": len(run.entries), "approved": len(run.entries) - unapproved, "documents": len(run.documents)}}
