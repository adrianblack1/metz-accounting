"""Hybrid categorization.

Order of authority for every bank/card line:
  1. transfer-match  - both sides of an internal transfer were uploaded (deterministic)
  2. AR match        - a deposit that pays an uploaded sales invoice clears the receivable
  3. memory          - the client previously approved this merchant -> account (no AI cost)
  4. rules           - deterministic accounting rules + merchant knowledge base
  5. history         - the client's own ledger history (accounting export), exact merchant only
  6. AI              - only for what is left, batched, constrained to the chart's account codes
  7. research        - controlled web research on still-unknown merchants, then re-classified
  8. guardrails      - code re-checks every proposal (AI *and* rules) and can veto it
  9. calibration     - transparent confidence factors; below threshold -> human review
Receipts/invoices are classified line-by-line so one card charge can be split across
accounts (and personal items separated, without claiming their sales tax).
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from . import merchants, prompts, research
from .coa import Chart
from .history import HistoryModel, adopt
from .llm import ClaudeClient, LLMError
from .models import Check, Decision, Factor, Receipt, TrailStep, Txn
from .rules import (CARD_PAYMENT_IN, CARD_PAYMENT_OUT, LOAN_IN, OWN_TRANSFER, OWNER_WORDS, PROCESSORS, DELIVERY,
                    RULES_VERSION, RuleContext, RuleHit, apply_rules)

REVIEW_BELOW = 0.80
MATERIAL = Decimal("5000")
BATCH_SIZE = 25
BS_NATURES = {"internal_transfer", "credit_card_payment", "loan_proceeds", "loan_payment", "owner_contribution",
              "tax_remittance", "processor_settlement", "ar_collection"}
NATURE_BY_TYPE = {"revenue": "revenue", "other_income": "interest", "cogs": "cost_of_goods_sold",
                  "expense": "operating_expense", "asset": "asset_purchase", "liability": "internal_transfer",
                  "equity": "owner_contribution"}
INCOME_TYPES = {"revenue", "other_income"}
COST_TYPES = {"expense", "cogs"}


class Categorizer:
    def __init__(self, run, chart: Chart, llm: ClaudeClient, memory, tenant: str):
        self.run, self.chart, self.llm, self.memory, self.tenant = run, chart, llm, memory, tenant
        self.profile = run.profile
        self.cap = Decimal(str(self.profile.get("cap_threshold", 2500)))
        self.priors: dict[str, RuleHit | None] = {}
        self.history_hints: dict[str, dict | None] = {}
        self.trails: dict[str, list[TrailStep]] = {}
        self.stats = {"transfer-match": 0, "ar-match": 0, "memory": 0, "rule": 0, "history": 0, "ai": 0, "receipt+ai": 0,
                      "research": 0, "fallback": 0, "refund": 0}
        self.hist = getattr(run, "history_model", None) or HistoryModel()
        if memory is not None and not getattr(self.hist, "_memory_loaded", False):
            self.hist.add_memory(memory.list(tenant))  # approved decisions generalize to similar merchants
            self.hist._memory_loaded = True

    # ------------------------------------------------------------------ main
    def categorize(self) -> dict:
        run, chart = self.run, self.chart
        ai_items: list[dict] = []
        refunds: list[Txn] = []
        for t in sorted((t for t in run.txns if t.status == "active"), key=lambda x: (x.date, x.id)):
            sa = run.accounts[t.account_key]
            trail: list[TrailStep] = []
            self.trails[t.id] = trail
            if t.corrected:
                trail.append(TrailStep("verify", "corrected", t.corrected))

            # 1. both sides of a transfer uploaded
            other = run.txn(t.linked_txn_id) if t.linked_txn_id else None
            if other is not None and other.status == "transfer_mirror":
                osa = run.accounts[other.account_key]
                nature = "credit_card_payment" if "credit_card" in (osa.kind, sa.kind) else "internal_transfer"
                trail.append(TrailStep("transfer", "match",
                                       f"Paired with {other.id} '{other.description}' on {osa.institution} ••{osa.last4} "
                                       f"({other.date}): same amount, opposite direction"))
                d = Decision(osa.gl_code, nature, "transfer-match", 0.99,
                             reasoning=f"${t.amount:,.2f} leaves ••{sa.last4} and arrives on ••{osa.last4}. Both statement "
                                       f"lines are the same movement - one journal entry, never revenue or expense.")
                self.stats["transfer-match"] += 1
                self._finalize(t, d, None)
                continue

            # 2. a customer paying an uploaded sales invoice
            inv = run.receipt(t.receipt_id) if t.receipt_id else None
            if inv is not None and inv.doc_kind == "sales_invoice":
                ar = adopt(chart, "1100", "Customer payments against sales invoices", "detected")
                trail.append(TrailStep("receivable", "match", f"Pays sales invoice {inv.invoice_number} to {inv.customer} "
                                                              f"({inv.total:,.2f}, issued {inv.date})"))
                d = Decision(ar, "ar_collection", "ar-match", 0.97,
                             reasoning="Collection of an invoice already recognized as revenue on its invoice date: it "
                                       "clears Accounts Receivable and is not revenue a second time.")
                self.stats["ar-match"] += 1
                self._finalize(t, d, None)
                continue

            # 2. memory of approved decisions
            mem = self.memory.lookup(self.tenant, t.merchant_key, t.direction)
            if mem and chart.get(mem["account_code"]) and chart.name(mem["account_code"]) == mem["account_name"]:
                trail.append(TrailStep("memory", "match", f"Approved before: '{t.merchant}' → {mem['account_code']} "
                                                          f"{mem['account_name']} ({mem['count']}×, by {mem['approved_by']})"))
                d = Decision(mem["account_code"], mem["nature"], "memory", 0.97,
                             reasoning=f"Client-specific rule learned from an approved decision for '{t.merchant}'. No AI call needed.")
                self.stats["memory"] += 1
                self._finalize(t, d, None)
                continue
            trail.append(TrailStep("memory", "no-match", "No approved decision for this merchant yet"))

            # 3. rules
            hit = apply_rules(t, self._ctx(sa.kind))
            self.priors[t.id] = hit
            if hit:
                trail.append(TrailStep("rules", "match" if hit.is_final else "prior",
                                       f"{hit.rule_id} · {hit.label}: {hit.explanation}"
                                       + (f" → {hit.account_code} {chart.name(hit.account_code)}" if hit.account_code else "")
                                       + f" (rule confidence {hit.confidence:.2f}{'' if hit.is_final else ', below 0.85 → treated as a hint for the AI'})"))
                if hit.note:
                    trail.append(TrailStep("rules", "note", hit.note))
            else:
                trail.append(TrailStep("rules", "no-match", f"No deterministic rule or known merchant ({RULES_VERSION})"))
            if hit and hit.special == "refund":
                refunds.append(t)
                continue
            if t.receipt_id:
                trail.append(TrailStep("receipt", "match", "Receipt attached - classified line by line"))
                continue
            if t.payout_id:
                trail.append(TrailStep("settlement", "match", f"Settles payout {t.payout_id} in the uploaded processor report: "
                                                              f"the report books gross sales, tax, tips and fees to the same clearing account"))
            if hit and hit.is_final:
                d = Decision(hit.account_code, hit.nature, "rule", hit.confidence, reasoning=hit.explanation, rule_id=hit.rule_id)
                d.factors.append(Factor(f"Rule {hit.rule_id} confidence", hit.confidence))
                self.stats["rule"] += 1
                self._finalize(t, d, hit)
                continue

            # 5. the client's own history (accounting export + approved decisions)
            h = self.hist.predict(t.description, t.direction)
            self.history_hints[t.id] = h
            kb = merchants.lookup(t.description)
            if h and h["final"] and kb and kb[1] == "multi_category":
                h = {**h, "final": False}  # a store selling everything: past purchases don't decide this one
            if h and h["final"] and chart.get(h["code"]) and chart.get(h["code"]).subtype not in {"suspense", "bank"}:
                code = h["code"]
                trail.append(TrailStep("history", "match", f"In the client's ledger history '{t.merchant}' was booked to "
                                                           f"{code} {chart.name(code)} {h['support']} of {h['total']} time(s)"))
                d = Decision(code, hit.nature if hit and hit.account_code == code else NATURE_BY_TYPE.get(chart.type_of(code), "unknown"),
                             "history", h["confidence"],
                             reasoning=f"Consistent with how this client's books recorded '{t.merchant}' before "
                                       f"({h['support']}/{h['total']} past entries). No AI call needed.")
                d.factors.append(Factor(f"History: {h['support']}/{h['total']} past entries agree", h["confidence"]))
                if hit and hit.account_code and hit.account_code != code:
                    d.factors.append(Factor(f"Rule prior {hit.rule_id} suggested {hit.account_code}", -0.05))
                    d.confidence = round(d.confidence - 0.05, 2)
                self.stats["history"] += 1
                self._finalize(t, d, hit)
                continue
            if h:
                trail.append(TrailStep("history", "prior", f"Similar past entries point to {h['code']} {chart.name(h['code'])} "
                                                           f"({h['how']}, {h['confidence']:.2f}) - a hint for the AI, not a decision"))
            ai_items.append(self._txn_item(t, hit))

        for r in run.receipts:
            if r.status == "active" and r.doc_kind != "sales_invoice":
                ai_items.append(self._receipt_item(r))

        results, errors = self._run_ai(ai_items)
        for item in ai_items:
            target = run.txn(item["id"]) if item["kind"] != "receipt" else run.receipt(item["id"])
            res = results.get(item["id"])
            if res is None:
                self._fallback(target, errors.get(item["id"], "AI did not return this item"))
            else:
                self._apply_ai(target, res)

        self._resolve_refunds(refunds)
        self._research()
        self._locations()
        return self.stats

    def _locations(self) -> None:
        """Location / department: from the description, else from the client's history for that supplier."""
        locs = set(self.run.locations)
        if len(locs) < 2:
            return
        for t in self.run.txns:
            if t.status != "active" or not t.decision:
                continue
            how = "named in the description" if t.location else ""
            if not t.location:
                hit = self.hist.location(t.description, t.direction)
                if hit and hit[0] in locs:
                    t.location = hit[0]
                    how = f"booked to {hit[0]} in {hit[1]} of {hit[2]} past ledger rows"
            if t.location and self.chart.type_of(t.decision.account_code) in INCOME_TYPES | COST_TYPES:
                t.decision.trail.append(TrailStep("location", "match", f"Location {t.location}: {how}"))
                self.stats["located"] = self.stats.get("located", 0) + 1

    def _research(self) -> None:
        """Web research on merchants that are still unknown, then one re-classification with that evidence."""
        if not self.llm or not self.llm.enabled or not research.enabled(self.profile):
            return
        found = research.research(self.llm, self.run, research.candidates(self.run, self.chart))
        if not found:
            return
        self.run.research = [{k: v for k, v in r.items()} for r in found]
        items = []
        for r in found:
            for tid in r["txn_ids"]:
                t = self.run.txn(tid)
                self.trails.setdefault(t.id, []).append(TrailStep(
                    "research", "found" if r["identified"] else "not-found",
                    f"Searched the web for '{r['merchant']}' ({r['searches']} search(es)): {r['summary'][:220]}"))
                if r["identified"]:
                    item = self._txn_item(t, self.priors.get(t.id))
                    item["supplier_research"] = r["summary"]
                    items.append(item)
        results, _ = self._run_ai(items)
        for it in items:
            res = results.get(it["id"])
            if res:
                t = self.run.txn(it["id"])
                self._apply_ai(t, res)
                t.decision.method = "ai+research"
                t.decision.factors.append(Factor("Supplier research used as evidence", 0.0))
                self.stats["research"] += 1
                self.stats["ai"] -= 1  # a re-classification of an item already counted as AI

    # ------------------------------------------------------------------ helpers
    def _ctx(self, kind: str) -> RuleContext:
        return RuleContext(self.chart, self.profile, self.chart.industry, kind, list(self.run.accounts.values()), self.cap)

    def _txn_item(self, t: Txn, hit: RuleHit | None) -> dict:
        sa = self.run.accounts[t.account_key]
        card = sa.kind == "credit_card"
        hint = None
        if hit and hit.account_code:
            hint = (f"{hit.rule_id} {hit.label} → {hit.account_code} {self.chart.name(hit.account_code)} "
                    f"(weak prior {hit.confidence:.2f})")
        elif hit:
            hint = hit.explanation
        h = self.history_hints.get(t.id)
        if h:
            hint = (hint + "; " if hint else "") + (f"client history: similar entries were booked to {h['code']} "
                                                     f"{self.chart.name(h['code'])} ({h['support']} past rows)")
        return {"id": t.id, "kind": "card_transaction" if card else "bank_transaction", "date": t.date.isoformat(),
                "description": t.description, "merchant": t.merchant, "amount": f"{t.amount:.2f}",
                "effect": ("charge on the card" if t.direction == "out" else "payment/refund on the card") if card
                else ("money out of the bank" if t.direction == "out" else "money into the bank"),
                "account": f"{sa.institution} {sa.name} ••{sa.last4}".strip(), "rule_hint": hint}

    def _receipt_item(self, r: Receipt) -> dict:
        paid = self.run.txn(r.matched_txn_id) if r.matched_txn_id else None
        hit = self.priors.get(paid.id) if paid else None
        return {"id": r.id, "kind": "receipt", "document": r.doc_kind, "merchant": r.merchant,
                "date": r.date.isoformat() if r.date else None, "total": f"{r.total:.2f}" if r.total is not None else None,
                "paid_with": (f"{paid.description} on {paid.date} ({self.run.accounts[paid.account_key].institution} "
                              f"••{self.run.accounts[paid.account_key].last4})") if paid
                else "No matching bank/card transaction in the uploaded statements",
                "lines": [{"index": ln.index, "description": ln.description, "amount": f"{ln.amount:.2f}",
                           "taxable": ln.taxable} for ln in r.lines],
                "taxes": [f"{t.label}: {t.amount:.2f}" for t in r.taxes],
                "rule_hint": (f"{hit.rule_id} {hit.label} → {hit.account_code} {self.chart.name(hit.account_code)}"
                              if hit and hit.account_code else None)}

    def _system_prompt(self) -> str:
        p, chart = self.profile, self.chart
        profile = "\n".join([
            f"Business: {p.get('business_name') or 'not given'}",
            f"Industry: {chart.label}",
            f"Legal structure: {p.get('legal_structure', 'corporation')}",
            f"Jurisdiction: {p.get('country', 'CA')}-{p.get('province', 'ON')}; GST/HST registrant: {'yes' if p.get('gst_registered', True) else 'no'}",
            f"Owner: {p.get('owner_name') or 'not given'}",
        ])
        owner = chart.owner_out()
        return prompts.CLASSIFY_SYSTEM.format(profile=profile, coa=chart.for_prompt(), owner_code=owner,
                                              owner_name=chart.name(owner), cap=f"{self.cap:,.0f}",
                                              suspense=chart.ensure("suspense"))

    def _run_ai(self, items: list[dict]) -> tuple[dict, dict]:
        results, errors = {}, {}
        if not items:
            return results, errors
        if not self.llm.enabled:
            for it in items:
                errors[it["id"]] = f"AI unavailable ({self.llm.reason})"
            return results, errors
        system = self._system_prompt()
        schema = prompts.classify_schema([a.code for a in self.chart.accounts.values()])
        batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]

        def call(batch):
            content = [{"type": "text", "text": "Classify these items. Return one result per id.\n"
                                                + json.dumps(batch, indent=1, default=str)}]
            return self.llm.json_call(stage="categorize", action=f"Classify {len(batch)} item(s)",
                                      prompt_version=prompts.CLASSIFY_VERSION, model=self.llm.classify_model,
                                      effort=self.llm.classify_effort, system=system, content=content, schema=schema,
                                      max_tokens=32000)

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [(b, pool.submit(call, b)) for b in batches]
            for batch, fut in futures:
                try:
                    data, event = fut.result()
                    self.run.add_audit(event)
                    for res in data.get("results", []):
                        results[str(res.get("id"))] = res
                except Exception as e:  # noqa: BLE001 - any failure routes the batch to human review
                    self.run.audit_note("categorize", "AI batch failed", str(e))
                    for it in batch:
                        errors[it["id"]] = str(e)
        return results, errors

    def _apply_ai(self, target, res: dict) -> None:
        chart = self.chart
        is_receipt = isinstance(target, Receipt)
        txn = self.run.txn(target.matched_txn_id) if is_receipt and target.matched_txn_id else (None if is_receipt else target)
        hit = self.priors.get(txn.id) if txn else None
        trail = self.trails.setdefault(txn.id, []) if txn else []
        reasons: list[str] = []
        code = res.get("account_code")
        if code == "NEW" and res.get("new_account"):
            na = res["new_account"]
            code = chart.suggest(na["name"], na["type"], na["reason"])
            reasons.append(f"Uses a NEW account suggested by the AI ('{na['name']}') - approve the account first")
        elif code == "NEW" or not chart.get(code):
            code = chart.ensure("suspense")
            reasons.append("AI could not map to an existing account")
        raw = max(0.0, min(1.0, float(res.get("confidence") or 0)))
        factors = [Factor("AI self-assessed confidence", raw)]
        c = min(raw, 0.93)
        if c < raw:
            factors.append(Factor("AI-only cap: an AI answer alone is never treated as certain", round(c - raw, 2)))
        method = "receipt+ai" if is_receipt else "ai"
        if hit and hit.account_code:
            if hit.account_code == code:
                boosted = min(0.97, max(c, (c + hit.confidence) / 2 + 0.06))
                factors.append(Factor(f"Agrees with rule prior {hit.rule_id}", round(boosted - c, 2)))
                c = boosted
                method = "receipt+ai" if is_receipt else "ai+rule"
            else:
                c -= 0.12
                factors.append(Factor(f"Disagrees with rule prior {hit.rule_id} ({hit.account_code} {chart.name(hit.account_code)})", -0.12))
        if is_receipt and target.lines:
            c += 0.04
            factors.append(Factor("Line-item evidence from the receipt", 0.04))
        alt = res.get("alternative_account_code")
        if alt and alt != code and raw < 0.85:
            c -= 0.04
            factors.append(Factor(f"Plausible alternative: {alt} {chart.name(alt)}", -0.04))
        if res.get("needs_human"):
            reasons.append("AI reports insufficient information")
        d = Decision(code, res.get("nature") or "unknown", method, round(max(0.0, min(c, 0.99)), 2),
                     reasoning=res.get("reasoning") or "", question=res.get("question_for_owner"), review_reasons=reasons,
                     ai={"model": self.llm.classify_model, "prompt_version": prompts.CLASSIFY_VERSION,
                         "raw_confidence": raw, "alternative": f"{alt} {chart.name(alt)}" if alt else None,
                         "evidence": res.get("evidence") or []},
                     factors=factors)
        if is_receipt:
            by_index = {li.get("index"): li for li in res.get("line_items") or []}
            for ln in target.lines:
                li = by_index.get(ln.index)
                if li and chart.get(li.get("account_code")):
                    ln.account_code, ln.business_use = li["account_code"], bool(li.get("business_use", True))
                    ln.reasoning = li.get("reasoning") or ""
                else:
                    ln.account_code, ln.business_use = code, True
                if not ln.business_use:
                    ln.account_code = chart.owner_out()
            personal = [ln for ln in target.lines if not ln.business_use]
            if personal:
                d.review_reasons.append(f"{len(personal)} personal item(s) on the receipt "
                                        f"(${sum(ln.amount for ln in personal):,.2f}) → {chart.name(chart.owner_out())}, no ITC")
            trail.append(TrailStep("ai", "chosen", f"{self.llm.classify_model} classified {len(target.lines)} receipt line(s); "
                                                   f"main account {code} {chart.name(code)} ({raw:.2f}). {d.reasoning}"))
            target.decision = d
            self.stats["receipt+ai"] += 1
            if txn:
                txn.decision = d
                self._finalize(txn, d, hit)
            else:
                self._finalize_receipt(target, d)
            return
        trail.append(TrailStep("ai", "chosen", f"{self.llm.classify_model}: {code} {chart.name(code)} "
                                               f"(self-assessed {raw:.2f}) - {d.reasoning}"))
        self.stats["ai"] += 1
        self._finalize(target, d, hit)

    def _fallback(self, target, reason: str) -> None:
        chart = self.chart
        is_receipt = isinstance(target, Receipt)
        txn = self.run.txn(target.matched_txn_id) if is_receipt and target.matched_txn_id else (None if is_receipt else target)
        hit = self.priors.get(txn.id) if txn else None
        h = self.hist.predict(txn.description if txn else target.merchant, txn.direction if txn else "out")
        if h and h["how"] == "exact" and self.chart.get(h["code"]) and not (hit and hit.account_code and hit.confidence >= h["confidence"]):
            code = h["code"]
            d = Decision(code, NATURE_BY_TYPE.get(chart.type_of(code), "unknown"), "history", min(h["confidence"], 0.78),
                         reasoning=f"The client's ledger history booked '{target.merchant}' to {chart.name(code)} "
                                   f"({h['support']}/{h['total']} past entries); {reason}.",
                         review_reasons=["History-based proposal while the AI step was unavailable"
                                         + (" - receipt lines were not classified one by one" if is_receipt else "")])
        elif hit and hit.account_code:
            d = Decision(hit.account_code, hit.nature, "rule", min(hit.confidence, 0.75),
                         reasoning=f"{hit.explanation} (rule prior only - {reason})", rule_id=hit.rule_id,
                         review_reasons=["Low-confidence rule prior; AI step unavailable"])
        else:
            d = Decision(chart.ensure("suspense"), "unknown", "fallback", 0.0,
                         reasoning=f"No rule applies and {reason}. Parked in suspense rather than guessed.",
                         review_reasons=["Needs a human decision"])
        d.factors.append(Factor("No AI decision available", 0.0))
        if txn:
            self.trails.setdefault(txn.id, []).append(TrailStep("ai", "skipped", reason))
        self.stats["history" if d.method == "history" else "fallback"] += 1
        if is_receipt:
            for ln in target.lines:
                ln.account_code = d.account_code
            target.decision = d
            if txn:
                txn.decision = d
                self._finalize(txn, d, hit)
            else:
                self._finalize_receipt(target, d)
        else:
            self._finalize(target, d, hit)

    def _resolve_refunds(self, refunds: list[Txn]) -> None:
        for t in refunds:
            original = next((o for o in self.run.txns if o.merchant_key == t.merchant_key and o.direction == "out"
                             and o.decision is not None and o.id != t.id), None)
            if original:
                d = Decision(original.decision.account_code, "refund", "rule", 0.88, rule_id="R25",
                             reasoning=f"Refund from {t.merchant}: reverses the account of the original purchase "
                                       f"{original.id} ({self.chart.name(original.decision.account_code)}).")
            else:
                d = Decision(self.chart.ensure("suspense"), "refund", "fallback", 0.3, rule_id="R25",
                             reasoning="Refund whose original purchase is not in the uploaded period.",
                             review_reasons=["Which purchase does this refund reverse?"])
            self.stats["refund"] += 1
            self._finalize(t, d, self.priors.get(t.id))

    # ------------------------------------------------------------------ guardrails & finalize
    def guardrails(self, t: Txn | None, d: Decision, amount: Decimal, direction: str) -> list[Check]:
        chart = self.chart
        acct = chart.get(d.account_code)
        if acct is None:
            return [Check("Account exists in chart", "fail", f"{d.account_code} is not in the chart")]
        checks = [Check("Account exists in chart", "pass", f"{acct.code} {acct.name}")]
        if acct.origin == "ai_suggested":
            checks.append(Check("Account approved", "warn", "New account suggested by the AI - pending approval"))
        typ, sub = acct.type, acct.subtype
        desc = (t.description if t else "").upper()

        if typ in INCOME_TYPES and direction == "out" and sub != "contra_revenue" and d.nature != "refund":
            checks.append(Check("Direction ↔ account type", "fail", "Money going out cannot be revenue"))
        elif typ in COST_TYPES and direction == "in" and d.nature not in {"refund", "fee", "interest"}:
            checks.append(Check("Direction ↔ account type", "fail", "Money coming in cannot be an expense (unless it is a refund)"))
        else:
            checks.append(Check("Direction ↔ account type", "pass", f"money {direction} → {typ}"))

        owner_tokens = [x for x in re.split(r"[^A-Z]+", (self.profile.get("owner_name") or "").upper()) if len(x) >= 3]
        kind = self.run.accounts[t.account_key].kind if t else "bank"
        financing = bool(t and (t.linked_txn_id and t.status == "active" and "possible_duplicate" not in t.flags)) or bool(
            CARD_PAYMENT_OUT.search(desc) or (kind == "credit_card" and CARD_PAYMENT_IN.search(desc)) or OWN_TRANSFER.search(desc)
            or LOAN_IN.search(desc) or OWNER_WORDS.search(desc)
            or (owner_tokens and sum(1 for x in owner_tokens if x in desc) >= min(2, len(owner_tokens))))
        if typ in INCOME_TYPES and financing:
            checks.append(Check("Loans/transfers/owner money ≠ revenue", "fail",
                                "Looks like a transfer, card payment, loan or owner money - can never be revenue"))
        elif financing:
            checks.append(Check("Loans/transfers/owner money ≠ revenue", "pass", "Kept off the income statement"))
        if direction == "in" and t and any(p.search(desc) for p, _ in PROCESSORS + DELIVERY) and sub != "clearing":
            checks.append(Check("Processor payouts → clearing", "fail",
                                "Processor payouts are net settlements and must go to the clearing account"))
        if d.nature in BS_NATURES and typ in INCOME_TYPES | COST_TYPES:
            checks.append(Check("Balance-sheet nature", "fail", f"A {d.nature.replace('_', ' ')} cannot hit the income statement"))
        kb = merchants.lookup(t.description) if t else None
        if direction == "out" and amount >= self.cap and typ in COST_TYPES and (d.nature == "asset_purchase" or (kb and kb[1] == "equipment")):
            checks.append(Check("Capitalization policy", "warn", f"${amount:,.2f} ≥ ${self.cap:,.0f} expensed - confirm it is not a capital asset"))
        elif sub == "fixed_asset" and amount < self.cap:
            checks.append(Check("Capitalization policy", "warn", f"Below the ${self.cap:,.0f} threshold but capitalized"))
        elif sub == "fixed_asset":
            checks.append(Check("Capitalization policy", "pass", f"≥ ${self.cap:,.0f} → capitalized"))
        if kb and kb[1] == "personal_entertainment" and typ in COST_TYPES:
            checks.append(Check("Personal-use screen", "warn", "Consumer subscription booked as a business expense"))
        if sub == "suspense":
            checks.append(Check("Suspense", "warn", "Parked in suspense until a human decides"))
        return checks

    def _apply_guardrails(self, d: Decision, t: Txn | None, amount: Decimal, direction: str, hit: RuleHit | None,
                          trail: list[TrailStep]) -> None:
        checks = self.guardrails(t, d, amount, direction)
        fails = [c for c in checks if c.status == "fail"]
        if fails:
            vetoed = f"{d.account_code} {self.chart.name(d.account_code)}"
            replacement = None
            if hit and hit.account_code and hit.account_code != d.account_code:
                alt = Decision(hit.account_code, hit.nature, "rule", hit.confidence)
                if not any(c.status == "fail" for c in self.guardrails(t, alt, amount, direction)):
                    replacement = (hit.account_code, hit.nature, f"rule {hit.rule_id}")
            if replacement is None:
                replacement = (self.chart.ensure("suspense"), "unknown", "suspense")
            d.account_code, d.nature = replacement[0], replacement[1]
            d.confidence = min(d.confidence, 0.4)
            d.factors.append(Factor("Guardrail veto", -0.3))
            d.review_reasons.append("Guardrail veto: " + "; ".join(c.detail for c in fails))
            trail.append(TrailStep("guardrails", "fail", f"Vetoed {vetoed}: {fails[0].detail}. "
                                                         f"Replaced with {replacement[2]} → {d.account_code} {self.chart.name(d.account_code)}"))
            checks = self.guardrails(t, d, amount, direction)
        else:
            warns = [c for c in checks if c.status == "warn"]
            trail.append(TrailStep("guardrails", "warn" if warns else "pass",
                                   f"{len(checks)} checks: " + ("; ".join(c.detail for c in warns) if warns else "all passed")))
        d.guardrails = checks

    def _finalize(self, t: Txn, d: Decision, hit: RuleHit | None) -> None:
        trail = self.trails.setdefault(t.id, [])
        if hit and hit.review_reason and hit.review_reason not in d.review_reasons and d.method != "transfer-match":
            d.review_reasons.append(hit.review_reason)
        if "possible_duplicate" in t.flags:
            d.review_reasons.append(f"Possible duplicate charge - identical to {t.linked_txn_id} (same merchant, amount and date)")
        if "balance_break" in t.flags:
            d.review_reasons.append("This row failed the running-balance check")
        if t.amount >= MATERIAL and d.method in {"ai", "ai+rule", "receipt+ai"} and d.confidence < 0.95:
            d.review_reasons.append(f"Material amount (≥ ${MATERIAL:,.0f}) decided by AI - human sign-off")
        self._apply_guardrails(d, t, t.amount, t.direction, hit, trail)
        if d.confidence < REVIEW_BELOW and not d.review_reasons:
            d.review_reasons.append(f"Confidence {d.confidence:.2f} below the {REVIEW_BELOW:.2f} auto-propose threshold")
        d.needs_review = bool(d.review_reasons)
        trail.append(TrailStep("final", "review" if d.needs_review else "proposed",
                               f"{d.account_code} {self.chart.name(d.account_code)} · confidence {d.confidence:.2f} · "
                               + ("needs review: " + "; ".join(d.review_reasons) if d.needs_review else "proposed for approval")))
        d.trail = trail
        t.decision = d

    def _finalize_receipt(self, r: Receipt, d: Decision) -> None:
        trail = [TrailStep("receipt", "no-match", "No matching bank/card payment in the uploaded statements")]
        if d.reasoning:
            trail.append(TrailStep("ai" if d.method != "fallback" else "rules", "chosen", d.reasoning))
        self._apply_guardrails(d, None, r.total or Decimal(0), "out", None, trail)
        d.review_reasons.append("Receipt not matched to a payment - paid with cash or a personal card?")
        d.needs_review = True
        d.trail = trail
        r.decision = d
