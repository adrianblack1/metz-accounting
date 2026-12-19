"""Controlled supplier research for merchants the system cannot identify.

Controls (all enforced in code):
  * only items still uncertain after memory, history, rules and the AI (review needed, or suspense),
  * only merchants - never person-to-person transfers, owner money, payroll or tax payments,
  * only above a materiality floor, at most N merchants and M searches each per run,
  * only the merchant name and country leave the system (no amounts, dates, client name or ids),
  * results cached per client, audited with their search fee, and they never decide on their own:
    the item is re-classified with the research as extra evidence and still passes the guardrails.
"""
from __future__ import annotations

import os
import re
import threading
from decimal import Decimal

from . import merchants
from .rules import DELIVERY, ETRANSFER, OWNER_WORDS, PAYROLL, PROCESSORS, GOV_ANY

RESEARCH_VERSION = "research.v1"
SKIP_NATURES = {"internal_transfer", "credit_card_payment", "loan_proceeds", "loan_payment", "owner_contribution",
                "tax_remittance", "processor_settlement", "payroll"}
SYSTEM = """You identify what kind of business a merchant is, for a bookkeeper. You receive only the merchant name as printed on a bank or card statement and the country.
Search the web, then answer in at most three short sentences: what the business sells or does, and which bookkeeping category a small-business purchase from it usually belongs to.
If you cannot identify the specific business with confidence, start the answer with "Not identified" and say why. Never guess. Never include information about private individuals."""
BLOCKED = ["facebook.com", "instagram.com", "tiktok.com", "x.com", "twitter.com", "linkedin.com"]

_cache: dict[tuple[str, str], dict] = {}
_lock = threading.Lock()


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name) or default))
    except ValueError:
        return default


def enabled(profile: dict) -> bool:
    return os.getenv("METZ_SUPPLIER_RESEARCH", "1") != "0" and profile.get("supplier_research", True) is not False


def candidates(run, chart) -> list[dict]:
    """Merchants worth researching, largest first."""
    floor = Decimal(str(_env_int("METZ_RESEARCH_MIN_AMOUNT", 50)))
    limit = _env_int("METZ_RESEARCH_MAX_MERCHANTS", 4)
    sus = chart.roles.get("suspense")
    groups: dict[str, dict] = {}
    for t in run.txns:
        d = t.decision
        if t.status != "active" or d is None or t.receipt_id or d.method in {"human", "memory", "transfer-match", "history"}:
            continue
        if not (d.account_code == sus or (d.needs_review and d.confidence < 0.8)):
            continue
        if d.nature in SKIP_NATURES or t.amount < floor:
            continue
        up = t.description.upper()
        if ETRANSFER.search(up) or OWNER_WORDS.search(up) or PAYROLL.search(up) or GOV_ANY.search(up) \
                or any(p.search(up) for p, _ in PROCESSORS + DELIVERY) or merchants.lookup(t.description):
            continue
        name = merchants.normalize(t.description)[0]
        if len(re.sub(r"[^A-Za-z]", "", name)) < 4:
            continue
        g = groups.setdefault(t.merchant_key, {"merchant_key": t.merchant_key, "name": name, "txn_ids": [], "amount": Decimal(0)})
        g["txn_ids"].append(t.id)
        g["amount"] += t.amount
    return sorted(groups.values(), key=lambda g: -g["amount"])[:limit]


def research(llm, run, cands: list[dict]) -> list[dict]:
    country = {"CA": "Canada", "US": "United States"}.get(run.profile.get("country", "CA"), "Canada")
    uses = _env_int("METZ_RESEARCH_MAX_SEARCHES", 3) or 1
    out = []
    for c in cands:
        key = (run.tenant_id, c["merchant_key"])
        with _lock:
            hit = _cache.get(key)
        if hit:
            out.append({**hit, "txn_ids": c["txn_ids"], "cached": True})
            continue
        try:
            text, sources, searches, event = llm.research_call(
                stage="categorize", action=f"Supplier research: {c['name']}", prompt_version=RESEARCH_VERSION,
                model=llm.classify_model, system=SYSTEM, max_uses=uses, blocked_domains=BLOCKED,
                question=f"Merchant name on the statement: {c['name']}\nCountry: {country}")
            run.add_audit(event)
        except Exception as e:  # noqa: BLE001 - research is optional evidence; failures change nothing
            run.audit_note("categorize", f"Supplier research failed: {c['name']}", str(e))
            continue
        identified = bool(text) and not text.lower().startswith("not identified")
        res = {"merchant": c["name"], "merchant_key": c["merchant_key"], "summary": text[:600] or "No answer",
               "sources": sources, "searches": searches, "identified": identified, "cost_usd": event.cost_usd,
               "sent": f"'{c['name']}', {country}"}
        with _lock:
            _cache[key] = res
        out.append({**res, "txn_ids": c["txn_ids"], "cached": False})
    return out
