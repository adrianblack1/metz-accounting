"""Learning from the client's history.

1. Prior financial statements (balance sheet / trial balance / income statement)
   * every line is mapped to the chart: deterministic (statement account by last 4 digits,
     accounting synonyms, name similarity) first, Claude only for the leftovers, and a new
     'historical' account when nothing fits - so the chart reflects how this client actually
     keeps its books (evidence: the line and amount in the prior statements);
   * the balance sheet becomes the opening entry (no Opening Balance Equity guesswork) and is
     tied out to each uploaded statement's opening balance;
   * the income statement is the baseline for trend comparisons.
2. Accounting exports (general-ledger detail)
   * a per-client naive-Bayes classifier learns description -> account from past bookkeeping,
     together with the decisions approved in this product (memory). Exact merchant history
     decides; token-level similarity is only a hint for the AI.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal

from . import merchants
from .coa import CATALOG, RANGES, Chart
from .rules import DELIVERY, ETRANSFER, LOAN_IN, OWN_TRANSFER, OWNER_WORDS, PROCESSORS
from .models import Account
from .money import ZERO, q

MAP_VERSION = "map.v1"
TYPE_OF_SECTION = {"asset": "asset", "liability": "liability", "equity": "equity", "revenue": "revenue",
                   "cogs": "cogs", "expense": "expense", "other_income": "other_income"}
_CATALOG = {c[0]: c for c in CATALOG}

# (sections, pattern, target) - target "role:<role>" or a catalog code. Order matters (specific first).
SYNONYMS: list[tuple[set, str, str]] = [
    ({"asset"}, r"petty cash|cash on hand|cash float|till", "role:cash"),
    ({"asset"}, r"accumulated (depreciation|amortization)", "1510"),
    ({"asset"}, r"receivable", "1100"),
    ({"asset"}, r"inventor|stock on hand", "1200"),
    ({"asset"}, r"prepaid|deposits? paid", "1300"),
    ({"asset"}, r"leasehold", "1550"),
    ({"asset"}, r"furniture|fixtures", "1520"),
    ({"asset"}, r"vehicle|truck", "1530"),
    ({"asset"}, r"computer", "1540"),
    ({"asset"}, r"equipment|machinery", "role:fixed_asset"),
    ({"asset"}, r"transfers? in transit|inter-?account", "role:transfer_clearing"),
    ({"liability"}, r"accounts payable|trade payables|accrued liabilit", "2000"),
    ({"liability"}, r"\bqst\b", "role:qst"),
    ({"liability"}, r"gst|hst|sales tax", "role:sales_tax"),
    ({"liability"}, r"income tax", "role:income_tax"),
    ({"liability"}, r"tips", "2350"),
    ({"liability"}, r"payroll|source deduction|withholding|remittance", "role:payroll_liab"),
    ({"liability"}, r"shareholder|due to (owner|director)|owner'?s? loan", "role:shareholder"),
    ({"liability"}, r"line of credit|\bloc\b", "role:loc"),
    ({"liability"}, r"loan|term debt|note payable|\bbdc\b|mortgage", "role:loan"),
    ({"equity"}, r"share capital|common shares|capital stock", "role:capital"),
    ({"equity"}, r"retained earnings|deficit", "3900"),
    ({"equity"}, r"drawings", "role:drawings"),
    ({"equity"}, r"owner'?s? (capital|equity)|partners'? capital", "role:capital"),
    ({"revenue"}, r"refund|discount|chargeback|returns", "4090"),
    ({"revenue"}, r"delivery", "4050"),
    ({"revenue"}, r"shipping", "4020"),
    ({"other_income"}, r"interest|other income", "4900"),
    ({"cogs"}, r"coffee|beverage", "5010"),
    ({"cogs"}, r"packaging|disposable", "5020"),
    ({"cogs"}, r"subcontract", "5010"),
    ({"cogs"}, r"food|cost of (goods|sales)|purchases|materials", "5000"),
    ({"expense"}, r"employer|benefits|cpp|\bei\b", "6155"),
    ({"expense"}, r"wages|salar|payroll", "6150"),
    ({"expense"}, r"rent|occupancy|lease", "6080"),
    ({"expense"}, r"utilit|hydro|electric|gas\b", "6130"),
    ({"expense"}, r"merchant|processing|card fees", "6020"),
    ({"expense"}, r"delivery (platform|app)|commission", "6220"),
    ({"expense"}, r"bank (service )?charges|bank fees", "6010"),
    ({"expense"}, r"interest", "6030"),
    ({"expense"}, r"insurance", "6040"),
    ({"expense"}, r"meals|entertainment", "6050"),
    ({"expense"}, r"office", "6060"),
    ({"expense"}, r"professional|legal|accounting|bookkeeping", "6070"),
    ({"expense"}, r"repair|maintenance", "6090"),
    ({"expense"}, r"software|subscription|saas", "6100"),
    ({"expense"}, r"telephone|phone|internet|telecom", "6110"),
    ({"expense"}, r"travel", "6120"),
    ({"expense"}, r"vehicle|fuel|auto", "6140"),
    ({"expense"}, r"shipping|postage|courier", "6160"),
    ({"expense"}, r"licen[cs]e|permit|dues|membership", "6170"),
    ({"expense"}, r"small tools|smallwares", "6180"),
    ({"expense"}, r"training|education", "6190"),
    ({"expense"}, r"cleaning|janitorial", "6200"),
    ({"expense"}, r"uniform|workwear", "6210"),
    ({"expense"}, r"depreciation|amortization|\bcca\b", "6900"),
    ({"expense"}, r"advertis|marketing|promotion", "6000"),
]


def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z]+", (s or "").lower()) if len(t) > 2 and t not in {"and", "the", "for"}}


def _name_sim(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def adopt(chart: Chart, code: str, evidence: str, origin: str = "historical") -> str:
    """Bring a standard catalog account into the chart because the client's history (or this period's data) uses it."""
    if code in chart.accounts:
        a = chart.accounts[code]
        if evidence not in a.evidence:
            a.evidence.append(evidence)
        return code
    c = _CATALOG[code]
    chart.accounts[code] = Account(code=code, name=c[1], type=c[2], subtype=c[3], origin=origin,
                                   evidence=[evidence], description=c[5])
    if code == "1500":
        chart.roles["fixed_asset"] = code
    return code


def add_historical(chart: Chart, name: str, typ: str, evidence: str) -> str:
    for a in chart.accounts.values():
        if a.name.lower() == name.lower():
            return a.code
    lo, hi = RANGES.get(typ, RANGES["expense"])
    code = chart._next_free(lo, hi, step=10)
    name = name.strip()[:60]
    chart.accounts[code] = Account(code, name[:1].upper() + name[1:], typ, origin="historical", evidence=[evidence],
                                   description="Carried over from the client's prior financial statements / ledger")
    return code


def _statement_account(run, chart: Chart, name: str, section: str) -> str | None:
    digits = re.findall(r"(\d{4})\b", name)
    for sa in run.accounts.values():
        if sa.last4 and sa.last4 in digits:
            if (sa.kind == "bank" and section == "asset") or (sa.kind == "credit_card" and section == "liability"):
                return sa.gl_code
    if digits and section == "asset" and re.search(r"sav", name, re.I):
        return chart.ensure(f"savings:{digits[-1]}", "Savings account in the prior balance sheet")
    if digits and section == "liability" and re.search(r"visa|master|amex|credit card", name, re.I):
        return chart.ensure(f"cc:{digits[-1]}", "Credit card in the prior balance sheet")
    banks = [sa for sa in run.accounts.values() if sa.kind == "bank"]
    if section == "asset" and len(banks) == 1 and re.search(r"chequing|checking|operating|bank", name, re.I) \
            and not re.search(r"sav", name, re.I):
        return banks[0].gl_code
    for pat, proc in ((r"square", "Square"), (r"stripe", "Stripe"), (r"shopify", "Shopify Payments"),
                      (r"moneris", "Moneris"), (r"uber ?eats", "Uber Eats"), (r"doordash", "DoorDash")):
        if section == "asset" and re.search(pat, name, re.I) and re.search(r"clearing|in transit|receivable|undeposited", name, re.I):
            return chart.ensure(f"clearing:{proc}", "Processor clearing balance in the prior balance sheet")
    return None


def map_name(run, chart: Chart, name: str, section: str, evidence: str) -> tuple[str | None, str, float]:
    """Deterministic mapping of a prior-statement / ledger account name to the chart."""
    code = _statement_account(run, chart, name, section)
    if code:
        return code, "statement", 0.99
    low = name.lower()
    for sections, pat, target in SYNONYMS:
        if section in sections and re.search(pat, low):
            if target.startswith("role:"):
                return chart.ensure(target[5:], evidence, origin="historical"), "synonym", 0.95
            return adopt(chart, target, evidence), "synonym", 0.93
    typ = TYPE_OF_SECTION.get(section)
    best, score = None, 0.0
    for a in chart.accounts.values():
        if a.type != typ:
            continue
        s = _name_sim(name, a.name)
        if s > score:
            best, score = a.code, s
    if best and score >= 0.5:
        return best, "name", round(0.7 + 0.25 * score, 2)
    return None, "", 0.0


def _map_schema(codes: list[str]) -> dict:
    code = {"type": "string", "enum": sorted(set(codes)) + ["NEW"]}
    item = {"type": "object", "additionalProperties": False, "required": ["key", "account_code", "confidence", "reasoning"],
            "properties": {"key": {"type": "string"}, "account_code": code, "confidence": {"type": "number"},
                           "reasoning": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["results"],
            "properties": {"results": {"type": "array", "items": item}}}


MAP_SYSTEM = """You map account names from a client's prior financial statements or ledger export onto the chart of accounts below. Choose the account with the same accounting meaning (not just similar words). Use "NEW" when no account has that meaning; the system then creates the client's own account. confidence: 0.9+ only when the meaning is unambiguous.

