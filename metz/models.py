"""Domain model. Every financial fact carries a SourceRef back to the document, page and row."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .money import ZERO, q


@dataclass
class SourceRef:
    doc_id: str
    page: int | None = None
    row: int | None = None
    text: str = ""


@dataclass
class Check:
    name: str
    status: str  # pass | warn | fail | info
    detail: str
    refs: list[str] = field(default_factory=list)


@dataclass
class StatementAccount:
    key: str
    kind: str  # bank | credit_card
    institution: str
    name: str
    last4: str
    currency: str = "CAD"
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    period_start: date | None = None
    period_end: date | None = None
    doc_ids: list[str] = field(default_factory=list)
    gl_code: str = ""


@dataclass
class TrailStep:
    stage: str  # memory | rules | transfer | receipt | ai | guardrails | human | final
    outcome: str  # match | no-match | skipped | chosen | pass | warn | fail | override
    detail: str


@dataclass
class Factor:
    label: str
    delta: float


@dataclass
class Decision:
    account_code: str
    nature: str
    method: str  # memory | rule | transfer-match | ai | ai+rule | receipt+ai | human | fallback
    confidence: float
    reasoning: str = ""
    needs_review: bool = False
    review_reasons: list[str] = field(default_factory=list)
    question: str | None = None
    rule_id: str | None = None
    ai: dict | None = None
    trail: list[TrailStep] = field(default_factory=list)
    factors: list[Factor] = field(default_factory=list)
    guardrails: list[Check] = field(default_factory=list)

    @property
    def band(self) -> str:
        if self.needs_review:
            return "review"
        return "high" if self.confidence >= 0.9 else "medium"


@dataclass
class Txn:
    id: str
    doc_id: str
    account_key: str
    date: date
    description: str
    amount: Decimal  # always positive
    direction: str  # in | out (from the account holder's perspective)
    balance: Decimal | None
    source: SourceRef
    merchant: str = ""
    merchant_key: str = ""
    status: str = "active"  # active | duplicate (same bank movement seen twice) | transfer_mirror
    flags: list[str] = field(default_factory=list)
    decision: Decision | None = None
    receipt_id: str | None = None
    je_id: str | None = None
    linked_txn_id: str | None = None
    corrected: str | None = None
    location: str = ""  # location / department dimension ("" = shared, allocated)
    payout_id: str | None = None  # processor payout this deposit settles


@dataclass
class ReceiptLine:
    index: int
    description: str
    amount: Decimal
    quantity: str | None = None
    taxable: bool | None = None
    account_code: str = ""
    business_use: bool = True
    reasoning: str = ""


@dataclass
class TaxLine:
    label: str
    amount: Decimal
    rate: Decimal | None = None
    kind: str = ""  # GST | HST | QST | PST | US_SALES | UNKNOWN
    recoverable: bool = False


@dataclass
class Receipt:
    id: str
    doc_id: str
    doc_kind: str  # receipt | invoice (supplier bill) | sales_invoice (issued by the business -> AR)
    merchant: str
    merchant_key: str
    date: date | None
    currency: str
    subtotal: Decimal | None
    taxes: list[TaxLine]
    tip: Decimal | None
    total: Decimal | None
    payment_method: str | None
    card_last4: str | None
    supplier_tax_id: str | None
    invoice_number: str | None
    lines: list[ReceiptLine]
    source: SourceRef
    status: str = "active"  # active | duplicate
    matched_txn_id: str | None = None
    match_score: float = 0.0
    match_reasons: list[str] = field(default_factory=list)
    decision: Decision | None = None
    je_id: str | None = None
    customer: str | None = None  # sales invoices: who was billed
    due_date: date | None = None


@dataclass
class Document:
    id: str
    filename: str
    mime: str
    size: int
    sha256: str
    kind: str = "unknown"  # bank_statement | credit_card_statement | receipt | invoice | processor_report |
    #                       financial_statement | gl_export | other | unsupported
    method: str = ""
    status: str = "queued"  # queued | extracting | done | error | duplicate
    summary: dict = field(default_factory=dict)  # per-kind facts for the UI (payouts, statement lines, history rows)
    pages: int | None = None
    legibility: str | None = None
    checks: list[Check] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    txn_ids: list[str] = field(default_factory=list)
    receipt_id: str | None = None
    account_key: str | None = None
    error: str | None = None
    issuer: str | None = None


@dataclass
class Account:
    code: str
    name: str
    type: str  # asset | liability | equity | revenue | cogs | expense | other_income
    subtype: str = ""
    required: bool = False
    origin: str = "template"  # template | statement | detected | ai_suggested | policy | historical
    evidence: list[str] = field(default_factory=list)
    usage_count: int = 0
    usage_amount: Decimal = ZERO
    examples: list[str] = field(default_factory=list)
    status: str = "proposed"  # proposed | approved
    description: str = ""
    historical_amount: Decimal | None = None  # balance / annual amount in the prior financial statements

    @property
    def normal_side(self) -> str:
        if self.subtype == "contra_asset":
            return "credit"
        if self.subtype in {"contra_revenue", "drawings"}:
            return "debit"
        return "debit" if self.type in {"asset", "expense", "cogs"} else "credit"


@dataclass
class JournalLine:
    account_code: str
    account_name: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    memo: str = ""
    location: str = ""


@dataclass
class JournalEntry:
    id: str
    date: date | None
    memo: str
    lines: list[JournalLine]
    kind: str  # transaction | transfer | receipt_only | opening_balance | processor_report
    source_txn_ids: list[str] = field(default_factory=list)
    source_receipt_id: str | None = None
    source_payout_id: str | None = None
    status: str = "proposed"  # proposed | needs_review | approved
    confidence: float = 1.0
    method: str = ""
    balanced: bool = True
    validation: list[Check] = field(default_factory=list)
    approved_by: str | None = None
    approved_at: str | None = None

    @property
    def total_debits(self) -> Decimal:
        return q(sum((ln.debit for ln in self.lines), ZERO))

    @property
    def total_credits(self) -> Decimal:
        return q(sum((ln.credit for ln in self.lines), ZERO))


@dataclass
class Payout:
    """One processor payout (per location) from a POS / payment-processor report."""
    id: str
    doc_id: str
    processor: str
    payout_id: str
    date: date
    location: str
    gross_sales: Decimal
    discounts: Decimal
    net_sales: Decimal
    tax: Decimal
    tips: Decimal
    refunds: Decimal
    chargebacks: Decimal
    fees: Decimal
    net: Decimal
    source: SourceRef
    matched_txn_id: str | None = None
    checks: list[Check] = field(default_factory=list)
    je_id: str | None = None


@dataclass
class StatementLine:
    """A line of prior financial statements / trial balance, mapped to the chart."""
    name: str
    section: str  # asset | liability | equity | revenue | cogs | expense | other_income
    amount: Decimal  # natural sign: positive = normal balance for the section
    source: SourceRef
    code: str = ""
    account_code: str = ""
    mapped_by: str = ""  # exact | synonym | statement | ai | new
    confidence: float = 0.0


@dataclass
class FinancialStatement:
    id: str
    doc_id: str
    kind: str  # balance_sheet | income_statement | trial_balance
    as_of: date | None
    period_start: date | None
    period_end: date | None
    lines: list[StatementLine]
    checks: list[Check] = field(default_factory=list)


@dataclass
class Finding:
    id: str
    severity: str  # critical | warning | info
    category: str
    title: str
    detail: str
    refs: list[dict] = field(default_factory=list)  # [{"type": "txn"|"doc"|"receipt"|"account"|"je", "id": ...}]
    suggestion: str = ""


@dataclass
class AuditEvent:
    ts: str
    stage: str
    actor: str
    action: str
    detail: str = ""
    model: str | None = None
    prompt_version: str | None = None
    input_hash: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    request_id: str | None = None


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def to_jsonable(obj: Any) -> Any:
    """Serialize dataclasses/Decimal/date for the API. Money is sent as fixed 2-dp strings."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        out = {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
        if isinstance(obj, Decision):
            out["band"] = obj.band
        if isinstance(obj, Account):
            out["normal_side"] = obj.normal_side
        if isinstance(obj, JournalEntry):
            out["total_debits"] = to_jsonable(obj.total_debits)
            out["total_credits"] = to_jsonable(obj.total_credits)
        return out
    if isinstance(obj, Decimal):
        return f"{q(obj):.2f}"
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, float):
        return round(obj, 4)
    return obj
