"""Sol - the AI financial analyst, constrained to verified facts.

    analytics.py (code)  ->  facts with ids, values, evidence
    Claude (sol.v1)      ->  structured narrative; every item must cite fact ids (enum-constrained)
    validate() (code)    ->  every number in every sentence must appear in the facts it cites;
                             failing items are removed and listed, never shown as advice
    template()           ->  the same structure written by rules when AI is off, over budget or fails

Ask Sol answers one question the same way: cite facts or transactions, numbers checked, or say
what data is missing.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal

from .llm import ClaudeClient

SOL_VERSION = "sol.v1"
ASK_VERSION = "ask.v1"
SECTIONS = [("performance", "Performance"), ("trends", "Trends"), ("profitability", "Profitability"),
            ("cash_flow", "Cash flow"), ("costs_margins", "Costs & margins"), ("anomalies", "Unusual activity"),
            ("risks", "Risks"), ("close_readiness", "Close readiness")]

SYSTEM = """You are Sol, the financial analyst inside an AI bookkeeping product for small businesses. You explain the period to the business owner in plain language and recommend what to do next.

You receive FACTS computed by code from reconciled books and the uploaded source documents. Each fact has an id, a display value, how it was computed (basis), a status (verified / estimated / incomplete) and a caveat. The facts are the ONLY numbers you may use.

