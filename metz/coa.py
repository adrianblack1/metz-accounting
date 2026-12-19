"""Chart of accounts: industry templates + statement-driven + role-driven accounts, each with evidence.

Design:
  * A base template per industry (what a bookkeeper would set up for a café vs a contractor).
  * Accounts the data proves are needed (one GL account per uploaded bank / card account,
    a clearing account per payment processor detected, loan, petty cash, ...).
  * Accounts required by policy (sales-tax accounts for a GST/HST registrant, equity
    accounts that depend on the legal structure, suspense, opening balance equity).
  * AI may *suggest* a new account, but it is created as 'ai_suggested / proposed' and
    every transaction that uses it is routed to human review.
"""
from __future__ import annotations

import re
from collections import Counter

from .models import Account, StatementAccount

INDUSTRIES = {
    "cafe_restaurant": "Café / Restaurant",
    "contractor_trades": "Contractor / Trades",
    "professional_services": "Professional / Service business",
    "retail_ecommerce": "Retail / E-commerce",
    "general": "General small business",
}

ALL = "all"
NOT_SERVICES = {"cafe_restaurant", "contractor_trades", "retail_ecommerce", "general"}

# code, name, type, subtype, industries, description
CATALOG: list[tuple[str, str, str, str, object, str]] = [
    ("1100", "Accounts Receivable", "asset", "receivable", {"contractor_trades", "professional_services", "general"}, "Invoices issued to customers, not yet collected"),
    ("1200", "Inventory", "asset", "inventory", {"retail_ecommerce"}, "Goods held for resale"),
    ("1300", "Prepaid Expenses", "asset", "prepaid", ALL, "Insurance, rent or subscriptions paid in advance"),
    ("1500", "Equipment", "asset", "fixed_asset", ALL, "Capital assets above the capitalization threshold"),
    ("1510", "Accumulated Depreciation – Equipment", "asset", "contra_asset", ALL, "Contra-asset; depreciation booked at period end"),
    ("1520", "Furniture & Fixtures", "asset", "fixed_asset", {"cafe_restaurant", "retail_ecommerce"}, "Seating, counters, shelving"),
    ("1530", "Vehicles", "asset", "fixed_asset", {"contractor_trades"}, "Trucks and work vehicles"),
    ("1540", "Computer Equipment", "asset", "fixed_asset", {"professional_services"}, "Laptops, servers"),
    ("1550", "Leasehold Improvements", "asset", "fixed_asset", {"cafe_restaurant", "retail_ecommerce"}, "Build-out of leased premises"),
    ("2000", "Accounts Payable", "liability", "payable", ALL, "Supplier invoices received, not yet paid"),
    ("2300", "Payroll Liabilities", "liability", "payroll", {"cafe_restaurant", "contractor_trades", "retail_ecommerce"}, "Source deductions withheld, owed to the tax authority"),
    ("2350", "Tips Payable", "liability", "payroll", {"cafe_restaurant"}, "Card tips collected on behalf of staff"),
    ("3900", "Retained Earnings", "equity", "retained", ALL, "Accumulated prior-year profits"),
    ("4000", "Sales Revenue", "revenue", "", ALL, "Primary operating revenue"),
    ("4020", "Shipping Income", "revenue", "", {"retail_ecommerce"}, "Shipping charged to customers"),
    ("4050", "Delivery Platform Sales", "revenue", "", {"cafe_restaurant"}, "Uber Eats / DoorDash / Skip gross sales"),
    ("4090", "Refunds, Discounts & Chargebacks", "revenue", "contra_revenue", ALL, "Contra-revenue"),
    ("4900", "Interest & Other Income", "other_income", "", ALL, "Bank interest and non-operating income"),
    ("5000", "Cost of Goods Sold", "cogs", "", NOT_SERVICES, "Direct cost of what is sold"),
    ("5010", "Direct Costs", "cogs", "", {"cafe_restaurant", "contractor_trades", "professional_services"}, "Second direct-cost bucket"),
    ("5020", "Other Direct Costs", "cogs", "", {"cafe_restaurant", "contractor_trades", "retail_ecommerce"}, "Third direct-cost bucket"),
    ("5030", "Packaging", "cogs", "", {"retail_ecommerce"}, "Boxes, mailers, labels"),
    ("6000", "Advertising & Marketing", "expense", "", ALL, "Ads, promotion, sponsorships"),
    ("6010", "Bank Service Charges", "expense", "", ALL, "Account, wire and NSF fees"),
    ("6020", "Merchant Processing Fees", "expense", "", ALL, "Card-processing fees (Square/Stripe/Moneris)"),
    ("6030", "Interest Expense", "expense", "", ALL, "Loan, line-of-credit and card interest"),
    ("6040", "Insurance", "expense", "", ALL, "Business insurance premiums"),
    ("6050", "Meals & Entertainment", "expense", "", ALL, "Business meals (tax-deductibility limits applied at year end)"),
    ("6060", "Office Supplies", "expense", "", ALL, "Stationery, printer supplies"),
    ("6070", "Professional Fees", "expense", "", ALL, "Legal, accounting and bookkeeping"),
    ("6080", "Rent & Occupancy", "expense", "", ALL, "Premises rent and common-area charges"),
    ("6090", "Repairs & Maintenance", "expense", "", ALL, "Repairs that do not extend asset life"),
    ("6100", "Software & Subscriptions", "expense", "", ALL, "SaaS and business software"),
    ("6110", "Telephone & Internet", "expense", "", ALL, "Phone, mobile and internet"),
    ("6120", "Travel", "expense", "", ALL, "Airfare, lodging, rides"),
    ("6130", "Utilities", "expense", "", ALL, "Hydro, gas, water"),
    ("6140", "Vehicle & Fuel", "expense", "", ALL, "Fuel, parking, vehicle maintenance"),
    ("6150", "Wages & Salaries", "expense", "", ALL, "Gross wages"),
    ("6155", "Employer Payroll Costs", "expense", "", ALL, "Employer CPP/EI, benefits"),
    ("6160", "Shipping & Postage", "expense", "", ALL, "Couriers and postage"),
    ("6170", "Licences, Permits & Dues", "expense", "", ALL, "Business licences, memberships"),
    ("6180", "Small Tools & Equipment", "expense", "", ALL, "Equipment below the capitalization threshold"),
    ("6190", "Training & Education", "expense", "", {"professional_services", "contractor_trades"}, "Courses and certifications"),
    ("6200", "Cleaning & Janitorial", "expense", "", {"cafe_restaurant", "retail_ecommerce"}, "Cleaning supplies and services"),
    ("6210", "Uniforms & Workwear", "expense", "", {"cafe_restaurant", "contractor_trades"}, "Aprons, safety gear"),
    ("6220", "Delivery Platform Commissions", "expense", "", {"cafe_restaurant"}, "Commissions withheld by delivery apps"),
    ("6900", "Depreciation Expense", "expense", "", ALL, "Booked at period end"),
]

