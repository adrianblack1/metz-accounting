"""Versioned prompts and JSON schemas (Claude structured outputs).

Prompt versions are recorded on every AI decision and in the audit trail so a change in
behaviour can always be traced to a prompt/model change and regression-tested.
"""
from __future__ import annotations

EXTRACT_VERSION = "extract.v4"
CLASSIFY_VERSION = "classify.v3"

_S = {"type": "string"}
_NS = {"anyOf": [{"type": "string"}, {"type": "null"}]}
_NB = {"anyOf": [{"type": "boolean"}, {"type": "null"}]}


def _obj(props: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


EXTRACT_SCHEMA = _obj({
    "document_type": {"type": "string", "enum": ["bank_statement", "credit_card_statement", "receipt", "invoice",
                                                 "processor_report", "financial_statement", "other"]},
    "legibility": {"type": "string", "enum": ["clear", "partially_legible", "poor"]},
    "issuer": _NS,
    "statement": {"anyOf": [_obj({
        "account_holder": _NS,
        "account_name": _NS,
        "account_last4": _NS,
        "currency": _NS,
        "period_start": _NS,
        "period_end": _NS,
        "opening_balance": _NS,
        "closing_balance": _NS,
        "total_money_in": _NS,
        "total_money_out": _NS,
        "balance_column_present": {"type": "boolean"},
    }), {"type": "null"}]},
    "transactions": {"type": "array", "items": _obj({
        "page": {"type": "integer"},
        "row": {"type": "integer"},
        "date": _S,
        "description": _S,
        "amount": _S,
        "direction": {"type": "string", "enum": ["in", "out"]},
        "balance": _NS,
        "raw_text": _S,
    })},
    "receipt": {"anyOf": [_obj({
        "merchant_name": _S,
        "merchant_address": _NS,
        "supplier_tax_id": _NS,
        "date": _NS,
        "invoice_number": _NS,
        "currency": _NS,
        "line_items": {"type": "array", "items": _obj({
            "description": _S,
            "quantity": _NS,
            "amount": _S,
            "tax_code": _NS,
            "taxable": _NB,
        })},
        "subtotal": _NS,
        "taxes": {"type": "array", "items": _obj({"label": _S, "rate": _NS, "amount": _S})},
        "tip": _NS,
        "total": _NS,
        "payment_method": _NS,
        "card_last4": _NS,
        "bill_to": _NS,
        "due_date": _NS,
    }), {"type": "null"}]},
    "payouts": {"type": "array", "items": _obj({
        "page": {"type": "integer"},
        "row": {"type": "integer"},
        "payout_id": _NS,
        "date": _S,
        "location": _NS,
        "gross_sales": _NS,
        "discounts": _NS,
        "net_sales": _NS,
        "tax": _NS,
        "tips": _NS,
        "refunds": _NS,
        "chargebacks": _NS,
        "fees": _NS,
        "net": _S,
        "raw_text": _S,
    })},
    "financial_statement": {"anyOf": [_obj({
        "kind": {"type": "string", "enum": ["balance_sheet", "income_statement", "trial_balance"]},
        "as_of": _NS,
        "period_start": _NS,
        "period_end": _NS,
        "lines": {"type": "array", "items": _obj({
            "page": {"type": "integer"},
            "row": {"type": "integer"},
            "code": _NS,
            "name": _S,
            "section": {"type": "string", "enum": ["asset", "liability", "equity", "revenue", "cogs", "expense",
                                                   "other_income"]},
            "amount": _S,
            "raw_text": _S,
        })},
    }), {"type": "null"}]},
    "notes": {"type": "array", "items": _S},
})

EXTRACT_SYSTEM = """You are a meticulous bookkeeping data-entry specialist. You transcribe financial documents into structured data exactly as printed. A separate deterministic validation layer will re-add every number and check every running balance, so faithful transcription matters more than tidiness.

Rules:
1. document_type: bank_statement, credit_card_statement, receipt, invoice (a bill or a sales invoice), processor_report (a POS / payment-processor payout or settlement report), financial_statement (balance sheet, income statement or trial balance), or other. Leave the sections that do not apply empty: transactions [] / payouts [] and statement, receipt, financial_statement null.
2. Statements - one transactions[] entry per transaction row, in printed order.
   - page: 1-based page number. row: sequential number across the whole document starting at 1.
   - date: YYYY-MM-DD. If the row omits the year, take it from the statement period.
   - description: as printed (join wrapped lines with a space).
   - amount: positive number exactly as printed without currency symbols or thousands separators, e.g. "1318.76".
   - direction, bank accounts: "out" = withdrawal / debit / cheque / payment from the account; "in" = deposit / credit.
   - direction, credit cards: "out" = purchase / charge / fee / interest (increases the balance owed); "in" = payment / credit / refund (reduces it).
   - balance: the running balance printed on that row, else null.
   - raw_text: the full printed line.
   - Do NOT include opening/closing balance lines, subtotals or summary boxes as transactions; put them in the statement fields.
3. Receipts / invoices: every purchased item in line_items with its extended price (quantity x unit price as printed). Discounts and coupons are line items with a negative amount ("-2.00"). Each tax is a separate taxes[] entry with its label exactly as printed (e.g. "HST 13%"). taxable: true when the line carries a taxable marker (e.g. H, T, *, a tax code), false when marked zero-rated/exempt, null when unknown. supplier_tax_id: the GST/HST, QST or sales-tax registration number if printed. card_last4: last four digits of the card used, if printed.
   bill_to: the customer block ("Bill to", "Sold to") if printed, else null. due_date: YYYY-MM-DD if printed.
4. Processor reports - one payouts[] entry per payout row (per location when the report splits by location). net is the amount paid out to the bank. Copy gross sales, discounts, net sales, tax, tips, refunds, chargebacks and fees as printed (positive numbers); null when a column is absent.
5. Financial statements - one lines[] entry per account line with an amount (skip headings and totals). section from the heading the line sits under. amount as printed with its sign: a bracketed amount such as (12,225.00) is "-12225.00". as_of for a balance sheet / trial balance; period_start / period_end for an income statement.
6. Never calculate, correct or invent values. If something is not printed, return null. If a character is illegible, transcribe your best reading and add a note naming the row or field.
7. notes: anything a bookkeeper should know (illegible areas, handwritten changes, multiple currencies, pages that look missing)."""

EXTRACT_INSTRUCTION = "Transcribe this document following the rules. Return only the JSON object."

NATURES = [
    "operating_expense", "cost_of_goods_sold", "revenue", "processor_settlement", "internal_transfer",
    "credit_card_payment", "loan_proceeds", "loan_payment", "owner_contribution", "owner_draw_personal",
    "asset_purchase", "tax_remittance", "payroll", "refund", "fee", "interest", "unknown",
]


def classify_schema(codes: list[str]) -> dict:
    code = {"type": "string", "enum": sorted(set(codes)) + ["NEW"]}
    return _obj({"results": {"type": "array", "items": _obj({
        "id": _S,
        "account_code": code,
        "nature": {"type": "string", "enum": NATURES},
        "confidence": {"type": "number"},
        "reasoning": _S,
        "evidence": {"type": "array", "items": _S},
        "alternative_account_code": {"anyOf": [code, {"type": "null"}]},
        "needs_human": {"type": "boolean"},
        "question_for_owner": _NS,
        "new_account": {"anyOf": [_obj({
            "name": _S,
            "type": {"type": "string", "enum": ["expense", "cogs", "revenue", "asset", "liability", "other_income"]},
            "reason": _S,
        }), {"type": "null"}]},
        "line_items": {"type": "array", "items": _obj({
            "index": {"type": "integer"},
            "account_code": code,
            "business_use": {"type": "boolean"},
            "reasoning": _S,
        })},
    })}})


CLASSIFY_SYSTEM = """You are the categorization step inside an accounting system for small businesses. A deterministic rules engine has already handled the clear-cut items; you receive only the ambiguous ones. Your output is a PROPOSAL: code will validate it against accounting guardrails and a human bookkeeper approves it. Honest uncertainty is worth more than coverage.

BUSINESS PROFILE
{profile}

CHART OF ACCOUNTS - use ONLY these codes (code | name | type | purpose)
{coa}

ACCOUNTING POLICIES (non-negotiable)
1. Money in from loans, from the owner, transfers between the business's own accounts, and card payments are NEVER revenue.
2. Payment-processor and delivery-platform payouts are net settlements: they go to their clearing account, never directly to sales.
3. Personal purchases paid by the business go to {owner_code} ({owner_name}) and carry no input tax credit.
4. Purchases of long-lived assets at or above ${cap} are capitalized as fixed assets; below that they are expensed.
5. Reason from the industry: for a café, coffee beans and milk are cost of goods sold, cleaning supplies are operating expenses, a grinder is equipment.
6. If you cannot tell what an item is for, use {suspense} (Suspense - Pending Review), set needs_human=true and ask ONE specific question the owner can answer. Never guess just to look complete.
7. Use account_code "NEW" with new_account only when no existing account fits a clearly recurring business category.
8. A rule_hint, when present, is the rules engine's weak prior - agree only if the evidence supports it.

CONFIDENCE - be calibrated
- 0.95+  merchant identity and business purpose are unambiguous
- 0.80-0.94  very likely, minor ambiguity
- 0.60-0.79  plausible but another account is reasonable: give alternative_account_code
- below 0.60  you are guessing: needs_human=true

RECEIPTS AND INVOICES
Items of kind "receipt" carry line items. Return a line_items[] entry for every line (index must match). Set business_use=false for clearly personal items (household groceries, toys, personal electronics) and put them on {owner_code}. The item-level account_code is the account carrying the largest share of the receipt.

OUTPUT
Exactly one result per input item, with the same id. reasoning: 1-2 sentences citing the evidence (merchant, amount, line items, pattern). evidence: short factual strings. For bank items line_items is []."""