Rules - code checks them and removes any item that breaks one before the owner sees it:
1. Every number you write must appear in the display, label or basis of a fact cited in that item's fact_ids. Copy numbers as displayed (rounding a figure to whole dollars or whole percent is fine). Do not calculate new numbers: no sums, differences, ratios or projections of your own.
2. Every section, recommendation, risk, statement explanation and limitation cites at least one fact id that supports it.
3. Respect status and caveats: call estimated figures estimates, never present an incomplete figure as final, and repeat a caveat when the conclusion depends on it.
4. Recommendations are actions for the owner or bookkeeper. Never suggest that you will post entries, file returns or move money. Tie each recommendation to the facts that motivate it and state the expected effect in words.
5. When the facts cannot support a conclusion, say what data is missing (limitations, questions_for_owner) instead of guessing. Use no industry benchmarks, outside statistics or assumptions about the business beyond the profile.
6. Plain language for a busy owner: short sentences; explain an accounting term in a few words the first time you use it. Address the owner as "you".
7. Write a section only when there are facts for it; skip the others."""


def _fact_ids(facts: list[dict]) -> list[str]:
    return [f["id"] for f in facts]


def schema(fact_ids: list[str]) -> dict:
    ids = {"type": "array", "items": {"type": "string", "enum": sorted(fact_ids)}}

    def obj(props):
        return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}
    s = {"type": "string"}
    return obj({
        "headline": s,
        "summary": s,
        "sections": {"type": "array", "items": obj({"key": {"type": "string", "enum": [k for k, _ in SECTIONS]},
                                                     "body": s, "fact_ids": ids})},
        "recommendations": {"type": "array", "items": obj({
            "title": s, "detail": s, "impact": {"type": "string", "enum": ["high", "medium", "low"]},
            "effort": {"type": "string", "enum": ["quick", "moderate", "involved"]}, "fact_ids": ids})},
        "risks": {"type": "array", "items": obj({"title": s, "detail": s,
                                                 "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                                                 "fact_ids": ids})},
        "statement_explanations": {"type": "array", "items": obj({
            "statement": {"type": "string", "enum": ["income_statement", "balance_sheet", "cash_flow"]},
            "explanation": s, "fact_ids": ids})},
        "limitations": {"type": "array", "items": obj({"text": s, "fact_ids": ids})},
        "questions_for_owner": {"type": "array", "items": s},
    })


def facts_hash(analysis: dict) -> str:
    raw = json.dumps([(f["id"], f["display"]) for f in analysis.get("facts", [])], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _facts_for_prompt(facts: list[dict]) -> list[dict]:
    return [{k: f[k] for k in ("id", "group", "label", "display", "basis", "status", "caveat") if f.get(k) not in (None, "")}
            for f in facts]


def _profile(run) -> str:
    p = run.profile
    return "\n".join([
        f"Business: {p.get('business_name') or 'not given'}",
        f"Industry: {run.chart.label if run.chart else 'unknown'}",
        f"Legal structure: {p.get('legal_structure', 'corporation')}; jurisdiction {p.get('country', 'CA')}-{p.get('province', 'ON')}",
        f"Locations: {', '.join(run.locations) if run.locations else 'one'}",
    ])


# ---------------------------------------------------------------- validation
NUM = re.compile(r"(?<![A-Za-z0-9])[-−+]?\$?\d[\d,]*(?:\.\d+)?\s?%?")
DATE_WORDS = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b|\b(?:19|20)\d{2}\b|\b\d{4}-\d{2}-\d{2}\b")
ID_WORDS = re.compile(r"\b(?:FY|Q|T|R|JE-|F|D|P|INV-|SQ|NFS-|R0+)\d[\w-]*\b|\b\d{4}\b(?=\s+[A-Z][a-z])|••\d{4}|\b(?:RT|RP|RC)\d+")


def _numbers(text: str) -> list[tuple[str, float, bool, bool]]:
    """(raw, value, has_decimals, is_pct_or_money) for each number in the text, ignoring dates and ids."""
    clean = ID_WORDS.sub(" ", DATE_WORDS.sub(" ", text or ""))
    out = []
    for m in NUM.finditer(clean):
        raw = m.group(0).strip()
        digits = raw.replace("$", "").replace(",", "").replace("%", "").replace("−", "-").replace("+", "").strip()
        try:
            v = abs(float(digits))
        except ValueError:
            continue
        out.append((raw, v, "." in digits, "%" in raw or "$" in raw))
    return out


def _allowed(facts_by_id: dict, ids: list[str], extra: list[float] = ()) -> list[float]:
    vals = list(extra)
    for fid in ids:
        f = facts_by_id.get(fid)
        if not f:
            continue
        if isinstance(f.get("value"), (int, float)):
            vals.append(abs(float(f["value"])))
        for field in ("display", "label", "basis", "caveat"):
            vals.extend(v for _, v, _, _ in _numbers(str(f.get(field) or "")))
    return vals


def supported(text: str, allowed: list[float]) -> list[str]:
    """Numbers in `text` that are not supported by `allowed` (empty list = fully supported)."""
    bad = []
    for raw, v, has_dec, marked in _numbers(text):
        if not marked and not has_dec and v <= 31:  # small counts / days: "two", "3 items", "30 days"
            if any(abs(v - a) < 0.5 for a in allowed) or v <= 12:
                continue
        ok = any(abs(v - a) <= max(0.006, abs(a) * 0.0005) for a in allowed)
        if not ok and not has_dec:  # rounded to whole dollars / percent
            ok = any(abs(v - a) < 1.0 for a in allowed if a >= 1)
        if not ok:
            bad.append(raw)
    return bad


def validate(narr: dict, facts: list[dict]) -> tuple[dict, dict]:
    """Remove items that cite nothing or use unsupported numbers; return (clean, report)."""
    by_id = {f["id"]: f for f in facts}
    report = {"checked": 0, "passed": 0, "rejected": []}
    out = {"headline": narr.get("headline", ""), "summary": narr.get("summary", ""), "questions_for_owner": []}
    all_ids = list(by_id)

    def check(kind, item, text_fields):
        report["checked"] += 1
        ids = [i for i in item.get("fact_ids") or [] if i in by_id]
        if not ids:
            report["rejected"].append({"where": kind, "title": item.get("title") or item.get("key") or item.get("statement") or "",
                                       "reason": "cites no fact"})
            return False
        text = " ".join(str(item.get(f) or "") for f in text_fields)
        bad = supported(text, _allowed(by_id, ids))
        if bad:
            report["rejected"].append({"where": kind, "title": item.get("title") or item.get("key") or item.get("statement") or "",
                                       "reason": "numbers not in the cited facts: " + ", ".join(bad[:5])})
            return False
        item["fact_ids"] = ids
        report["passed"] += 1
        return True

    # headline / summary may draw on any fact (they introduce the cited sections)
    for field in ("headline", "summary"):
        report["checked"] += 1
        bad = supported(out[field], _allowed(by_id, all_ids))
        if bad:
            report["rejected"].append({"where": field, "title": field, "reason": "unsupported numbers: " + ", ".join(bad[:5])})
            out[field] = ""
        else:
            report["passed"] += 1
    titles = dict(SECTIONS)
    out["sections"] = [dict(s, title=titles.get(s["key"], s["key"])) for s in narr.get("sections") or []
                       if check("section", s, ["body"])]
    out["recommendations"] = [r for r in narr.get("recommendations") or [] if check("recommendation", r, ["title", "detail"])]
    out["risks"] = [r for r in narr.get("risks") or [] if check("risk", r, ["title", "detail"])]
    out["statement_explanations"] = [e for e in narr.get("statement_explanations") or []
                                     if check("statement explanation", e, ["explanation"])]
    out["limitations"] = [lm for lm in narr.get("limitations") or [] if check("limitation", lm, ["text"])]
    for q_ in narr.get("questions_for_owner") or []:
        report["checked"] += 1
        bad = supported(q_, _allowed(by_id, all_ids))
        if bad:
            report["rejected"].append({"where": "question", "title": q_[:60], "reason": "unsupported numbers: " + ", ".join(bad[:5])})
        else:
            report["passed"] += 1
            out["questions_for_owner"].append(q_)
    return out, report


# ---------------------------------------------------------------- generation
def analyze(run, llm: ClaudeClient | None) -> dict:
    analysis = run.analytics
    facts = analysis.get("facts", [])
    base = {"version": SOL_VERSION, "facts_hash": facts_hash(analysis), "stale": False, "period": analysis.get("period")}
    if not facts:
        return {**base, "source": "none", "narrative": None, "validation": None}
    if llm is not None and llm.enabled:
        try:
            content = [{"type": "text", "text": "Analyze this period for the owner. FACTS (JSON):\n"
                        + json.dumps({"period": analysis["period"], "facts": _facts_for_prompt(facts),
                                      "open_findings": [f"{f.severity}: {f.title}" for f in run.findings[:25]]}, indent=1)}]
            data, event = llm.json_call(
                stage="analysis", action=f"Sol analysis over {len(facts)} facts", prompt_version=SOL_VERSION,
                model=llm.analysis_model, effort=llm.analysis_effort, system=SYSTEM + "\n\nBUSINESS PROFILE\n" + _profile(run),
                content=content, schema=schema(_fact_ids(facts)), max_tokens=16000)
            run.add_audit(event)
            clean, report = validate(data, facts)
            run.audit_note("analysis", "Sol output validated",
                           f"{report['passed']}/{report['checked']} items passed; {len(report['rejected'])} removed", actor="validator")
            if clean.get("sections") or clean.get("recommendations"):
                return {**base, "source": "ai", "model": event.model, "cost_usd": event.cost_usd,
                        "narrative": clean, "validation": report}
            run.audit_note("analysis", "Sol output rejected", "Nothing survived validation - using the rules-based analysis")
        except Exception as e:  # noqa: BLE001 - the rules-based analysis is always available
            run.audit_note("analysis", "Sol AI analysis unavailable", str(e))
    narr = template(run, facts)
    clean, report = validate(narr, facts)
    return {**base, "source": "rules", "narrative": clean, "validation": report,
            "note": "Written by rules from the same facts (AI off, over budget or unavailable)." if not (llm and llm.enabled)
            else "Written by rules from the same facts (the AI analysis was unavailable)."}


def template(run, facts: list[dict]) -> dict:
    """Deterministic narrative from the facts (used without AI, and as the safety net)."""
    f = {x["id"]: x for x in facts}

    def d(fid):
        return f[fid]["display"] if fid in f else None

    def has(*ids):
        return all(i in f for i in ids)
    period = run.analytics.get("period", {}).get("label", "the period")
    sections, recs, risks, expl, lims, qs = [], [], [], [], [], []
    net = f.get("pnl.net_income")
    headline = (f"{period}: {'a net loss' if net['value'] < 0 else 'net income'} of {d('pnl.net_income').lstrip('-')} "
                f"on revenue of {d('pnl.revenue')}") if net and has("pnl.revenue") else f"{period}: analysis of the uploaded books"
    summary = ""
    if has("pnl.revenue", "pnl.gross_margin", "pnl.opex"):
        summary = (f"Revenue was {d('pnl.revenue')} with a gross margin of {d('pnl.gross_margin')}; operating expenses "
                   f"were {d('pnl.opex')}.")
    if has("pnl.revenue", "pnl.net_income"):
        body = f"Revenue was {d('pnl.revenue')} and the result was {d('pnl.net_income')}."
        if f["pnl.revenue"]["caveat"]:
            body += f" Revenue {f['pnl.revenue']['caveat'][0].lower() + f['pnl.revenue']['caveat'][1:]}."
        sections.append({"key": "performance", "body": body, "fact_ids": ["pnl.revenue", "pnl.net_income"]})
    if has("trend.revenue_vs_py", "py.revenue_month"):
        up = f["trend.revenue_vs_py"]["value"] >= 0
        sections.append({"key": "trends", "body": f"Revenue was {d('trend.revenue_vs_py').lstrip('+-')} {'above' if up else 'below'} "
                         f"the prior-year monthly average of {d('py.revenue_month')}. This is an estimate - "
                         f"{f['py.revenue_month']['caveat']}.",
                         "fact_ids": ["trend.revenue_vs_py", "py.revenue_month"]})
    if has("pnl.gross_margin", "cost.cogs_pct"):
        body = f"Gross margin was {d('pnl.gross_margin')}; cost of goods sold took {d('cost.cogs_pct')} of revenue."
        ids = ["pnl.gross_margin", "cost.cogs_pct"]
        if has("py.cogs_pct"):
            body += f" Last year it was {d('py.cogs_pct')}."
            ids.append("py.cogs_pct")
        sections.append({"key": "profitability", "body": body, "fact_ids": ids})
    if has("cash.opening", "cash.closing", "cash.operating"):
        body = (f"Bank cash went from {d('cash.opening')} to {d('cash.closing')}. Operating cash flow was "
                f"{d('cash.operating')}.")
        ids = ["cash.opening", "cash.closing", "cash.operating"]
        if has("cash.days_on_hand"):
            body += f" At the current pace that covers about {d('cash.days_on_hand')} of operating payments (an estimate)."
            ids.append("cash.days_on_hand")
        sections.append({"key": "cash_flow", "body": body, "fact_ids": ids})
    if has("cost.labour_pct"):
        body = f"Labour was {d('cost.labour_pct')} of revenue"
        ids = ["cost.labour_pct"]
        if has("cost.prime_pct"):
            body += f" and prime cost (food, drink and labour) {d('cost.prime_pct')}"
            ids.append("cost.prime_pct")
        body += f". {f['cost.labour_pct']['caveat']}." if f["cost.labour_pct"]["caveat"] else "."
        if has("cost.fee_rate"):
            body += f" Card processing cost {d('cost.fee_rate')} of card receipts."
            ids.append("cost.fee_rate")
        sections.append({"key": "costs_margins", "body": body, "fact_ids": ids})
    anoms = [x for x in facts if x["group"] == "anomalies"]
    if anoms:
        sections.append({"key": "anomalies", "body": " ".join(f"{a['label']}: {a['display']}." for a in anoms[:4]),
                         "fact_ids": [a["id"] for a in anoms[:4]]})
    if has("close.score", "close.open_items"):
        sections.append({"key": "close_readiness", "body": f"The close is {d('close.score')} ready with "
                         f"{d('close.open_items')} checklist item(s) open: {f['close.open_items']['basis']}.",
                         "fact_ids": ["close.score", "close.open_items"]})
    # recommendations
    for a in anoms:
        if a["id"].startswith("anom.dup."):
            recs.append({"title": "Check the possible duplicate charge", "detail": f"{a['label']} ({a['display']}). "
                         "Ask the supplier for a refund if it was charged twice.", "impact": "high", "effort": "quick",
                         "fact_ids": [a["id"]]})
    for x in facts:
        if x["id"].startswith("lim.report."):
            recs.append({"title": "Upload the missing payout report", "detail": f"{x['display']}. With it, sales, fees "
                         "and commissions are recognized and the clearing account returns to zero.", "impact": "high",
                         "effort": "quick", "fact_ids": [x["id"]]})
    if has("risk.review_queue"):
        recs.append({"title": "Clear the review queue", "detail": f"{d('risk.review_queue')} transactions need a decision "
                     "before the month can close; approved decisions are remembered next month.", "impact": "medium",
                     "effort": "moderate", "fact_ids": ["risk.review_queue"]})
    if has("bs.sales_tax"):
        recs.append({"title": "Set aside the GST/HST", "detail": f"{d('bs.sales_tax')} is owed for the period. Keeping it "
                     "separate avoids a cash squeeze when the return is due.", "impact": "medium", "effort": "quick",
                     "fact_ids": ["bs.sales_tax"]})
    if has("bs.ar"):
        recs.append({"title": "Follow up the open invoice", "detail": f"Customers owe {d('bs.ar')}.", "impact": "low",
                     "effort": "quick", "fact_ids": ["bs.ar"]})
    # risks
    for x in facts:
        if x["group"] == "risks" or (x["group"] == "cash" and x.get("severity")):
            risks.append({"title": x["label"], "detail": f"{x['label']}: {x['display']}." + (f" {x['caveat']}." if x["caveat"] else ""),
                          "severity": x.get("severity") or "medium", "fact_ids": [x["id"]]})
    # statements in plain language
    if has("pnl.revenue", "pnl.net_income"):
        expl.append({"statement": "income_statement", "explanation": f"The income statement shows what you earned "
                     f"({d('pnl.revenue')}) minus what it cost to earn it; what is left is {d('pnl.net_income')}.",
                     "fact_ids": ["pnl.revenue", "pnl.net_income"]})
    if has("cash.net_change", "cash.operating"):
        expl.append({"statement": "cash_flow", "explanation": f"Cash flow shows money actually moving through the bank. "
                     f"Profit and cash differ because of timing (tax collected, payouts in transit, loan principal): "
                     f"bank cash changed by {d('cash.net_change')}.", "fact_ids": ["cash.net_change", "cash.operating"]})
    bs_ids = [x["id"] for x in facts if x["group"] == "balance"][:3]
    if bs_ids:
        expl.append({"statement": "balance_sheet", "explanation": "The balance sheet lists what the business owns and "
                     "owes on the last day: " + "; ".join(f"{f[i]['label'].lower()} {f[i]['display']}" for i in bs_ids) + ".",
                     "fact_ids": bs_ids})
    for x in facts:
        if x["group"] == "limitations":
            lims.append({"text": x["display"], "fact_ids": [x["id"]]})
    if any(x["id"].startswith("anom.large.") for x in facts):
        qs.append("Is the large first-time purchase a long-lived asset (equipment) or a repair?")
    if any(x["id"] == "lim.payroll" for x in facts):
        qs.append("Can you share the payroll register so gross wages and employer costs are exact?")
    return {"headline": headline, "summary": summary, "sections": sections, "recommendations": recs, "risks": risks,
            "statement_explanations": expl, "limitations": lims, "questions_for_owner": qs}


# ---------------------------------------------------------------- Ask Sol
ASK_SYSTEM = """You are Sol, answering one question from a small-business owner about their books for the period below.