INDUSTRY_NAMES = {
    "4000": {"cafe_restaurant": "Food & Beverage Sales", "contractor_trades": "Contract Revenue",
             "professional_services": "Service Revenue", "retail_ecommerce": "Product Sales"},
    "5000": {"cafe_restaurant": "Food Purchases", "contractor_trades": "Materials & Supplies",
             "retail_ecommerce": "Cost of Goods Sold – Inventory"},
    "5010": {"cafe_restaurant": "Beverage & Coffee Purchases", "contractor_trades": "Subcontractors",
             "professional_services": "Subcontractors"},
    "5020": {"cafe_restaurant": "Packaging & Disposables", "contractor_trades": "Equipment Rental",
             "retail_ecommerce": "Shipping & Fulfillment", "general": "Freight In"},
    "1500": {"cafe_restaurant": "Kitchen & Café Equipment", "contractor_trades": "Tools & Equipment"},
}

# Role -> (code, name, type, subtype). Names may depend on legal structure / country.
def _role_defs(profile: dict) -> dict[str, tuple[str, str, str, str]]:
    structure = profile.get("legal_structure", "corporation")
    country = profile.get("country", "CA")
    capital = {"corporation": "Share Capital", "partnership": "Partners' Capital"}.get(structure, "Owner's Capital")
    drawings = {"partnership": "Partners' Drawings"}.get(structure, "Owner's Drawings")
    tax_name = "GST/HST Payable (net of ITCs)" if country == "CA" else "Sales Tax Payable"
    return {
        "cash": ("1000", "Cash on Hand (Petty Cash)", "asset", "cash"),
        "transfer_clearing": ("1095", "Inter-account Transfers Clearing", "asset", "clearing"),
        "fixed_asset": ("1500", "Equipment", "asset", "fixed_asset"),
        "sales_tax": ("2210", tax_name, "liability", "sales_tax"),
        "qst": ("2215", "QST Payable (net of ITRs)", "liability", "sales_tax"),
        "income_tax": ("2250", "Corporate Income Taxes Payable", "liability", "tax"),
        "payroll_liab": ("2300", "Payroll Liabilities", "liability", "payroll"),
        "shareholder": ("2400", "Due to Shareholder", "liability", "shareholder"),
        "loan": ("2500", "Loan Payable", "liability", "loan"),
        "loc": ("2510", "Line of Credit", "liability", "loan"),
        "suspense": ("2990", "Suspense – Pending Review", "liability", "suspense"),
        "capital": ("3000", capital, "equity", "capital"),
        "drawings": ("3100", drawings, "equity", "drawings"),
        "obe": ("3800", "Opening Balance Equity", "equity", "obe"),
    }


