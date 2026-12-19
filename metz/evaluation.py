"""Evaluation against the acceptance targets, on labelled datasets (eval/datasets/*/labels.json).

Each dataset is a set of source documents plus an accountant's labels:
  transactions[]       expected account per statement line (or expect_review for lines that lack the
                       information to decide), with an accounting class (loan, transfer, owner, ...)
  expected_accounts[]  the chart an accountant would set up for this client
  required_accounts[]  cash / bank / card / clearing accounts that must exist

Metrics (target in brackets):
  categorization accuracy on eligible lines (>= 95%), escalation of uncertain lines (100%),
  chart-of-accounts alignment (>= 90%), required accounts identified (100%), loans / transfers /
  owner money never revenue (0), balanced outputs (100%), reconciliation to source (100%),
  traceability of entries and analysis (100%), nothing posted without approval, tenant isolation.
Run:  python3 eval/run_eval.py            (rules only, free)
      python3 eval/run_eval.py --ai       (with Claude; costs money, reports the cost)
"""
from __future__ import annotations

import json
import re
import tempfile
import time
from pathlib import Path

from .llm import ClaudeClient
from .pipeline import add_document, approve_entries, process
from .store import MemoryStore, Run, RunStore

ROOT = Path(__file__).resolve().parent.parent
DATASETS = ROOT / "eval" / "datasets"
SAMPLES = ROOT / "samples"
TARGETS = {
    "categorization_accuracy": (95.0, ">="), "escalation_recall": (100.0, ">="), "coa_alignment": (90.0, ">="),
    "required_accounts": (100.0, ">="), "financing_as_revenue": (0, "=="), "balanced_outputs": (100.0, ">="),
    "reconciled": (100.0, ">="), "traceability": (100.0, ">="), "unauthorized_posting": (0, "=="),
    "tenant_isolation": (100.0, ">="),
}
LABELS = {
    "categorization_accuracy": "Categorization accuracy (eligible lines)",
    "escalation_recall": "Uncertain lines escalated to review",
    "coa_alignment": "Chart-of-accounts alignment",
    "required_accounts": "Required cash / bank / card / clearing accounts",
    "financing_as_revenue": "Loans, transfers or owner money booked as revenue",
    "balanced_outputs": "Balanced journal entries and trial balance",
    "reconciled": "Accounts reconciled to verified source balances",
    "traceability": "Entries and analysis traceable to sources",
    "unauthorized_posting": "Entries approved / posted without a person",
    "tenant_isolation": "Client data isolation checks passed",
}
NON_REVENUE = {"loan", "transfer", "owner", "card_payment", "processor_settlement", "tax"}


class _NoMemory(MemoryStore):
    def __init__(self):
        super().__init__(Path(tempfile.mkdtemp()) / "memory.json")


def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", s.lower().replace("••", " ")) if len(t) > 2 or t.isdigit()}


def _name_match(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta and tb) and (len(ta & tb) / len(ta | tb) >= 0.5 or ta <= tb or tb <= ta)


def _docs(ds_dir: Path, spec: dict) -> list[tuple[str, bytes]]:
    out = [(n, (ds_dir / n).read_bytes()) for n in spec.get("documents", [])]
    out += [(n, (SAMPLES / n).read_bytes()) for n in spec.get("sample_documents", [])]
    return out


def run_dataset(ds_dir: Path, llm: ClaudeClient, tenant: str = "eval-tenant-0001") -> tuple[Run, dict]:
    spec = json.loads((ds_dir / "labels.json").read_text(encoding="utf-8"))
    run = Run(tenant, spec["profile"])
    for name, data in _docs(ds_dir, spec):
        add_document(run, name, data)
    t0 = time.time()
    process(run, llm, _NoMemory())
    run._eval_seconds = round(time.time() - t0, 2)
    return run, spec


def _label_matches(t, lab) -> bool:
    if lab.get("prefix"):
        ok = t.description.startswith(lab["description"])
    else:
        ok = t.description == lab["description"]
    return ok and (not lab.get("amount") or f"{t.amount:.2f}" == lab["amount"])