Use ONLY the FACTS and TRANSACTIONS provided. Cite the fact ids and transaction ids your answer relies on. Every number in your answer must appear in a cited fact or a cited transaction; do not calculate new totals. If the data cannot answer the question, set cannot_answer=true and list in missing_data what would be needed. Never offer to post entries, file returns or move money. Answer in at most 5 plain-language sentences."""


def ask_schema(fact_ids: list[str], txn_ids: list[str]) -> dict:
    s = {"type": "string"}
    return {"type": "object", "additionalProperties": False,
            "required": ["answer", "fact_ids", "txn_ids", "cannot_answer", "missing_data", "follow_ups"],
            "properties": {"answer": s,
                           "fact_ids": {"type": "array", "items": {"type": "string", "enum": sorted(fact_ids) or ["none"]}},
                           "txn_ids": {"type": "array", "items": {"type": "string", "enum": sorted(txn_ids) or ["none"]}},
                           "cannot_answer": {"type": "boolean"},
                           "missing_data": {"type": "array", "items": s},
                           "follow_ups": {"type": "array", "items": s}}}


def _txn_rows(run) -> list[dict]:
    rows = []
    for t in run.txns:
        if t.status != "active" or not t.decision:
            continue
        rows.append({"id": t.id, "date": t.date.isoformat(), "description": t.description, "amount": f"{t.amount:.2f}",
                     "direction": t.direction, "account": f"{t.decision.account_code} {run.chart.name(t.decision.account_code)}",
                     "needs_review": t.decision.needs_review})
    return rows[:500]


def ask(run, llm: ClaudeClient | None, question: str) -> dict:
    question = (question or "").strip()[:500]
    facts = run.analytics.get("facts", [])
    by_id = {f["id"]: f for f in facts}
    txns = _txn_rows(run)
    tx_by_id = {t["id"]: t for t in txns}
    if llm is not None and llm.enabled:
        try:
            system = (ASK_SYSTEM + "\n\nBUSINESS PROFILE\n" + _profile(run) + "\n\nPERIOD\n" + json.dumps(run.analytics.get("period"))
                      + "\n\nFACTS\n" + json.dumps(_facts_for_prompt(facts), indent=0)
                      + "\n\nTRANSACTIONS\n" + json.dumps(txns, indent=0))
            data, event = llm.json_call(stage="ask", action="Ask Sol", prompt_version=ASK_VERSION, model=llm.analysis_model,
                                        effort="low", system=system, content=[{"type": "text", "text": question}],
                                        schema=ask_schema(list(by_id), list(tx_by_id)), max_tokens=4000)
            run.add_audit(event)
            fids = [i for i in data.get("fact_ids") or [] if i in by_id]
            tids = [i for i in data.get("txn_ids") or [] if i in tx_by_id]
            extra = [float(Decimal(tx_by_id[t]["amount"])) for t in tids]
            bad = supported(data.get("answer", ""), _allowed(by_id, fids, extra))
            if not data.get("cannot_answer") and not (fids or tids):
                bad = bad or ["(no citation)"]
            result = {"question": question, "source": "ai", "model": event.model, "cost_usd": event.cost_usd,
                      "answer": data.get("answer", ""), "fact_ids": fids, "txn_ids": tids,
                      "cannot_answer": bool(data.get("cannot_answer")), "missing_data": data.get("missing_data") or [],
                      "follow_ups": (data.get("follow_ups") or [])[:3], "validated": not bad, "unsupported": bad}
            if bad:
                result["answer"] = ("I drafted an answer but could not verify every figure in it against your books, so "
                                    "I am not showing it. The cited figures below are verified.")
            return result
        except Exception as e:  # noqa: BLE001
            run.audit_note("ask", "Ask Sol AI unavailable", str(e))
    return _ask_rules(question, facts, txns)


_STOP = {"what", "was", "were", "the", "how", "much", "did", "our", "for", "and", "this", "that", "with", "are", "is",
         "my", "we", "on", "in", "of", "to", "a", "an", "do", "does", "month", "period", "why", "can", "you", "me", "show"}


def _ask_rules(question: str, facts: list[dict], txns: list[dict]) -> dict:
    words = {w for w in re.split(r"[^a-z]+", question.lower()) if len(w) > 2 and w not in _STOP}
    syn = {"profit": {"net", "income", "margin"}, "sales": {"revenue"}, "spend": {"expenses", "expense", "cost"},
           "cash": {"cash", "bank"}, "wages": {"labour", "wages"}, "staff": {"labour", "wages"}, "tax": {"gst", "hst", "tax"},
           "fees": {"fee", "processing", "fees"}, "rent": {"rent", "occupancy"}, "owe": {"owed", "payable"}}
    for w in list(words):
        words |= syn.get(w, set())
    scored = []
    for f in facts:
        hay = set(re.split(r"[^a-z]+", (f["label"] + " " + f["basis"]).lower()))
        s = len(words & hay)
        if s:
            scored.append((s, f))
    scored.sort(key=lambda x: (-x[0], x[1]["group"] == "accounts"))
    hits = [f for _, f in scored[:4]]
    tx_hits = [t for t in txns if words & set(re.split(r"[^a-z]+", t["description"].lower()))][:5]
    if not hits and not tx_hits:
        return {"question": question, "source": "rules", "answer": "I could not find figures in these books that match the "
                "question. Try asking about revenue, costs, cash, tax, a supplier or an account name.", "fact_ids": [],
                "txn_ids": [], "cannot_answer": True, "missing_data": [], "follow_ups": [], "validated": True, "unsupported": []}
    parts = [f"{f['label']}: {f['display']}" for f in hits] + \
            [f"{t['date']} {t['description']} {t['amount']} ({t['account']})" for t in tx_hits]
    return {"question": question, "source": "rules", "answer": "Matching verified figures: " + "; ".join(parts) + ".",
            "fact_ids": [f["id"] for f in hits], "txn_ids": [t["id"] for t in tx_hits], "cannot_answer": False,
            "missing_data": [], "follow_ups": [], "validated": True, "unsupported": [],
            "note": "AI is off: this is a keyword lookup over the verified facts, not a written answer."}