RANGES = {"asset": (1700, 1799), "liability": (2700, 2799), "equity": (3500, 3599), "revenue": (4500, 4899),
          "other_income": (4950, 4999), "cogs": (5500, 5899), "expense": (6500, 6899)}


class Chart:
    def __init__(self, profile: dict, industry: str):
        self.profile = profile
        self.industry = industry
        self.accounts: dict[str, Account] = {}
        self.roles: dict[str, str] = {}
        self._role_defs = _role_defs(profile)
        self.label = INDUSTRIES.get(industry, industry)

    # ---------- construction ----------
    def seed_template(self) -> None:
        for code, name, typ, subtype, inds, desc in CATALOG:
            if inds != ALL and self.industry not in inds:
                continue
            name = INDUSTRY_NAMES.get(code, {}).get(self.industry, name)
            if code == "1500":
                self.roles["fixed_asset"] = code
            self.accounts[code] = Account(code=code, name=name, type=typ, subtype=subtype, origin="template",
                                          evidence=[f"Standard for {self.label}"], description=desc)
        # policy-required accounts
        self.ensure("suspense", "Policy: anything the system cannot classify with confidence is parked here "
                                "for review instead of being guessed into P&L", required=True, origin="policy")
        structure = self.profile.get("legal_structure", "corporation")
        self.ensure("capital", f"Required for a {structure.replace('_', ' ')}", required=True, origin="policy")
        if structure == "corporation":
            self.ensure("shareholder", "Corporation: owner money in/out is a shareholder loan, never revenue or expense",
                        required=True, origin="policy")
        else:
            self.ensure("drawings", "Owner withdrawals and personal expenses paid by the business", required=True,
                        origin="policy")
        if self.profile.get("country", "CA") == "CA" and self.profile.get("gst_registered", True):
            prov = self.profile.get("province", "ON")
            self.ensure("sales_tax", f"GST/HST registrant in {prov}: tax collected and input tax credits (ITCs)",
                        required=True, origin="policy")
            if prov == "QC":
                self.ensure("qst", "Québec: QST collected and input tax refunds (ITRs)", required=True, origin="policy")
        elif self.profile.get("country") == "US":
            self.ensure("sales_tax", "Sales tax collected from customers", required=False, origin="policy")

    def add_statement_account(self, sa: StatementAccount) -> str:
        if sa.kind == "credit_card":
            code = self._next_free(2100, 2149)
            suffix = f" ••{sa.last4}" if sa.last4 and sa.last4 != "0000" else ""
            name = " ".join(x for x in (sa.institution, sa.name or "Credit Card") if x) + suffix
            acct = Account(code, name.strip(), "liability", "credit_card", required=True, origin="statement")
        else:
            savings = "SAV" in (sa.name or "").upper()
            code = self._next_free(1020 if savings else 1010, 1049)
            suffix = f" ••{sa.last4}" if sa.last4 and sa.last4 != "0000" else ""
            name = f"{sa.institution or 'Bank'} {sa.name or ('Savings' if savings else 'Chequing')}{suffix}"
            acct = Account(code, name.strip(), "asset", "bank", required=True, origin="statement")
        period = ""
        if sa.period_start and sa.period_end:
            period = f" ({sa.period_start:%b %d} – {sa.period_end:%b %d, %Y})"
        acct.evidence.append(f"Uploaded statement{period}; one GL account per real-world account so it can be reconciled")
        acct.description = "Reconciled to the uploaded statement's closing balance"
        self.accounts[code] = acct
        sa.gl_code = code
        return code

    def ensure(self, role: str, evidence: str | None = None, *, required: bool = True, origin: str = "detected",
               name_suffix: str | None = None) -> str:
        """Make sure the account for a role exists; returns its code."""
        if ":" in role:  # parameterized roles, e.g. clearing:Square, cc:3307
            return self._ensure_param(role, evidence, origin)
        if role in self.roles and self.roles[role] in self.accounts:
            code = self.roles[role]
            acct = self.accounts[code]
            if evidence and evidence not in acct.evidence:
                acct.evidence.append(evidence)
            acct.required = acct.required or required
            return code
        code, name, typ, subtype = self._role_defs[role]
        if code in self.accounts:  # template already has it
            acct = self.accounts[code]
            acct.required = acct.required or required
        else:
            acct = Account(code, name, typ, subtype, required=required, origin=origin)
            self.accounts[code] = acct
        if evidence and evidence not in acct.evidence:
            acct.evidence.append(evidence)
        self.roles[role] = code
        return code

    def _ensure_param(self, role: str, evidence: str | None, origin: str) -> str:
        if role in self.roles:
            acct = self.accounts[self.roles[role]]
            if evidence and evidence not in acct.evidence:
                acct.evidence.append(evidence)
            return acct.code
        kind, _, param = role.partition(":")
        if kind == "clearing":
            code = self._next_free(1150, 1169)
            acct = Account(code, f"{param} Clearing", "asset", "clearing", required=True, origin="detected",
                           description="Payouts land here; gross sales, fees and refunds from the processor report clear it to zero")
        elif kind == "cc":
            code = self._next_free(2150, 2199)
            acct = Account(code, f"Credit Card ••{param} (statement not uploaded)", "liability", "credit_card",
                           required=True, origin="detected")
        elif kind == "savings":
            code = self._next_free(1020, 1049)
            acct = Account(code, f"Savings ••{param} (statement not uploaded)", "asset", "bank", required=True,
                           origin="detected")
        else:
            raise KeyError(role)
        if evidence:
            acct.evidence.append(evidence)
        self.accounts[code] = acct
        self.roles[role] = code
        return code

    def suggest(self, name: str, typ: str, reason: str) -> str:
        """AI-suggested new account: created as proposed; usage is always routed to review."""
        for a in self.accounts.values():
            if a.name.lower() == name.lower():
                return a.code
        typ = typ if typ in RANGES else "expense"
        lo, hi = RANGES[typ]
        code = self._next_free(lo, hi, step=10)
        self.accounts[code] = Account(code, name, typ, origin="ai_suggested", evidence=[f"AI suggestion: {reason}"],
                                      description="Suggested by the AI - requires approval before use")
        return code

    def owner_in(self) -> str:
        return self.ensure("shareholder") if self._is_corp() else self.ensure("capital")

    def owner_out(self) -> str:
        return self.ensure("shareholder") if self._is_corp() else self.ensure("drawings")

    def _is_corp(self) -> bool:
        return self.profile.get("legal_structure", "corporation") == "corporation"

    def _next_free(self, lo: int, hi: int, step: int = 1) -> str:
        for n in range(lo, hi + 1, step):
            if str(n) not in self.accounts:
                return str(n)
        raise RuntimeError("account range exhausted")

    # ---------- queries ----------
    def get(self, code: str) -> Account | None:
        return self.accounts.get(code)

    def name(self, code: str) -> str:
        a = self.accounts.get(code)
        return a.name if a else f"Unknown {code}"

    def type_of(self, code: str) -> str:
        a = self.accounts.get(code)
        return a.type if a else "unknown"

    def sorted_accounts(self) -> list[Account]:
        return [self.accounts[k] for k in sorted(self.accounts, key=lambda c: (int(re.sub(r"\D", "", c) or 0), c))]

    def for_prompt(self) -> str:
        lines = []
        for a in self.sorted_accounts():
            if a.subtype in {"contra_asset"} or a.code in {"3900", "6900", "3800"}:
                continue
            lines.append(f"{a.code} | {a.name} | {a.type}{('/' + a.subtype) if a.subtype else ''} | {a.description}")
        return "\n".join(lines)