def score(run: Run, spec: dict) -> dict:
    chart = run.chart
    active = [t for t in run.txns if t.status == "active" and t.decision]
    details, eligible, correct, review_items, escalated, fin_rev = [], 0, 0, 0, 0, []
    labelled = set()
    for lab in spec["transactions"]:
        hits = [t for t in active if _label_matches(t, lab)]
        if not hits:
            details.append({"label": lab["description"], "status": "missing", "got": None})
            continue
        for t in hits:
            labelled.add(t.id)
            d = t.decision
            got = f"{d.account_code} {chart.name(d.account_code)}"
            if lab.get("expect_review"):
                review_items += 1
                ok = d.needs_review
                escalated += ok
                details.append({"txn": t.id, "label": lab["description"], "expected": "review", "got": got,
                                "review": d.needs_review, "method": d.method, "ok": ok})
            if "expected" in lab or "expected_name" in lab or "expected_any" in lab:
                eligible += 1
                if "expected" in lab:
                    ok = d.account_code == lab["expected"]
                    exp = f"{lab['expected']} {chart.name(lab['expected'])}"
                elif "expected_any" in lab:
                    ok = d.account_code in lab["expected_any"]
                    exp = " or ".join(lab["expected_any"])
                else:
                    ok = chart.name(d.account_code) == lab["expected_name"]
                    exp = lab["expected_name"]
                correct += ok
                details.append({"txn": t.id, "label": lab["description"], "expected": exp, "got": got,
                                "review": d.needs_review, "method": d.method, "confidence": d.confidence, "ok": ok})
            if lab.get("class") in NON_REVENUE and chart.type_of(d.account_code) in {"revenue", "other_income"}:
                fin_rev.append(t.id)
    unlabelled = [t.id for t in active if t.id not in labelled]

    # chart of accounts
    accts = list(chart.accounts.values())
    aligned, missing = 0, []
    for ea in spec.get("expected_accounts", []):
        ok = False
        if ea.get("code") and chart.get(ea["code"]) and (not ea.get("name") or _name_match(chart.name(ea["code"]), ea["name"])):
            ok = True
        elif ea.get("name"):
            ok = any(_name_match(a.name, ea["name"]) for a in accts)
        aligned += ok
        if not ok:
            missing.append(ea.get("name") or ea.get("code"))
    req_ok, req_missing = 0, []
    for ra in spec.get("required_accounts", []):
        if "statement" in ra:
            kind, last4 = ra["statement"].split(":")
            ok = any(sa.kind == kind and sa.last4 == last4 and chart.get(sa.gl_code) for sa in run.accounts.values())
        elif "code" in ra:
            ok = chart.get(ra["code"]) is not None
        else:
            ok = any(_name_match(a.name, ra["name"]) for a in accts)
        req_ok += ok
        if not ok:
            req_missing.append(ra)

    # ledger-level guarantees
    entries = run.entries
    balanced = sum(1 for je in entries if je.balanced) + (1 if run.tb.get("balanced") else 0)
    recon = run.recon
    traced, trace_fail = 0, []
    for je in entries:
        ok = bool(je.source_txn_ids or je.source_receipt_id or je.source_payout_id
                  or (je.kind == "opening_balance" and (je.method == "prior-statements" or je.memo.startswith("Opening balance"))))
        traced += ok
        if not ok:
            trace_fail.append(je.id)
    facts = run.analytics.get("facts", [])
    fact_ok = sum(1 for f in facts if f.get("basis"))
    narr = (run.sol or {}).get("narrative") or {}
    items = [x for k in ("sections", "recommendations", "risks", "statement_explanations", "limitations") for x in narr.get(k, [])]
    items_ok = sum(1 for x in items if x.get("fact_ids"))
    trace_total = len(entries) + len(facts) + len(items)
    unauthorized = [je.id for je in entries if je.status not in {"proposed", "needs_review"} and not je.approved_by]
    # an unbalanced entry can never be approved; approval is a human action recorded with a name
    probe = next((je for je in entries if je.balanced), None)
    if probe is not None:
        saved = probe.balanced
        probe.balanced = False
        approved, _ = approve_entries(run, [probe.id], "eval-probe")
        probe.balanced = saved
        if approved:
            unauthorized.append(f"{probe.id} (unbalanced entry was approvable)")
    ai_events = [e for e in run.audit if e.model]
    m = {
        "categorization_accuracy": round(correct / eligible * 100, 1) if eligible else 100.0,
        "escalation_recall": round(escalated / review_items * 100, 1) if review_items else 100.0,
        "coa_alignment": round(aligned / len(spec.get("expected_accounts", [])) * 100, 1) if spec.get("expected_accounts") else 100.0,
        "required_accounts": round(req_ok / len(spec.get("required_accounts", [])) * 100, 1) if spec.get("required_accounts") else 100.0,
        "financing_as_revenue": len(fin_rev),
        "balanced_outputs": round(balanced / (len(entries) + 1) * 100, 1),
        "reconciled": round(sum(1 for r in recon if r["reconciled"]) / len(recon) * 100, 1) if recon else 100.0,
        "traceability": round((traced + fact_ok + items_ok) / trace_total * 100, 1) if trace_total else 100.0,
        "unauthorized_posting": len(unauthorized),
    }
    auto = [x for x in details if "confidence" in x and not x["review"]]
    return {"metrics": m, "counts": {"eligible": eligible, "correct": correct, "review_items": review_items,
                                     "escalated": escalated, "auto_proposed": len(auto),
                                     "auto_correct": sum(1 for x in auto if x["ok"]), "unlabelled": len(unlabelled),
                                     "entries": len(entries), "facts": len(facts), "sol_items": len(items)},
            "industry": {"expected": spec.get("expected_industry"), "got": run.industry.get("key"),
                         "ok": spec.get("expected_industry") in (None, run.industry.get("key"))},
            "errors": [x for x in details if not x.get("ok")], "coa_missing": missing, "required_missing": req_missing,
            "financing_as_revenue": fin_rev, "trace_fail": trace_fail, "unauthorized": unauthorized,
            "ai": {"calls": len(ai_events), "cost_usd": round(sum(e.cost_usd for e in ai_events), 4),
                   "tokens_in": sum(e.tokens_in for e in ai_events), "tokens_out": sum(e.tokens_out for e in ai_events)},
            "seconds": getattr(run, "_eval_seconds", None), "run_status": run.status, "run_error": run.error}


