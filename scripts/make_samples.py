#!/usr/bin/env python3
"""Generate the synthetic sample documents (fictional café, fictional bank & suppliers).

Deliberate scenarios built in:
  * Sysco charged twice on the same day          -> possible duplicate vendor charge
  * Visa card paid from chequing                 -> internal transfer matched across 2 statements
  * Transfer to a savings account not uploaded   -> balance-sheet only, never revenue/expense
  * Owner e-Transfer in                          -> shareholder loan, never revenue
  * BDC loan payment                             -> liability + principal/interest split flagged
  * $3,451.50 espresso grinder                   -> capitalization policy
  * Square / Uber Eats payouts                   -> clearing accounts, not sales
  * Netflix on the business card                 -> personal, no ITC
  * Wholesale-club receipt with personal items   -> line-level split, zero-rated vs HST items
  * Restaurant receipt on a card not uploaded    -> unmatched receipt, paid personally
Also writes samples/_extractions/<sha256>.json (ideal extraction) so the sample set can be
replayed offline when no API key is configured.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "samples"
CACHE = OUT / "_extractions"
D = Decimal

HOLDER = "Northside Café Inc."
ADDR = "418 Ossington Ave, Toronto ON M6J 3A1"
BANK = "Lakeshore Bank"
FOOT = "SAMPLE - SYNTHETIC TEST DATA - NOT A REAL BANK DOCUMENT"

CHQ_OPEN = D("18450.32")
CHQ = [  # date, description, direction, amount
    ("2026-11-02", "SQUARE CANADA DEPOSIT SQ261102", "in", "2184.55"),
    ("2026-11-02", "PAD SYSCO TORONTO INV 88213", "out", "1246.30"),
    ("2026-11-03", "KINGSWAY PROPERTIES RENT NOV", "out", "4200.00"),
    ("2026-11-03", "SQUARE CANADA DEPOSIT SQ261103", "in", "1642.10"),
    ("2026-11-04", "TORONTO HYDRO PAD", "out", "386.42"),
    ("2026-11-04", "E-TRANSFER FROM PRIYA SHAH", "in", "5000.00"),
    ("2026-11-05", "UBER EATS CANADA PAYOUT", "in", "612.88"),
    ("2026-11-05", "ROGERS BUSINESS INTERNET", "out", "129.95"),
    ("2026-11-06", "SQUARE CANADA DEPOSIT SQ261106", "in", "1975.40"),
    ("2026-11-06", "ENBRIDGE GAS PAD", "out", "214.67"),
    ("2026-11-07", "WAGEPOINT PAYROLL", "out", "6842.19"),
    ("2026-11-09", "PAD SYSCO TORONTO INV 88402", "out", "1318.76"),
    ("2026-11-09", "PAD SYSCO TORONTO INV 88402", "out", "1318.76"),
    ("2026-11-10", "SQUARE CANADA DEPOSIT SQ261110", "in", "2410.03"),
    ("2026-11-10", "BDC LOAN PAYMENT", "out", "1250.00"),
    ("2026-11-12", "ONLINE TRANSFER TO SAVINGS 7710", "out", "2000.00"),
    ("2026-11-12", "BREWTECH EQUIPMENT LTD", "out", "3451.50"),
    ("2026-11-13", "PAD NORTHGATE FOODSERVICE", "out", "675.19"),
    ("2026-11-13", "SQUARE CANADA DEPOSIT SQ261113", "in", "2098.77"),
    ("2026-11-14", "BRANCH DEPOSIT CASH", "in", "1340.00"),
    ("2026-11-15", "CRA GST/HST PAYMENT RT0001", "out", "3912.00"),
    ("2026-11-16", "ULINE CANADA", "out", "412.80"),
    ("2026-11-17", "ATM WITHDRAWAL 0034", "out", "200.00"),
    ("2026-11-17", "SQUARE CANADA DEPOSIT SQ261117", "in", "2267.35"),
    ("2026-11-18", "E-TRANSFER TO J MORALES", "out", "650.00"),
    ("2026-11-19", "UBER EATS CANADA PAYOUT", "in", "588.14"),
    ("2026-11-20", "CRA PAYROLL PD7A", "out", "2184.33"),
    ("2026-11-20", "ZENITH BUSINESS INSURANCE", "out", "312.40"),
    ("2026-11-21", "WAGEPOINT PAYROLL", "out", "6915.62"),
    ("2026-11-22", "LAKESHORE VISA PAYMENT 3307", "out", "1842.16"),
    ("2026-11-23", "SQUARE CANADA DEPOSIT SQ261123", "in", "2356.90"),
    ("2026-11-24", "STAPLES #142", "out", "64.37"),
    ("2026-11-25", "EMBER COFFEE ROASTERS", "out", "842.00"),
    ("2026-11-26", "SQUARE CANADA DEPOSIT SQ261126", "in", "1998.65"),
    ("2026-11-27", "MAPLE DAIRY CO PAD", "out", "534.18"),
    ("2026-11-28", "SQUARE CANADA DEPOSIT SQ261128", "in", "2512.48"),
    ("2026-11-30", "MONTHLY PLAN FEE", "out", "25.00"),
    ("2026-11-30", "INTEREST PAID", "in", "3.12"),
]
VISA_OPEN = D("1842.16")
VISA = [
    ("2026-11-03", "GOOGLE *ADS", "out", "150.00"),
    ("2026-11-05", "ADOBE *CREATIVE CLOUD", "out", "28.24"),
    ("2026-11-06", "SHELL C02143 TORONTO ON", "out", "68.40"),
    ("2026-11-09", "HARBOURVIEW WHOLESALE #212 TORONTO ON", "out", "344.92"),
    ("2026-11-10", "INTUIT *QBOOKS ONLINE", "out", "85.00"),
    ("2026-11-12", "NETFLIX.COM", "out", "20.99"),
    ("2026-11-14", "AMZN MKTP CA*2K4L19", "out", "132.47"),
    ("2026-11-18", "UBER *TRIP", "out", "18.40"),
    ("2026-11-22", "PAYMENT - THANK YOU", "in", "1842.16"),
    ("2026-11-24", "CANADA POST", "out", "24.50"),
    ("2026-11-28", "ANNUAL FEE", "out", "120.00"),
]

RECEIPTS = {
    "receipt_harbourview_2026-11-08.png": {
        "kind": "receipt", "merchant": "Harbourview Wholesale Club", "addr": "1210 Lake Shore Blvd E, Toronto ON",
        "tax_id": "81234 5678 RT0001", "date": "2026-11-08", "number": "Trans 2120-0441-8817",
        "lines": [("Espresso Beans 2.27kg x2", "2", "77.98", False), ("Whole Milk 4L x6", "6", "38.94", False),
                  ("Oat Milk Barista 1.89L x6", "6", "25.74", False), ("Paper Cups 12oz 500ct", "1", "54.99", True),
                  ("Paper Towels 12pk", "1", "24.99", True), ("Bluetooth Speaker", "1", "79.99", True),
                  ("Kids Snack Variety 48ct", "1", "21.49", False)],
        "taxes": [("HST 13%", "13", "20.80")], "tip": None, "pay": "VISA ••3307", "last4": "3307",
    },
    "invoice_northgate_NFS-55812.png": {
        "kind": "invoice", "merchant": "Northgate Foodservice Ltd.", "addr": "88 Industry St, Toronto ON",
        "tax_id": "79823 4561 RT0001", "date": "2026-11-13", "number": "NFS-55812",
        "lines": [("Croissant dough, frozen (case) x2", "2", "129.00", False), ("Butter unsalted 454g x12", "12", "75.00", False),
                  ("Eggs free-range (dozen) x15", "15", "87.00", False), ("Flour all-purpose 20kg x2", "2", "56.80", False),
                  ("Smoked salmon 1kg x3", "3", "128.70", False), ("Avocados (case)", "1", "54.30", False),
                  ("Nitrile gloves (box) x4", "4", "59.80", True), ("Degreaser 4L x2", "2", "39.98", True),
                  ("Sandwich wrap paper", "1", "28.00", True)],
        "taxes": [("HST 13%", "13", "16.61")], "tip": None, "pay": "Paid - pre-authorized debit", "last4": None,
    },
    "receipt_gilded_fork_2026-11-20.jpg": {
        "kind": "receipt", "merchant": "The Gilded Fork Bistro", "addr": "77 Dundas St W, Toronto ON",
        "tax_id": "70011 2233 RT0001", "date": "2026-11-20", "number": "Check #4471",
        "lines": [("Lunch special x2", "2", "48.00", True), ("Sparkling water x2", "2", "9.00", True),
                  ("Espresso x2", "2", "7.00", True)],
        "taxes": [("HST 13%", "13", "8.32")], "tip": "13.00", "pay": "MASTERCARD ••9921", "last4": "9921",
    },
    # a SALES invoice issued by the café itself (accounts receivable), not yet paid at month end
    "invoice_INV-2026-118_lakeview_dental.png": {
        "kind": "invoice", "merchant": HOLDER, "addr": ADDR, "tax_id": "74512 9087 RT0001", "date": "2026-11-18",
        "number": "INV-2026-118", "bill_to": "Lakeview Dental Group", "due": "2026-12-18",
        "lines": [("Catering - staff breakfast (40)", "1", "1240.00", True), ("Coffee service - 3 urns", "1", "285.00", True),
                  ("Delivery & setup", "1", "75.00", True)],
        "taxes": [("HST 13%", "13", "208.00")], "tip": None, "pay": "Terms: Net 30", "last4": None,
    },
}

# ------------------------------------------------------------------ Square payout report (per location)
SQUARE_SPLIT = {"Ossington": D("0.58"), "Queen West": D("0.42")}
SQUARE_EXTRA = {("SQ261110", "Ossington"): {"refunds": D("42.50")},
                ("SQ261117", "Queen West"): {"chargebacks": D("64.50")},
                ("SQ261123", "Queen West"): {"refunds": D("18.75")}}
SQUARE_IN_TRANSIT = ("2026-11-30", "SQ261130", D("1887.42"))  # deposited Dec 1 - not on the November statement


def square_rows():
    payouts = [(d, desc.split()[-1], D(a)) for d, desc, dirn, a in CHQ if desc.startswith("SQUARE")]
    payouts.append(SQUARE_IN_TRANSIT)
    rows = []
    for date, pid, net in payouts:
        first = (net * SQUARE_SPLIT["Ossington"]).quantize(D("0.01"))
        for loc, n in (("Ossington", first), ("Queen West", net - first)):
            ex = SQUARE_EXTRA.get((pid, loc), {})
            refunds, cb = ex.get("refunds", D(0)), ex.get("chargebacks", D(0))
            tips = (n * D("0.06")).quantize(D("0.01"))
            net_sales = ((n + refunds + cb - tips * D("0.9735")) / (D("1.13") * D("0.9735"))).quantize(D("0.01"))
            tax = (net_sales * D("0.13")).quantize(D("0.01"))
            fees = net_sales + tax + tips - refunds - cb - n  # the processor's fee is the plug, as on a real report
            disc = (net_sales * D("0.012")).quantize(D("0.01"))
            rows.append([date, pid, loc, f"{net_sales + disc:.2f}", f"{disc:.2f}", f"{net_sales:.2f}", f"{tax:.2f}",
                         f"{tips:.2f}", f"{refunds:.2f}", f"{cb:.2f}", f"{fees:.2f}", f"{n:.2f}"])
    return rows


BALANCE_SHEET = [  # section, line, amount (as at 2026-10-31, the day before the statements start)
    ("Assets", "Cash - Lakeshore Business Chequing 4821", "18450.32"),
    ("Assets", "Lakeshore Savings 7710", "10000.00"),
    ("Assets", "Petty cash", "300.00"),
    ("Assets", "Inventory - food and beverage", "4250.00"),
    ("Assets", "Prepaid insurance", "1560.00"),
    ("Assets", "Kitchen & café equipment", "48900.00"),
    ("Assets", "Accumulated depreciation - equipment", "(12225.00)"),
    ("Assets", "Leasehold improvements", "36000.00"),
    ("Liabilities", "Accounts payable and accrued liabilities", "3412.18"),
    ("Liabilities", "Lakeshore Visa Business 3307", "1842.16"),
    ("Liabilities", "HST payable", "3912.00"),
    ("Liabilities", "Payroll source deductions payable", "2184.33"),
    ("Liabilities", "Due to shareholder", "15000.00"),
    ("Liabilities", "BDC term loan (7.20%)", "52400.00"),
    ("Equity", "Share capital", "100.00"),
    ("Equity", "Retained earnings", "28384.65"),
]
INCOME_STATEMENT = [  # heading or (line, amount) - year ended 2025-12-31
    "Revenue", ("Food & beverage sales", "300400.00"), ("Delivery platform sales", "16850.00"),
    ("Catering sales", "9400.00"), ("Refunds & discounts", "(3120.00)"),
    "Cost of sales", ("Food purchases", "61450.00"), ("Coffee & beverage purchases", "22180.00"),
    ("Packaging & disposables", "8960.00"),
    "Operating expenses", ("Wages & salaries", "113800.00"), ("Employer payroll costs", "9420.00"), ("Rent", "50400.00"),
    ("Utilities", "7850.00"), ("Merchant processing fees", "6980.00"), ("Delivery platform commissions", "4720.00"),
    ("Insurance", "3720.00"), ("Repairs & maintenance", "2940.00"), ("Advertising & marketing", "2100.00"),
    ("Telephone & internet", "1560.00"), ("Software & subscriptions", "1380.00"), ("Bank charges", "610.00"),
    ("Interest on BDC loan", "3980.00"), ("Professional fees", "3600.00"), ("Depreciation", "7780.00"),
    ("Office supplies", "640.00"),
    "Other income", ("Interest income", "42.00"),
]
GL_HISTORY = [  # description, account, months (1-10) that have it, base amount, location ("" = shared)
    ("PAD SYSCO TORONTO INV", "5000 Food Purchases", range(1, 11), "1180.00", "Ossington"),
    ("PAD NORTHGATE FOODSERVICE", "5000 Food Purchases", range(1, 11), "640.00", "Queen West"),
    ("MAPLE DAIRY CO PAD", "5000 Food Purchases", range(1, 11), "512.00", "Queen West"),
    ("EMBER COFFEE ROASTERS", "5010 Coffee & Beverage Purchases", range(1, 11), "820.00", ""),
    ("ULINE CANADA", "5020 Packaging & Disposables", (2, 4, 6, 8, 10), "398.00", ""),
    ("KINGSWAY PROPERTIES RENT", "6080 Rent", range(1, 11), "4200.00", "Ossington"),
    ("TORONTO HYDRO PAD", "6130 Utilities", range(1, 11), "371.00", "Ossington"),
    ("ROGERS BUSINESS INTERNET", "6110 Telephone & Internet", range(1, 11), "129.95", ""),
    ("ZENITH BUSINESS INSURANCE", "6040 Insurance", range(1, 11), "312.40", ""),
    ("WAGEPOINT PAYROLL", "6150 Wages & Salaries", range(1, 11), "4700.00", ""),
    ("E-TRANSFER TO J MORALES", "6090 Repairs & Maintenance", (2, 5, 7, 9), "520.00", "Queen West"),
    ("AMZN MKTP CA*", "6060 Office Supplies", (3, 6, 9), "88.00", ""),
    ("HARBOURVIEW WHOLESALE #212 TORONTO ON", "5000 Food Purchases", (4, 7, 10), "295.00", "Queen West"),
    ("SQUARE CANADA DEPOSIT", "4000 Food & Beverage Sales", (1, 2), "2100.00", ""),  # previous bookkeeper's shortcut
]


def gl_rows():
    rows = []
    for desc, acct, months, base, loc in GL_HISTORY:
        for i, m in enumerate(months):
            amt = D(base) + D(i % 3) * D("17.35")
            day = 3 + (sum(map(ord, desc)) + i) % 24
            d = f"2026-{m:02d}-{day:02d}"
            ref = f"{desc}{'2K' + str(m) + 'Q' if desc.endswith('*') else ''}{' ' + str(88000 + 37 * m) if 'INV' in desc else ''}"
            dr, cr = (f"{amt:.2f}", "") if not acct.startswith("4") else ("", f"{amt:.2f}")
            rows.append([d, acct, ref, loc, dr, cr])
    return sorted(rows)


# ------------------------------------------------------------------ tiny PDF writer
_W = {**{c: 556 for c in "0123456789$"}, ",": 278, ".": 278, " ": 278, "-": 333, "(": 333, ")": 333}


def width(s: str, size: float) -> float:
    return sum(_W.get(c, 500) for c in s) * size / 1000


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class PDF:
    def __init__(self):
        self.pages: list[list[str]] = []

    def page(self):
        self.cur: list[str] = []
        self.pages.append(self.cur)

    def text(self, x, y, s, font="F1", size=9, rgb=(0.1, 0.12, 0.16)):
        self.cur.append(f"BT /{font} {size} Tf {rgb[0]} {rgb[1]} {rgb[2]} rg {x:.1f} {y:.1f} Td ({esc(s)}) Tj ET")

    def rtext(self, xr, y, s, font="F1", size=9, rgb=(0.1, 0.12, 0.16)):
        self.text(xr - width(s, size), y, s, font, size, rgb)

    def rect(self, x, y, w, h, rgb=(0.95, 0.96, 0.97)):
        self.cur.append(f"{rgb[0]} {rgb[1]} {rgb[2]} rg {x} {y} {w} {h} re f")

    def line(self, x1, y1, x2, y2, gray=0.75, w=0.6):
        self.cur.append(f"{gray} G {w} w {x1} {y1} m {x2} {y2} l S")

    def save(self, path: Path):
        objs: list[bytes] = []
        objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(len(self.pages)))
        objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(self.pages)} >>".encode())
        for name in ("Helvetica", "Helvetica-Bold", "Courier"):
            objs.append(f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>".encode())
        for i, ops in enumerate(self.pages):
            stream = "\n".join(ops).encode("latin-1")
            objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> /Contents {7 + 2 * i} 0 R >>".encode())
            objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for n, body in enumerate(objs, start=1):
            offsets.append(len(out))
            out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
        for off in offsets:
            out += f"{off:010d} 00000 n \n".encode()
        out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        path.write_bytes(bytes(out))


def money(d: Decimal) -> str:
    return f"{d:,.2f}"


def nice_date(iso: str) -> str:
    from datetime import date
    return date.fromisoformat(iso).strftime("%b %d")


# ------------------------------------------------------------------ statements
def statement_pdf(path: Path, *, title: str, acct_label: str, last4: str, opening: Decimal, rows, card: bool):
    pdf = PDF()
    bal = opening
    computed = []
    for d, desc, dirn, amt in rows:
        a = D(amt)
        bal += (a if dirn == "out" else -a) if card else (a if dirn == "in" else -a)
        computed.append((d, desc, dirn, a, bal))
    tin = sum((a for _, _, dn, a, _ in computed if dn == "in"), D(0))
    tout = sum((a for _, _, dn, a, _ in computed if dn == "out"), D(0))
    per_page = 27
    pages = [computed[i:i + per_page] for i in range(0, len(computed), per_page)]
    navy, slate, teal = (0.07, 0.16, 0.29), (0.38, 0.43, 0.5), (0.05, 0.45, 0.42)
    for pi, chunk in enumerate(pages):
        pdf.page()
        pdf.rect(0, 742, 612, 50, navy)
        pdf.text(40, 762, BANK.upper(), "F2", 16, (1, 1, 1))
        pdf.text(40, 749, "Business Banking", "F1", 8, (0.8, 0.86, 0.95))
        pdf.text(372, 762, title, "F2", 11, (1, 1, 1))
        pdf.text(372, 749, f"Page {pi + 1} of {len(pages)}", "F1", 8, (0.8, 0.86, 0.95))
        y = 718
        if pi == 0:
            pdf.text(40, y, HOLDER, "F2", 10)
            pdf.text(40, y - 13, ADDR, "F1", 8.5, slate)
            pdf.text(372, y, f"{acct_label}", "F2", 9)
            pdf.text(372, y - 13, f"Account number: XXXX-XX{last4}", "F1", 8.5, slate)
            pdf.text(372, y - 26, "Statement period: Nov 01, 2026 - Nov 30, 2026", "F1", 8.5, slate)
            pdf.rect(40, 616, 532, 62, (0.94, 0.97, 0.97))
            labels = (("Previous balance" if card else "Opening balance", money(opening)),
                      ("Purchases & fees" if card else "Total deposits", money(tout if card else tin)),
                      ("Payments & credits" if card else "Total withdrawals", money(tin if card else tout)),
                      ("New balance" if card else "Closing balance", money(bal)))
            for i, (lab, val) in enumerate(labels):
                x = 52 + i * 132
                pdf.text(x, 660, lab, "F1", 8, slate)
                pdf.text(x, 640, f"${val}", "F2", 13, teal if i == 3 else navy)
            y = 596
        pdf.rect(40, y - 4, 532, 16, (0.9, 0.92, 0.95))
        cols = ("Date", "Description", "Charges" if card else "Withdrawals", "Payments" if card else "Deposits", "Balance" if not card else "")
        pdf.text(46, y, cols[0], "F2", 8)
        pdf.text(100, y, cols[1], "F2", 8)
        pdf.rtext(408, y, cols[2], "F2", 8)
        pdf.rtext(486, y, cols[3], "F2", 8)
        if not card:
            pdf.rtext(566, y, cols[4], "F2", 8)
        y -= 19
        if pi == 0:
            pdf.text(46, y, "Nov 01", "F1", 8.5, slate)
            pdf.text(100, y, "Previous statement balance" if card else "Opening balance", "F1", 8.5, slate)
            if not card:
                pdf.rtext(566, y, money(opening), "F1", 8.5, slate)
            y -= 17
        for d, desc, dirn, a, b in chunk:
            pdf.text(46, y, nice_date(d), "F1", 8.5)
            pdf.text(100, y, desc, "F1", 8.5)
            out_col = (dirn == "out")
            pdf.rtext(408 if out_col else 486, y, money(a), "F1", 8.5)
            if not card:
                pdf.rtext(566, y, money(b), "F1", 8.5)
            pdf.line(40, y - 5, 572, y - 5, 0.88, 0.4)
            y -= 17
        if pi == len(pages) - 1:
            y -= 6
            pdf.text(100, y, "New balance" if card else "Closing balance", "F2", 9)
            pdf.rtext(566, y, money(bal), "F2", 9)
        pdf.text(40, 30, FOOT, "F1", 7, (0.7, 0.2, 0.2))
        pdf.rtext(572, 30, f"{BANK} - fictional institution for software testing", "F1", 7, slate)
    pdf.save(path)
    extraction = {
        "document_type": "credit_card_statement" if card else "bank_statement", "legibility": "clear", "issuer": BANK,
        "statement": {"account_holder": HOLDER, "account_name": acct_label, "account_last4": last4, "currency": "CAD",
                      "period_start": "2026-11-01", "period_end": "2026-11-30", "opening_balance": str(opening),
                      "closing_balance": str(bal), "total_money_in": str(tin), "total_money_out": str(tout),
                      "balance_column_present": not card},
        "transactions": [], "receipt": None, "notes": []}
    for i, (d, desc, dirn, a, b) in enumerate(computed, start=1):
        page = (i - 1) // per_page + 1
        extraction["transactions"].append({"page": page, "row": i, "date": d, "description": desc, "amount": str(a),
                                           "direction": dirn, "balance": None if card else str(b),
                                           "raw_text": f"{nice_date(d)} {desc} {money(a)}" + ("" if card else f" {money(b)}")})
    return extraction, bal


# ------------------------------------------------------------------ receipts
def receipt_image(path: Path, spec: dict) -> dict:
    from PIL import Image, ImageDraw, ImageFont
    mono = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
    bold = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
    f = ImageFont.truetype(mono, 19)
    fb = ImageFont.truetype(bold if Path(bold).exists() else mono, 24)
    fs = ImageFont.truetype(mono, 15)
    lines_out = []
    W = 640
    rows = []
    rows.append(("center", spec["merchant"].upper(), fb))
    rows.append(("center", spec["addr"], fs))
    rows.append(("center", f"GST/HST # {spec['tax_id']}", fs))
    rows.append(("center", ("INVOICE " if spec["kind"] == "invoice" else "") + spec["number"], fs))
    rows.append(("center", f"Date: {spec['date']}", fs))
    if spec.get("bill_to"):
        rows.append(("center", f"BILL TO: {spec['bill_to']}", f))
        rows.append(("center", f"Due: {spec['due']}", fs))
    rows.append(("rule", "", f))
    subtotal = D(0)
    for desc, qty, amt, taxable in spec["lines"]:
        subtotal += D(amt)
        rows.append(("item", (desc[:30], f"{amt} {'H' if taxable else 'Z'}"), f))
    rows.append(("rule", "", f))
    rows.append(("item", ("SUBTOTAL", f"{subtotal:.2f}  "), f))
    tax_total = D(0)
    for lab, rate, amt in spec["taxes"]:
        tax_total += D(amt)
        rows.append(("item", (lab, f"{amt}  "), f))
    total = subtotal + tax_total
    if spec["tip"]:
        rows.append(("item", ("TIP", f"{spec['tip']}  "), f))
        total += D(spec["tip"])
    rows.append(("item", ("TOTAL", f"{total:.2f}  "), fb))
    rows.append(("rule", "", f))
    rows.append(("center", spec["pay"], f))
    rows.append(("center", "H = HST applies   Z = zero-rated", fs))
    rows.append(("center", "SAMPLE - SYNTHETIC TEST DATA", fs))
    H = 60 + sum(34 if r[2] is fb else (24 if r[2] is fs else 28) for r in rows) + 40
    img = Image.new("RGB", (W, H), (252, 251, 247))
    dr = ImageDraw.Draw(img)
    y = 40
    for kind, val, font in rows:
        if kind == "center":
            w = dr.textlength(val, font=font)
            dr.text(((W - w) / 2, y), val, font=font, fill=(25, 25, 30))
        elif kind == "item":
            dr.text((40, y), val[0], font=font, fill=(25, 25, 30))
            w = dr.textlength(val[1], font=font)
            dr.text((W - 40 - w, y), val[1], font=font, fill=(25, 25, 30))
        else:
            dr.text((40, y), "-" * 46, font=font, fill=(120, 120, 120))
        y += 34 if font is fb else (24 if font is fs else 28)
    img = img.rotate(0.7, expand=True, fillcolor=(235, 233, 228))
    if path.suffix == ".jpg":
        img.save(path, "JPEG", quality=90)
    else:
        img.save(path)
    return {
        "document_type": spec["kind"], "legibility": "clear", "issuer": spec["merchant"], "statement": None,
        "transactions": [],
        "receipt": {"merchant_name": spec["merchant"], "merchant_address": spec["addr"], "supplier_tax_id": spec["tax_id"],
                    "date": spec["date"], "invoice_number": spec["number"], "currency": "CAD",
                    "line_items": [{"description": d_, "quantity": q_, "amount": a_, "tax_code": "H" if t_ else "Z", "taxable": t_}
                                   for d_, q_, a_, t_ in spec["lines"]],
                    "subtotal": f"{subtotal:.2f}", "taxes": [{"label": l_, "rate": r_, "amount": a_} for l_, r_, a_ in spec["taxes"]],
                    "tip": spec["tip"], "total": f"{total:.2f}", "payment_method": spec["pay"], "card_last4": spec["last4"],
                    "bill_to": spec.get("bill_to"), "due_date": spec.get("due")},
        "payouts": [], "financial_statement": None, "notes": [],
    }


def main():
    OUT.mkdir(exist_ok=True)
    CACHE.mkdir(exist_ok=True)
    for old in CACHE.glob("*.json"):
        old.unlink()
    outputs = {}
    ex, chq_close = statement_pdf(OUT / "lakeshore_chequing_4821_2026-11.pdf", title="Business Chequing Statement",
                                  acct_label="Business Chequing", last4="4821", opening=CHQ_OPEN, rows=CHQ, card=False)
    outputs["lakeshore_chequing_4821_2026-11.pdf"] = ex
    ex, visa_close = statement_pdf(OUT / "lakeshore_visa_3307_2026-11.pdf", title="Visa Business Statement",
                                   acct_label="Visa Business", last4="3307", opening=VISA_OPEN, rows=VISA, card=True)
    outputs["lakeshore_visa_3307_2026-11.pdf"] = ex
    for name, spec in RECEIPTS.items():
        outputs[name] = receipt_image(OUT / name, spec)
    # CSV export of the same chequing statement (deterministic path, no AI needed)
    with open(OUT / "lakeshore_chequing_4821_2026-11.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Description", "Withdrawals", "Deposits", "Balance"])
        bal = CHQ_OPEN
        for d, desc, dirn, amt in CHQ:
            a = D(amt)
            bal += a if dirn == "in" else -a
            w.writerow([d, desc, amt if dirn == "out" else "", amt if dirn == "in" else "", f"{bal:.2f}"])
    with open(OUT / "square_payouts_2026-11.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Square - Payout summary"])
        w.writerow([HOLDER])
        w.writerow(["Period: 2026-11-01 to 2026-11-30"])
        w.writerow([])
        w.writerow(["Payout Date", "Payout ID", "Location", "Gross Sales", "Discounts", "Net Sales", "Tax", "Tips",
                    "Refunds", "Chargebacks", "Fees", "Net Payout"])
        w.writerows(square_rows())
    with open(OUT / "northside_balance_sheet_2026-10-31.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerows([[HOLDER], ["Balance Sheet"], ["As at October 31, 2026"], ["Unaudited - previous bookkeeper"], []])
        w.writerow(["Section", "Account", "Amount"])
        w.writerows(BALANCE_SHEET)
    with open(OUT / "northside_income_statement_FY2025.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerows([[HOLDER], ["Income Statement"], ["For the year ended December 31, 2025"], []])
        w.writerow(["Account", "FY2025"])
        for row in INCOME_STATEMENT:
            w.writerow([row, ""] if isinstance(row, str) else list(row))
    with open(OUT / "northside_general_ledger_2026-01_to_10.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerows([[HOLDER], ["General Ledger - detail (export)"], ["January 1 to October 31, 2026"], []])
        w.writerow(["Date", "Account", "Description", "Location", "Debit", "Credit"])
        w.writerows(gl_rows())
    for name, extraction in outputs.items():
        sha = hashlib.sha256((OUT / name).read_bytes()).hexdigest()
        (CACHE / f"{sha}.json").write_text(json.dumps(extraction, indent=1), encoding="utf-8")
    print(f"chequing closing {chq_close}  visa closing {visa_close}")
    for p in sorted(OUT.glob("*.*")):
        print(f"  {p.name:45s} {p.stat().st_size:>8,d} bytes")


if __name__ == "__main__":
    sys.exit(main())