# ---------------- industry inference ----------------
_SIGNALS = {
    "cafe_restaurant": [r"SYSCO", r"GORDON FOOD|\bGFS\b", r"COFFEE|ROAST|ESPRESSO|BAKERY", r"\bDAIRY\b|PRODUCE",
                        r"UBER ?\*?EATS|DOORDASH|SKIP ?THE ?DISHES", r"RESTAURANT DEPOT|FOODSERVICE",
                        r"\bSQUARE\b|\bTOAST\b|CLOVER|LIGHTSPEED", r"ULINE|PACKAGING|DISPOSABLE"],
    "contractor_trades": [r"HOME DEPOT|\bRONA\b|LOWE'?S|HOME HARDWARE|LUMBER|PLUMBING|ELECTRICAL SUPPLY",
                          r"EQUIPMENT RENTAL|SUNBELT|UNITED RENTALS", r"WSIB|WORKSAFE|\bWCB\b",
                          r"CONSTRUCTION|RENOVATION|CONTRACTING"],
    "professional_services": [r"ADOBE|MICROSOFT|GOOGLE ?\*?(?:WORKSPACE|GSUITE)|\bZOOM\b|SLACK|NOTION|FIGMA|GITHUB|LINKEDIN",
                              r"CONSULT|ADVISORY|RETAINER", r"\bSTRIPE\b"],
    "retail_ecommerce": [r"SHOPIFY", r"CANADA POST|\bUPS\b|FEDEX|PUROLATOR|SHIPPO", r"ETSY|AMAZON PAYMENTS",
                         r"INVENTORY"],
}
_NAME_HINTS = {
    "cafe_restaurant": r"CAF[EÉ]|COFFEE|BISTRO|KITCHEN|BAKERY|RESTAURANT|EATERY|DINER|ESPRESSO|GRILL",
    "contractor_trades": r"CONSTRUCT|RENOVAT|PLUMB|ELECTRIC|ROOF|LANDSCAP|CONTRACT|BUILD|PAINT",
    "professional_services": r"CONSULT|DESIGN|STUDIO|LAW|ACCOUNTING|MARKETING|AGENCY|SOLUTIONS|TECH",
    "retail_ecommerce": r"SHOP|STORE|BOUTIQUE|MARKET|GOODS|TRADING",
}