def isolation_checks() -> dict:
    """Two clients side by side: runs, memory and learned history must not cross."""
    store = RunStore()
    mem = _NoMemory()
    a, b = Run("tenant-aaaa-0001", {}), Run("tenant-bbbb-0002", {})
    store.add(a)
    store.add(b)
    mem.remember("tenant-aaaa-0001", "ACME SUPPLY", "out", "6060", "Office Supplies", "operating_expense", "tester", "ACME SUPPLY")
    checks = {
        "other client's run is not found": store.get(a.id, "tenant-bbbb-0002") is None,
        "own run is found": store.get(a.id, "tenant-aaaa-0001") is a,
        "run list only shows own runs": [r.id for r in store.list("tenant-bbbb-0002")] == [b.id],
        "learned decision not visible to another client": mem.lookup("tenant-bbbb-0002", "ACME SUPPLY", "out") is None,
        "learned decision visible to its own client": mem.lookup("tenant-aaaa-0001", "ACME SUPPLY", "out") is not None,
        "memory list scoped to the client": mem.list("tenant-bbbb-0002") == [],
        "history model lives on the run, not shared": a.history_model is None and b.history_model is None,
    }
    return {"passed": sum(checks.values()), "total": len(checks), "checks": checks}


def evaluate(llm: ClaudeClient | None = None, names: list[str] | None = None) -> dict:
    if llm is None:
        llm = _offline_client()  # rules only: no SDK call, no network, no cost
    results = {}
    for ds in sorted(p for p in DATASETS.iterdir() if (p / "labels.json").exists()):
        if names and ds.name not in names:
            continue
        run, spec = run_dataset(ds, llm)
        results[ds.name] = {"name": spec["name"], **score(run, spec)}
    iso = isolation_checks()
    overall = {}
    for key in TARGETS:
        if key == "tenant_isolation":
            overall[key] = round(iso["passed"] / iso["total"] * 100, 1)
        elif key in {"financing_as_revenue", "unauthorized_posting"}:
            overall[key] = sum(r["metrics"][key] for r in results.values())
        elif key == "categorization_accuracy":
            e = sum(r["counts"]["eligible"] for r in results.values())
            overall[key] = round(sum(r["counts"]["correct"] for r in results.values()) / e * 100, 1) if e else 100.0
        elif key == "escalation_recall":
            e = sum(r["counts"]["review_items"] for r in results.values())
            overall[key] = round(sum(r["counts"]["escalated"] for r in results.values()) / e * 100, 1) if e else 100.0
        else:
            vals = [r["metrics"][key] for r in results.values()]
            overall[key] = round(min(vals), 1) if vals else 100.0
    verdict = {}
    for key, (target, op) in TARGETS.items():
        v = overall[key]
        verdict[key] = {"label": LABELS[key], "value": v, "target": target, "op": op,
                        "pass": v >= target if op == ">=" else v == target}
    return {"mode": "ai" if llm.enabled else "rules-only", "model": getattr(llm, "classify_model", None) if llm.enabled else None,
            "datasets": results, "isolation": iso, "overall": overall, "verdict": verdict,
            "passed": all(v["pass"] for v in verdict.values()),
            "ai_cost_usd": round(sum(r["ai"]["cost_usd"] for r in results.values()), 4),
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def _offline_client() -> ClaudeClient:
    import os
    prev = os.environ.get("METZ_DISABLE_AI")
    os.environ["METZ_DISABLE_AI"] = "1"
    try:
        return ClaudeClient()
    finally:
        if prev is None:
            os.environ.pop("METZ_DISABLE_AI", None)
        else:
            os.environ["METZ_DISABLE_AI"] = prev

