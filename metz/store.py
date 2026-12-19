"""In-memory run store (tenant-isolated) and the per-client decision memory."""
from __future__ import annotations

import json
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from pathlib import Path

from . import ENGINE_VERSION
from .models import AuditEvent, Document, Receipt, Txn, now_iso, to_jsonable

STAGES = [
    ("ingest", "Read & extract documents"),
    ("verify", "Verify balances & totals"),
    ("match", "Duplicates, transfers & receipt matching"),
    ("coa", "Build chart of accounts"),
    ("categorize", "Categorize: memory → rules → AI → guardrails"),
    ("journal", "Generate & validate journal entries"),
    ("reconcile", "Reconcile, findings & close readiness"),
    ("analysis", "Sol financial analysis"),
]


class Run:
    def __init__(self, tenant_id: str, profile: dict):
        self.id = uuid.uuid4().hex[:12]
        self.tenant_id = tenant_id
        self.profile = profile
        self.created_at = now_iso()
        self.status = "queued"
        self.error: str | None = None
        self.stages = [{"key": k, "label": l, "status": "pending", "detail": "", "ms": None} for k, l in STAGES]
        self.documents: list[Document] = []
        self.files: dict[str, bytes] = {}
        self.accounts: dict = {}
        self.doc_statements: dict = {}
        self.doc_printed_totals: dict = {}
        self.txns: list[Txn] = []
        self.receipts: list[Receipt] = []
        self.payouts: list = []          # processor / POS payout rows
        self.statements: list = []       # prior financial statements (balance sheet, income statement, TB)
        self.gl_rows: list[dict] = []    # accounting-export history rows
        self.history: dict = {}          # what was learned from the history (classifier summary)
        self.history_model = None        # per-client classifier (never serialized or shared across tenants)
        self.research: list[dict] = []   # controlled supplier research results
        self.locations: list[str] = []   # locations / departments in use
        self.by_location: dict = {}      # P&L by location with the allocation used
        self.analytics: dict = {}        # deterministic, evidence-linked facts + weekly series (Sol's only inputs)
        self.sol: dict = {}              # Sol's validated analysis
        self.questions: list[dict] = []  # Ask-Sol history
        self.chart = None
        self.industry: dict = {}
        self.entries: list = []
        self.findings: list = []
        self.audit: list[AuditEvent] = []
        self.recon: list = []
        self.tb: dict = {}
        self.pnl: dict = {}
        self.readiness: dict = {}
        self.match_stats: dict = {}
        self.cat_stats: dict = {}
        self.approvals: dict[str, dict] = {}
        self.version = 0
        self.lock = threading.RLock()
        self._counters: dict[str, int] = defaultdict(int)
        self._tidx: dict[str, Txn] = {}
        self._ridx: dict[str, Receipt] = {}

    def next_id(self, prefix: str) -> str:
        self._counters[prefix] += 1
        return f"{prefix}{self._counters[prefix]}"

    def txn(self, tid: str | None) -> Txn | None:
        if tid is None:
            return None
        if tid not in self._tidx:
            self._tidx = {t.id: t for t in self.txns}
        return self._tidx.get(tid)

    def receipt(self, rid: str | None) -> Receipt | None:
        if rid is None:
            return None
        if rid not in self._ridx:
            self._ridx = {r.id: r for r in self.receipts}
        return self._ridx.get(rid)

    def add_audit(self, event: AuditEvent) -> None:
        with self.lock:
            self.audit.append(event)

    def audit_note(self, stage: str, action: str, detail: str = "", actor: str = ENGINE_VERSION) -> None:
        self.add_audit(AuditEvent(ts=now_iso(), stage=stage, actor=actor, action=action, detail=detail))

    def set_stage(self, key: str, status: str, detail: str = "", ms: int | None = None) -> None:
        for s in self.stages:
            if s["key"] == key:
                s["status"], s["detail"] = status, detail or s["detail"]
                if ms is not None:
                    s["ms"] = ms
        self.version += 1

    # ------------------------------------------------------------------
    def metrics(self) -> dict:
        active = [t for t in self.txns if t.status == "active"]
        decided = [t for t in active if t.decision]
        by_method: dict[str, int] = defaultdict(int)
        for t in decided:
            by_method[t.decision.method] += 1
        review = [t for t in decided if t.decision.needs_review]
        ai_events = [e for e in self.audit if e.model]
        cost = round(sum(e.cost_usd for e in ai_events), 4)
        ai_cat_calls = sum(1 for e in ai_events if e.stage == "categorize")
        ai_items = sum(1 for t in decided if t.decision.method in {"ai", "ai+rule", "receipt+ai", "ai+research"})
        return {
            "documents": len(self.documents),
            "transactions": len(self.txns),
            "active_transactions": len(active),
            "receipts": len([r for r in self.receipts if r.status == "active"]),
            "receipts_matched": len([r for r in self.receipts if r.matched_txn_id]),
            "by_method": dict(by_method),
            "needs_review": len(review),
            "high_confidence": len([t for t in decided if not t.decision.needs_review and t.decision.confidence >= 0.9]),
            "auto_rate": round((len(decided) - len(review)) / len(decided) * 100, 1) if decided else 0.0,
            "no_ai_rate": round(sum(1 for t in decided if t.decision.method in {"rule", "memory", "transfer-match", "history", "ar-match"}) / len(decided) * 100, 1) if decided else 0.0,
            "payouts": len(self.payouts),
            "web_searches": sum(r.get("searches", 0) for r in self.research),
            "entries": len(self.entries),
            "entries_balanced": all(je.balanced for je in self.entries) if self.entries else False,
            "total_debits": sum((je.total_debits for je in self.entries), 0),
            "total_credits": sum((je.total_credits for je in self.entries), 0),
            "approved": len([je for je in self.entries if je.status == "approved"]),
            "ai_calls": len(ai_events),
            "ai_classify_calls": ai_cat_calls,
            "ai_items": ai_items,
            "ai_cost_usd": cost,
            "tokens_in": sum(e.tokens_in for e in ai_events),
            "tokens_out": sum(e.tokens_out for e in ai_events),
            "reconciled": all(r["reconciled"] for r in self.recon) if self.recon else False,
        }

    def snapshot(self) -> dict:
        with self.lock:
            chart = self.chart
            return to_jsonable({
                "id": self.id, "created_at": self.created_at, "status": self.status, "error": self.error,
                "version": self.version, "profile": self.profile, "stages": self.stages,
                "documents": self.documents, "statement_accounts": list(self.accounts.values()),
                "transactions": self.txns, "receipts": self.receipts, "industry": self.industry,
                "coa": [a for a in chart.sorted_accounts()] if chart else [],
                "entries": self.entries, "findings": self.findings, "audit": self.audit,
                "reconciliation": self.recon, "trial_balance": self.tb, "pnl": self.pnl,
                "readiness": self.readiness, "match_stats": self.match_stats, "payouts": self.payouts,
                "statements": self.statements, "history": self.history, "research": self.research,
                "locations": self.locations, "by_location": self.by_location, "analytics": self.analytics, "sol": self.sol,
                "questions": self.questions,
                "categorize_stats": self.cat_stats, "metrics": self.metrics(), "engine": ENGINE_VERSION,
            })


