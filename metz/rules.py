"""Deterministic accounting rules.

Rules run *before* the AI. A rule hit with confidence >= RULE_FINAL is final (still subject to
guardrails). Lower-confidence hits become a 'prior' that is handed to the AI as a hint and
used to cross-check the AI's answer. Rules can also attach a mandatory review reason
(e.g. a blended loan payment can never be split without the lender's statement).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from . import merchants
from .coa import Chart
from .models import StatementAccount, Txn

RULES_VERSION = "rules/1.4"
RULE_FINAL = 0.85


@dataclass
class RuleHit:
    rule_id: str
    label: str
    nature: str
    account_code: str | None
    confidence: float
    explanation: str
    review_reason: str | None = None
    special: str | None = None  # 'refund' -> resolved against earlier decisions for the same merchant
    note: str | None = None  # informational; does not force review

    @property
    def is_final(self) -> bool:
        return self.account_code is not None and self.confidence >= RULE_FINAL and self.special is None


@dataclass
class RuleContext:
    chart: Chart
    profile: dict
    industry: str
    kind: str  # bank | credit_card (the statement account the txn belongs to)
    statement_accounts: list[StatementAccount]
    cap_threshold: Decimal


def _rx(p: str) -> re.Pattern:
    return re.compile(p)


PROCESSORS = [
    (_rx(r"\bSQUARE\b|\bSQ DEP|SQUARE CANADA|SQUARE INC"), "Square"),
    (_rx(r"\bSTRIPE\b"), "Stripe"),
    (_rx(r"SHOPIFY"), "Shopify Payments"),
    (_rx(r"MONERIS"), "Moneris"),
    (_rx(r"\bCLOVER\b"), "Clover"),
    (_rx(r"GLOBAL PAYMENTS"), "Global Payments"),
    (_rx(r"PAYPAL"), "PayPal"),
    (_rx(r"\bTOAST\b"), "Toast"),
    (_rx(r"LIGHTSPEED"), "Lightspeed Payments"),
    (_rx(r"HELCIM"), "Helcim"),
    (_rx(r"ELAVON"), "Elavon"),
    (_rx(r"CHASE PAYMENTECH|CHASE MERCHANT"), "Chase Merchant Services"),
    (_rx(r"TD MERCHANT"), "TD Merchant Services"),
]
DELIVERY = [
    (_rx(r"UBER ?\*?EATS|UBEREATS"), "Uber Eats"),
    (_rx(r"DOORDASH"), "DoorDash"),
    (_rx(r"SKIP ?THE ?DISHES|SKIPTHEDISHES"), "SkipTheDishes"),
    (_rx(r"GRUBHUB"), "Grubhub"),
]

CARD_PAYMENT_OUT = _rx(r"(VISA|MASTERCARD|\bMC\b|AMEX|AMERICAN EXPRESS|CREDIT CARD|\bCARD\b)[^\n]*(PAYMENT|PMT|PYMT)|(PAYMENT|PMT)[^\n]*(VISA|MASTERCARD|AMEX)")
CARD_PAYMENT_IN = _rx(r"PAYMENT[^\n]*(THANK|RECEIVED)|AUTOPAY|PAYMENT - THANK|^PAYMENT$|PAYMENT FROM")
OWN_TRANSFER = _rx(r"(?<!E-)(?<!E)TRANSFER (TO|FROM)|\bTFR\b|\bTRSF\b|ONLINE TRANSFER|INTERNET TRANSFER|INTER-?ACCOUNT|TO SAVINGS|FROM SAVINGS|FROM CHEQUING|TO CHEQUING|ACCT TRANSFER")
LOAN_IN = _rx(r"LOAN (ADVANCE|PROCEEDS|DEPOSIT|DISBURSE)|\bBDC\b|\bCEBA\b|LOC ADVANCE|LINE OF CREDIT ADVANCE|\bSBA\b|FUNDING CIRCLE|MORTGAGE ADVANCE")
LOAN_OUT = _rx(r"LOAN (PAYMENT|PMT|REPAY)|\bBDC\b|MORTGAGE|LOC PAYMENT|LINE OF CREDIT PAYMENT|\bCEBA\b")
INTEREST_OUT = _rx(r"INTEREST CHARGE|PURCHASE INTEREST|CASH ADVANCE INTEREST|LOC INTEREST|OVERDRAFT INTEREST|INTEREST ON|^\s*INTEREST\s*$")
INTEREST_IN = _rx(r"INTEREST (PAID|EARNED|CREDIT)|DEPOSIT INTEREST|\bINT PAID\b|CREDIT INTEREST|^\s*INTEREST\s*$")
BANK_FEE = _rx(r"SERVICE CHARGE|SERVICE FEE|MONTHLY FEE|PLAN FEE|ACCOUNT FEE|\bNSF\b|OVERDRAFT FEE|ANNUAL FEE|WIRE FEE|E-?TRANSFER FEE|INTERAC FEE|ATM FEE|FOREIGN TRANSACTION FEE|STOP PAYMENT|ACTIVITY FEE|CHEQUE ORDER")
MERCHANT_FEE = _rx(r"MERCHANT FEE|MERCHANT DISCOUNT|DISCOUNT FEE|PROCESSING FEE")
GOV_SALES_TAX = _rx(r"(CRA|RECEIVER GENERAL|CANADA REVENUE|REVENU ?QU[EÉ]BEC)[^\n]*(GST|HST|TPS|TVQ|RT\d*)|GST/HST|GST-HST|HST PAYMENT|GST PAYMENT|SALES TAX PAYMENT|DEPT OF REVENUE|COMPTROLLER")
GOV_PAYROLL = _rx(r"PD7A|SOURCE DEDUCTION|PAYROLL DEDUCTION|RP0001|EFTPS|(CRA|RECEIVER GENERAL)[^\n]*PAYROLL")
GOV_INCOME = _rx(r"(CRA|RECEIVER GENERAL|\bIRS\b|CANADA REVENUE)[^\n]*(CORP|\bT2\b|INCOME TAX|INSTAL|RC0001)|CORPORATE TAX|TAX INSTAL")
GOV_ANY = _rx(r"\bCRA\b|RECEIVER GENERAL|CANADA REVENUE|\bIRS\b")
PAYROLL = _rx(r"PAYROLL|WAGEPOINT|\bADP\b|CERIDIAN|DAYFORCE|GUSTO|PAYWORKS|NETHRIS|KNIT PEOPLE|\bHUMI\b|DIRECT DEPOSIT PAY")
OWNER_WORDS = _rx(r"\bOWNER\b|SHAREHOLDER|DIVIDEND|\bDRAW\b|PERSONAL")
ATM_OUT = _rx(r"\bATM\b|\bABM\b|CASH WITHDRAWAL|BRANCH WITHDRAWAL|WITHDRAWAL[^\n]*BRANCH")
CASH_DEPOSIT = _rx(r"BRANCH DEPOSIT|ATM DEPOSIT|ABM DEPOSIT|CASH DEPOSIT|DEPOSIT[^\n]*CASH|NIGHT DEPOSIT|COUNTER DEPOSIT")
CHEQUE_DEPOSIT = _rx(r"MOBILE DEPOSIT|CHEQUE DEPOSIT|CHQ DEP|REMOTE DEPOSIT|CHECK DEPOSIT")
ETRANSFER = _rx(r"E-?TRANSFER|E-?TFR|INTERAC E|AUTODEPOSIT|AUTO-DEPOSIT|\bZELLE\b|\bVENMO\b")
RENT = _rx(r"\bRENT\b|\bLEASE\b|PROPERTY MANAGEMENT|PROPERTIES|REALTY|LANDLORD")
REFUND_IN = _rx(r"REFUND|\bRETURN\b|REVERSAL|CREDIT VOUCHER|\bCREDIT\b")
CHARGEBACK_OUT = _rx(r"CHARGEBACK|DISPUTE|RETURNED ITEM|NSF RETURN|REVERSAL OF DEPOSIT|DEPOSIT REVERSAL")
LAST4 = _rx(r"(?:••|\*{2,}|X{2,}|#|\b)(\d{4})\b")

# Merchant-knowledge-base category -> (account code, confidence) by industry ('*' = any)
CATEGORY_MAP: dict[str, dict[str, tuple[str, float]]] = {
    "food_supplier": {"cafe_restaurant": ("5000", 0.93), "*": ("5000", 0.45)},
    "coffee_supplier": {"cafe_restaurant": ("5010", 0.92), "*": ("6060", 0.45)},
    "packaging": {"cafe_restaurant": ("5020", 0.9), "retail_ecommerce": ("5030", 0.9), "*": ("6060", 0.7)},
    "multi_category": {"cafe_restaurant": ("5000", 0.5), "contractor_trades": ("5000", 0.5), "*": ("6060", 0.45)},
    "hardware": {"contractor_trades": ("5000", 0.88), "*": ("6090", 0.72)},
    "fuel": {"*": ("6140", 0.9)},
    "rideshare": {"*": ("6120", 0.88)},
    "travel": {"*": ("6120", 0.9)},
    "telecom": {"*": ("6110", 0.94)},
    "utilities": {"*": ("6130", 0.94)},
    "software": {"*": ("6100", 0.93)},
    "advertising": {"*": ("6000", 0.95)},
    "shipping": {"retail_ecommerce": ("5020", 0.88), "*": ("6160", 0.9)},
    "office_supply": {"*": ("6060", 0.88)},
    "meals": {"*": ("6050", 0.86)},
    "insurance": {"*": ("6040", 0.91)},
    "professional": {"*": ("6070", 0.86)},
    "cleaning": {"*": ("6200", 0.88)},
    "licenses": {"*": ("6170", 0.86)},
    "equipment_rental": {"contractor_trades": ("5020", 0.9), "*": ("6180", 0.6)},
    "workers_comp": {"*": ("6155", 0.9)},
    "rent": {"*": ("6080", 0.9)},
    "subcontractors": {"contractor_trades": ("5010", 0.86), "professional_services": ("5010", 0.86), "*": ("6070", 0.6)},
}


def _last4_in(desc: str) -> str | None:
    m = LAST4.findall(desc)
    return m[-1] if m else None


def _find_statement(ctx: RuleContext, kind: str, last4: str | None) -> StatementAccount | None:
    cands = [s for s in ctx.statement_accounts if s.kind == kind]
    if last4:
        for s in cands:
            if s.last4 == last4:
                return s
    return None


def _owner_tokens(profile: dict) -> list[str]:
    name = (profile.get("owner_name") or "").upper()
    return [t for t in re.split(r"[^A-Z]+", name) if len(t) >= 3]


def apply_rules(txn: Txn, ctx: RuleContext) -> RuleHit | None:
    d = txn.description.upper()
    out, inn = txn.direction == "out", txn.direction == "in"
    chart, ind = ctx.chart, ctx.industry

    # --- card payments & own-account transfers (balance sheet only; never revenue/expense) ---
    if out and ctx.kind == "bank" and CARD_PAYMENT_OUT.search(d):
        last4 = _last4_in(d)
        sa = _find_statement(ctx, "credit_card", last4)
        code = sa.gl_code if sa else chart.ensure(f"cc:{last4 or 'unknown'}", f"Card payments seen on the bank statement (e.g. '{txn.description}')")
        return RuleHit("R01", "Credit-card payment", "credit_card_payment", code, 0.95,
                       "Paying a card balance moves money between two balance-sheet accounts (bank → card liability). Not an expense.",
                       None if sa else "Card statement not uploaded - purchases on this card are not yet in the books")
    if inn and ctx.kind == "credit_card" and CARD_PAYMENT_IN.search(d):
        code = chart.ensure("transfer_clearing", "Card payments received where the paying bank account is not uploaded")
        return RuleHit("R02", "Card payment received", "credit_card_payment", code, 0.9,
                       "A payment reduces the card balance; the other side is the paying bank account.",
                       "Paying bank account not uploaded - parked in transfer clearing until matched")
    if OWN_TRANSFER.search(d) and not ETRANSFER.search(d):
        last4 = _last4_in(d)
        if "SAV" in d and last4:
            code = chart.ensure(f"savings:{last4}", f"Transfers to/from savings ••{last4} seen on the bank statement")
        else:
            code = chart.ensure("transfer_clearing", "Transfers between the business's own accounts")
        return RuleHit("R03", "Own-account transfer", "internal_transfer", code, 0.93,
                       "Money moved between the business's own accounts: balance sheet only, never revenue or expense.")

    # --- financing ---
    if inn and LOAN_IN.search(d):
        role = "loc" if re.search(r"\bLOC\b|LINE OF CREDIT", d) else "loan"
        code = chart.ensure(role, f"Loan proceeds detected: '{txn.description}'")
        return RuleHit("R04", "Loan proceeds", "loan_proceeds", code, 0.94,
                       "Borrowed money is a liability, not revenue.", "Confirm loan agreement terms (rate, term, lender)")
    if out and LOAN_OUT.search(d):
        role = "loc" if re.search(r"\bLOC\b|LINE OF CREDIT", d) else "loan"
        code = chart.ensure(role, f"Loan repayments detected: '{txn.description}'")
        return RuleHit("R05", "Loan repayment", "loan_payment", code, 0.9,
                       "Repayment reduces the loan liability.",
                       "Blended payment: principal vs interest split needs the lender statement / amortization schedule")
    if out and INTEREST_OUT.search(d):
        return RuleHit("R06", "Interest charge", "interest", "6030", 0.94, "Interest charged by the lender/card issuer.")
    if inn and INTEREST_IN.search(d):
        return RuleHit("R07", "Interest earned", "interest", "4900", 0.95, "Interest earned on deposits is other income.")
    if out and BANK_FEE.search(d):
        return RuleHit("R08", "Bank fee", "fee", "6010", 0.95, "Fee charged by the financial institution.")

    # --- tax authorities (checked before generic payroll) ---
    if GOV_PAYROLL.search(d):
        code = chart.ensure("payroll_liab", "Payroll source-deduction remittances detected")
        return RuleHit("R14", "Payroll remittance", "tax_remittance", code, 0.94,
                       "Remitting source deductions clears the payroll liability - not an expense at remittance.")
    if GOV_SALES_TAX.search(d):
        code = chart.ensure("sales_tax", "GST/HST remittances or refunds detected")
        return RuleHit("R13", "Sales-tax remittance" if out else "Sales-tax refund", "tax_remittance", code, 0.94,
                       "GST/HST remittance clears the net tax liability - not an expense.")
    if GOV_INCOME.search(d):
        if ctx.profile.get("legal_structure", "corporation") == "corporation":
            code = chart.ensure("income_tax", "Corporate income-tax instalments detected")
            return RuleHit("R15", "Corporate tax instalment", "tax_remittance", code, 0.9,
                           "Instalments reduce corporate income tax payable.")
        code = chart.owner_out()
        return RuleHit("R15", "Personal income tax", "owner_draw_personal", code, 0.88,
                       "An unincorporated owner's income tax is personal - recorded as a drawing.")
    if GOV_ANY.search(d):
        code = chart.ensure("sales_tax")
        return RuleHit("R16", "Tax authority (program unknown)", "tax_remittance", code, 0.5,
                       "A payment to the tax authority without a program identifier.",
                       "Which program account? (RT = GST/HST, RP = payroll, RC = corporate income tax)")

    # --- payment processors & delivery platforms: payouts go to clearing, never straight to sales ---
    for pat, name in PROCESSORS + DELIVERY:
        if pat.search(d):
            if out and not MERCHANT_FEE.search(d) and "FEE" not in d and merchants.lookup(re.sub(r"PAYPAL ?\*?", "", d)):
                break  # a purchase paid THROUGH the processor (e.g. PAYPAL *UPWORK): the merchant decides, below
            if inn:
                code = chart.ensure(f"clearing:{name}", f"{name} payouts detected")
                return RuleHit("R09", f"{name} payout", "processor_settlement", code, 0.95,
                               f"{name} deposits are NET of fees, refunds and chargebacks. They clear a clearing account; "
                               f"gross sales and fees are recognized from the {name} payout report.")
            if "FEE" in d or MERCHANT_FEE.search(d):
                return RuleHit("R11", f"{name} fees", "fee", "6020", 0.93, "Card-processing fees.")
            if any(name == n for _, n in DELIVERY):
                return RuleHit("R11", f"{name} commission", "fee", "6220" if chart.get("6220") else "6020", 0.86,
                               "Delivery-platform commission.")
            return RuleHit("R11", f"{name} charge", "fee", "6020", 0.6, f"Charge from {name}; likely fees or hardware.")
    if out and MERCHANT_FEE.search(d):
        return RuleHit("R11", "Merchant fees", "fee", "6020", 0.92, "Card-processing fees.")

    if out and PAYROLL.search(d):
        return RuleHit("R12", "Payroll (net pay)", "payroll", "6150", 0.88,
                       "Net pay to staff. Gross wages, withholdings and employer costs come from the payroll register.")

    # --- owner money ---
    owner = _owner_tokens(ctx.profile)
    if owner and sum(1 for t in owner if t in d) >= min(2, len(owner)):
        if inn:
            return RuleHit("R17", "Owner contribution", "owner_contribution", chart.owner_in(), 0.93,
                           f"Money from the owner ({ctx.profile.get('owner_name')}) is a contribution / shareholder loan - never revenue.")
        return RuleHit("R17", "Owner withdrawal", "owner_draw_personal", chart.owner_out(), 0.9,
                       f"Money to the owner ({ctx.profile.get('owner_name')}) is a draw / shareholder-loan repayment - never an expense.")
    if OWNER_WORDS.search(d):
        if inn:
            return RuleHit("R18", "Owner contribution", "owner_contribution", chart.owner_in(), 0.86, "Described as owner/shareholder money.")
        return RuleHit("R18", "Owner withdrawal", "owner_draw_personal", chart.owner_out(), 0.86, "Described as owner/shareholder money.")

    # --- cash ---
    if out and ATM_OUT.search(d):
        if ind in {"cafe_restaurant", "retail_ecommerce"}:
            code = chart.ensure("cash", "ATM withdrawals detected (cash float / petty cash)")
            return RuleHit("R19", "Cash withdrawal", "internal_transfer", code, 0.72,
                           "Cash moved from bank to the till/petty cash.",
                           "How was the cash used? petty-cash float, cash purchases (need receipts) or owner draw")
        return RuleHit("R19", "Cash withdrawal", "owner_draw_personal", chart.owner_out(), 0.6,
                       "Cash withdrawals in a non-cash business are often owner draws.",
                       "How was the cash used? (owner draw vs business cash purchases)")
    if inn and CASH_DEPOSIT.search(d):
        if ind in {"cafe_restaurant", "retail_ecommerce"}:
            return RuleHit("R20", "Cash sales deposit", "revenue", "4000", 0.86,
                           "Cash deposits in a cash-handling business are typically cash sales.",
                           note="Cash sales include tax collected - split GST/HST using the POS Z-report")
        return RuleHit("R20", "Cash deposit", "revenue", "4000", 0.55, "Cash deposit - source unknown.")
    if inn and CHEQUE_DEPOSIT.search(d):
        code = "1100" if chart.get("1100") else "4000"
        return RuleHit("R21", "Cheque deposit", "revenue", code, 0.6, "Cheque deposits are usually customer payments.")
    if ETRANSFER.search(d):
        if inn:
            return RuleHit("R22", "e-Transfer received", "revenue", "4000", 0.5,
                           "Incoming e-Transfer: customer payment, owner contribution or loan.",
                           "Who sent it? A customer payment, the owner, or a lender?")
        return RuleHit("R23", "e-Transfer sent", "operating_expense", None, 0.4,
                       "Outgoing e-Transfer: supplier, subcontractor, casual wages or owner draw.")

    if out and RENT.search(d):
        return RuleHit("R24", "Rent", "operating_expense", "6080", 0.9, "Premises rent / lease.")
    if out and CHARGEBACK_OUT.search(d):
        return RuleHit("R26", "Chargeback / returned deposit", "refund", "4090", 0.88, "Reverses previously recognized sales.")
    if inn and REFUND_IN.search(d):
        return RuleHit("R25", "Refund received", "refund", None, 0.6,
                       "A refund reverses the original purchase's account.", special="refund")

    # --- merchant knowledge base ---
    kb = merchants.lookup(txn.description)
    if kb:
        name, cat = kb
        if cat == "equipment" and out:
            if txn.amount >= ctx.cap_threshold:
                code = chart.ensure("fixed_asset", f"Equipment purchases ≥ ${ctx.cap_threshold:,.0f} capitalization threshold")
                return RuleHit("KB", f"{name}: capital purchase", "asset_purchase", code, 0.8,
                               f"{name}; ${txn.amount:,.2f} ≥ ${ctx.cap_threshold:,.0f} capitalization policy → fixed asset, depreciated (CCA) instead of expensed.",
                               "Confirm this is a long-lived asset (not a repair or consumable)")
            return RuleHit("KB", f"{name}: small equipment", "operating_expense", "6180", 0.84,
                           f"{name}; below the ${ctx.cap_threshold:,.0f} capitalization threshold → expensed.")
        if cat == "personal_entertainment":
            return RuleHit("KB", f"{name}: likely personal", "owner_draw_personal", chart.owner_out(), 0.8,
                           f"{name} is a consumer subscription; paid by the business it is a draw / shareholder-loan charge, with no ITC.",
                           "Likely personal - confirm business use (no ITC on personal purchases)")
        cmap = CATEGORY_MAP.get(cat)
        if cmap:
            code, conf = cmap.get(ind) or cmap["*"]
            if not chart.get(code):
                return RuleHit("KB", name, "operating_expense", None, 0.4, f"{name} ({cat.replace('_', ' ')})")
            nature = "cost_of_goods_sold" if chart.type_of(code) == "cogs" else "operating_expense"
            if inn:  # money back from a known merchant = refund of that category
                return RuleHit("KB", f"{name} refund", "refund", code, min(conf, 0.86), f"Refund from {name}.")
            hint = " (multi-category retailer: the receipt decides)" if cat == "multi_category" else ""
            return RuleHit("KB", name, nature, code, conf, f"Merchant knowledge base: {name} → {cat.replace('_', ' ')}{hint}.")
    return None