CHART OF ACCOUNTS (code | name | type | purpose)
{coa}"""


def _ai_map(llm, run, chart: Chart, leftovers: dict[str, tuple[str, str]]) -> dict[str, tuple[str, float, str]]:
    if not leftovers or llm is None or not llm.enabled:
        return {}
    items = [{"key": k, "name": n, "section": s} for k, (n, s) in leftovers.items()]
    try:
        data, event = llm.json_call(
            stage="coa", action=f"Map {len(items)} historical account name(s)", prompt_version=MAP_VERSION,
            model=llm.classify_model, effort="low", system=MAP_SYSTEM.format(coa=chart.for_prompt()),
            content=[{"type": "text", "text": "Map each account. Return one result per key.\n" + json.dumps(items, indent=1)}],
            schema=_map_schema(list(chart.accounts)), max_tokens=8000)
        run.add_audit(event)
    except Exception as e:  # noqa: BLE001 - unmapped lines become the client's own accounts
        run.audit_note("coa", "AI account mapping failed", str(e))
        return {}
    out = {}
    for r in data.get("results") or []:
        key, code = str(r.get("key")), r.get("account_code")
        if key not in leftovers or code == "NEW" or code not in chart.accounts:
            continue
        sect = leftovers[key][1]
        if chart.type_of(code) != TYPE_OF_SECTION.get(sect):  # code-level check of the AI's choice
            continue
        out[key] = (code, round(min(0.9, float(r.get("confidence") or 0)), 2), r.get("reasoning") or "")
    return out


def _label(st) -> str:
    if st.kind == "income_statement" and st.period_end:
        return f"Income statement, year ended {st.period_end:%b %d, %Y}"
    if st.as_of:
        return f"{'Trial balance' if st.kind == 'trial_balance' else 'Balance sheet'} as at {st.as_of:%b %d, %Y}"
    return st.kind.replace("_", " ").capitalize()


def apply_history(run, chart: Chart, llm) -> dict:
    """Map prior statements and ledger history onto the chart; returns a summary for the UI."""
    summary = {"statements": [], "mapped": 0, "by_ai": 0, "new_accounts": 0, "gl_accounts": 0}
    leftovers: dict[str, tuple[str, str]] = {}
    pending: list[tuple] = []
    for st in run.statements:
        label = _label(st)
        for i, ln in enumerate(st.lines):
            ev = f"{label}: '{ln.name}' {ln.amount:,.2f}"
            code, how, conf = map_name(run, chart, ln.name, ln.section, ev)
            if code:
                ln.account_code, ln.mapped_by, ln.confidence = code, how, conf
            else:
                key = f"{st.id}:{i}"
                leftovers[key] = (ln.name, ln.section)
                pending.append((ln, key, ev))
        summary["statements"].append({"id": st.id, "label": label, "kind": st.kind, "lines": len(st.lines)})
    gl_names: dict[tuple[str, str], str | None] = {}
    for r in run.gl_rows:
        acct = r["account"]
        name = re.sub(r"^\d{3,6}\s*[-:·]?\s*", "", acct).strip() or acct
        dr, cr = Decimal(r["debit"]), Decimal(r["credit"])
        section = _gl_section(name, dr, cr)
        if (acct, section) in gl_names:
            continue
        code, how, conf = map_name(run, chart, name, section, f"Ledger history: '{acct}'")
        gl_names[(acct, section)] = code
        if not code:
            leftovers[f"GL:{acct}|{section}"] = (name, section)
    ai = _ai_map(llm, run, chart, leftovers)
    for ln, key, ev in pending:
        if key in ai:
            code, conf, why = ai[key]
            ln.account_code, ln.mapped_by, ln.confidence = code, "ai", conf
            a = chart.accounts[code]
            if ev not in a.evidence:
                a.evidence.append(ev + f" (mapped by AI: {why})")
            summary["by_ai"] += 1
        else:
            ln.account_code = add_historical(chart, ln.name, TYPE_OF_SECTION.get(ln.section, "expense"), ev)
            ln.mapped_by, ln.confidence = "new", 1.0
            summary["new_accounts"] += 1
    for (acct, section), code in list(gl_names.items()):
        if code is None:
            key = f"GL:{acct}|{section}"
            if key in ai:
                gl_names[(acct, section)] = ai[key][0]
            else:
                name = re.sub(r"^\d{3,6}\s*[-:·]?\s*", "", acct).strip() or acct
                gl_names[(acct, section)] = add_historical(chart, name, TYPE_OF_SECTION.get(section, "expense"),
                                                           f"Ledger history: '{acct}'")
    summary["mapped"] = sum(1 for st in run.statements for ln in st.lines if ln.account_code)
    summary["gl_accounts"] = len(gl_names)
    # historical amounts on accounts (income statement = annual activity; balance sheet = balance)
    for st in run.statements:
        for ln in st.lines:
            a = chart.get(ln.account_code)
            if a is not None:
                a.historical_amount = q((a.historical_amount or ZERO) + ln.amount)
    model = HistoryModel()
    rejected: list[dict] = []
    for r in run.gl_rows:
        name = re.sub(r"^\d{3,6}\s*[-:·]?\s*", "", r["account"]).strip() or r["account"]
        dr, cr = Decimal(r["debit"]), Decimal(r["credit"])
        code = gl_names.get((r["account"], _gl_section(name, dr, cr)))
        a = chart.get(code) if code else None
        if a is None or a.subtype in {"bank", "credit_card"}:
            continue
        desc = (r.get("description") or "").upper()
        if a.type in {"revenue", "other_income"} and (any(p.search(desc) for p, _ in PROCESSORS + DELIVERY)
                                                      or LOAN_IN.search(desc) or OWN_TRANSFER.search(desc) or OWNER_WORDS.search(desc)):
            rejected.append(r)  # past bookkeeping that broke policy (e.g. net payouts booked as sales) is not learned
            continue
        model.add(r.get("description") or "", code, "out" if dr > 0 else "in", r["date"], location=r.get("location") or "")
    run.history_model = model
    summary["classifier"] = model.describe(chart)
    summary["rejected_by_policy"] = [{"date": r["date"], "account": r["account"], "description": r["description"],
                                      "amount": r["credit"] if r["credit"] != "0" else r["debit"]} for r in rejected]
    run.history = summary
    if run.statements or run.gl_rows:
        run.audit_note("coa", "History applied",
                       f"{summary['mapped']} statement line(s) mapped ({summary['by_ai']} by AI, {summary['new_accounts']} new "
                       f"client accounts); {model.n} ledger row(s) learned", actor="history")
    return summary


def _gl_section(name: str, dr: Decimal, cr: Decimal) -> str:
    low = name.lower()
    for pat, sec in ((r"refund|discount", "revenue"), (r"sales|revenue|income(?! tax)", "revenue"),
                     (r"cost of|purchases|food|coffee|beverage|packaging|materials|subcontract", "cogs"),
                     (r"payable|loan|due to|hst|gst|tax|line of credit|visa|mastercard|deferred", "liability"),
                     (r"capital|retained|drawings|equity", "equity"),
                     (r"chequing|checking|savings|cash|bank|receivable|inventory|prepaid|equipment|clearing", "asset")):
        if re.search(pat, low):
            return sec
    return "expense" if dr > 0 else "revenue"


# ---------------------------------------------------------------- classifier
class HistoryModel:
    """Naive Bayes over description tokens + exact merchant votes, trained on the client's own history."""

    def __init__(self):
        self.tok: dict[str, Counter] = defaultdict(Counter)
        self.cls: Counter = Counter()
        self.merchant: dict[tuple[str, str], Counter] = defaultdict(Counter)
        self.places: dict[tuple[str, str], Counter] = defaultdict(Counter)
        self.vocab: set[str] = set()
        self.n = 0
        self.dates: list[str] = []

    @staticmethod
    def features(description: str) -> list[str]:
        key = merchants.normalize(description)[1]
        words = [w for w in re.split(r"[^A-Z]+", key) if len(w) > 1]
        return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]

    def add(self, description: str, code: str, direction: str, when: str = "", weight: int = 1, location: str = "") -> None:
        feats = self.features(description)
        if not feats:
            return
        self.places[(merchants.normalize(description)[1], direction)][location.strip()] += weight
        for f in feats:
            self.tok[code][f] += weight
            self.vocab.add(f)
        self.cls[code] += weight
        self.merchant[(merchants.normalize(description)[1], direction)][code] += weight
        self.n += weight
        if when:
            self.dates.append(when)

    def add_memory(self, entries: list[dict]) -> None:
        for e in entries:
            self.add(e.get("example") or e.get("merchant_key") or "", e["account_code"], e.get("direction", "out"),
                     weight=max(1, int(e.get("count", 1))))

    def predict(self, description: str, direction: str) -> dict | None:
        if not self.n:
            return None
        key = merchants.normalize(description)[1]
        votes = self.merchant.get((key, direction))
        if votes:
            code, cnt = votes.most_common(1)[0]
            total = sum(votes.values())
            share = cnt / total
            conf = round(min(0.95, 0.72 + 0.06 * cnt) * share, 2)
            if ETRANSFER.search(description.upper()):  # payments to people: history is a strong hint, never final
                conf = min(conf, 0.84)
            return {"code": code, "confidence": conf, "support": cnt, "total": total, "how": "exact",
                    "final": share >= 0.8 and cnt >= 2 and conf >= 0.85}
        feats = [f for f in self.features(description) if f in self.vocab]
        if not feats:
            return None
        V = len(self.vocab)
        logp = {}
        for c, n_c in self.cls.items():
            tot = sum(self.tok[c].values())
            lp = math.log(n_c / self.n)
            for f in feats:
                lp += math.log((self.tok[c][f] + 1) / (tot + V))
            logp[c] = lp
        m = max(logp.values())
        z = sum(math.exp(v - m) for v in logp.values())
        code = max(logp, key=logp.get)
        post = math.exp(logp[code] - m) / z
        return {"code": code, "confidence": round(min(0.8, post * 0.85), 2), "support": self.cls[code],
                "total": self.n, "how": "similar", "final": False, "posterior": round(post, 3), "tokens": feats[:6]}

    def location(self, description: str, direction: str) -> tuple[str, int, int] | None:
        """The location this merchant was booked to in the past, when the history is consistent (≥80%, ≥2 rows)."""
        votes = self.places.get((merchants.normalize(description)[1], direction))
        if not votes:
            return None
        loc, cnt = votes.most_common(1)[0]
        total = sum(votes.values())
        return (loc, cnt, total) if loc and cnt >= 2 and cnt / total >= 0.8 else None

    def describe(self, chart: Chart) -> dict:
        top = [{"code": c, "name": chart.name(c), "rows": n} for c, n in self.cls.most_common(8)]
        span = [min(self.dates), max(self.dates)] if self.dates else None
        located = sum(1 for v in self.places.values() if any(k for k in v))
        return {"rows": self.n, "merchants": len(self.merchant), "accounts": len(self.cls), "top_accounts": top,
                "period": span, "merchants_with_location": located}