def infer_industry(descriptions: list[str], business_name: str = "") -> dict:
    scores: Counter = Counter()
    evidence: dict[str, Counter] = {k: Counter() for k in _SIGNALS}
    for d in descriptions:
        up = d.upper()
        for ind, pats in _SIGNALS.items():
            for p in pats:
                m = re.search(p, up)
                if m:
                    scores[ind] += 1
                    evidence[ind][m.group(0).strip().title()] += 1
                    break
    name_up = (business_name or "").upper()
    for ind, pat in _NAME_HINTS.items():
        if name_up and re.search(pat, name_up):
            scores[ind] += 4
            evidence[ind][f"business name '{business_name}'"] += 4
    if not scores:
        return {"key": "general", "label": INDUSTRIES["general"], "confidence": 0.4,
                "evidence": ["No industry-specific signals found"], "scores": {}}
    (top, top_score), *rest = scores.most_common()
    second = rest[0][1] if rest else 0
    total = sum(scores.values())
    conf = min(0.97, 0.45 + 0.5 * (top_score - second) / max(total, 1) + min(top_score, 12) * 0.02)
    if top_score < 2:
        top, conf = "general", 0.45
    ev = [f"{k} ×{v}" if v > 1 else k for k, v in evidence.get(top, Counter()).most_common(6)]
    return {"key": top, "label": INDUSTRIES[top], "confidence": round(conf, 2), "evidence": ev,
            "scores": dict(scores)}