class RunStore:
    """Recent runs, held in memory. Oldest finished runs are dropped first once there are more than
    `max_runs` or their uploaded files exceed `max_bytes`; a run still processing is never dropped."""

    def __init__(self, max_runs: int = 60, max_bytes: int = 150 * 1024 * 1024):
        self._runs: OrderedDict[str, Run] = OrderedDict()
        self._lock = threading.Lock()
        self.max_runs = max_runs
        self.max_bytes = max_bytes

    @staticmethod
    def _size(run: Run) -> int:
        return sum(len(b) for b in run.files.values())

    def add(self, run: Run) -> None:
        with self._lock:
            self._runs[run.id] = run
            count, total = len(self._runs), sum(self._size(r) for r in self._runs.values())
            for rid in list(self._runs):
                if count <= self.max_runs and total <= self.max_bytes:
                    break
                old = self._runs[rid]
                if old is run or old.status in {"queued", "running"}:
                    continue
                count, total = count - 1, total - self._size(old)
                del self._runs[rid]

    def get(self, run_id: str, tenant_id: str) -> Run | None:
        """Tenant isolation: a run is only visible to the tenant that created it."""
        run = self._runs.get(run_id)
        return run if run is not None and run.tenant_id == tenant_id else None

    def list(self, tenant_id: str) -> list[Run]:
        return [r for r in list(self._runs.values()) if r.tenant_id == tenant_id]

    def active(self) -> int:
        return sum(1 for r in list(self._runs.values()) if r.status in {"queued", "running"})


class RateLimiter:
    """At most `limit` events per key in a sliding `window` of seconds (0 = no limit)."""

    def __init__(self, limit: int, window: float = 3600.0):
        self.limit, self.window = limit, window
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def check(self, key: str, now: float | None = None) -> float:
        """Record an event and return 0, or return the seconds to wait if the key is over its limit."""
        if self.limit <= 0:
            return 0.0
        now = time.time() if now is None else now
        with self._lock:
            if len(self._hits) > 10000:  # forget visitors with nothing in the window
                self._hits = {k: q for k, q in self._hits.items() if q and q[-1] > now - self.window}
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return q[0] + self.window - now
            q.append(now)
            return 0.0


class MemoryStore:
    """Client-specific accounting decisions learned from human approvals."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, dict]] = {}
        if path.exists():
            try:
                self._data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self._data = {}

    def lookup(self, tenant: str, merchant_key: str, direction: str) -> dict | None:
        return self._data.get(tenant, {}).get(f"{direction}|{merchant_key}")

    def remember(self, tenant: str, merchant_key: str, direction: str, code: str, name: str, nature: str, by: str,
                 example: str) -> dict:
        with self._lock:
            t = self._data.setdefault(tenant, {})
            key = f"{direction}|{merchant_key}"
            prev = t.get(key)
            entry = {"merchant_key": merchant_key, "direction": direction, "account_code": code, "account_name": name,
                     "nature": nature, "approved_by": by, "updated_at": now_iso(), "example": example,
                     "count": (prev["count"] + 1) if prev and prev["account_code"] == code else 1}
            t[key] = entry
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
            return entry

    def forget(self, tenant: str) -> int:
        with self._lock:
            n = len(self._data.pop(tenant, {}))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
            return n

    def list(self, tenant: str) -> list[dict]:
        return list(self._data.get(tenant, {}).values())
