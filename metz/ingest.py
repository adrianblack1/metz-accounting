"""Document ingestion -> a single 'extraction' JSON shape, whatever the source.

  CSV / XLSX  -> deterministic parser (no AI cost): header + sign-convention inference
  PDF / image -> Claude vision with a strict JSON schema
Both produce the same structure, which is then materialized into domain objects with a
SourceRef (doc, page, row, raw text) on every transaction for traceability.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from . import merchants, prompts, sources
from .llm import ClaudeClient
from .models import Document, Receipt, ReceiptLine, SourceRef, StatementAccount, TaxLine, Txn
from .money import ZERO, parse_amount, q

IMAGE_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
SAMPLE_CACHE = Path(__file__).resolve().parent.parent / "samples" / "_extractions"
MAX_PDF_PAGES = 30


# ---------------------------------------------------------------- detection
def detect_format(filename: str, data: bytes) -> str:
    head = data[:16]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\x89PNG"):
        return "png"
    if head.startswith(b"\xff\xd8"):
        return "jpeg"
    if head.startswith(b"GIF8"):
        return "gif"
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"PK\x03\x04"):
        try:
            if any(n.startswith("xl/") for n in zipfile.ZipFile(io.BytesIO(data)).namelist()):
                return "xlsx"
        except zipfile.BadZipFile:
            pass
        return "unsupported"
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext in {"heic", "heif"}:
        return "heic"
    if ext in {"tif", "tiff", "bmp"}:
        return "raster"
    try:
        text = data[:4096].decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data[:4096].decode("latin-1")
        except UnicodeDecodeError:
            return "unsupported"
    if ext in {"csv", "txt", "tsv"} or text.count(",") + text.count(";") + text.count("\t") > 5:
        return "csv"
    return "unsupported"


def pdf_page_count(data: bytes) -> int:
    return max(1, len(re.findall(rb"/Type\s*/Page(?!s)", data)))


# ---------------------------------------------------------------- dates
_DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d/%m/%y", "%d-%b-%Y", "%d %b %Y",
                 "%b %d, %Y", "%b %d %Y", "%d-%b-%y", "%Y%m%d", "%d-%m-%Y", "%m-%d-%Y", "%d.%m.%Y", "%B %d, %Y",
                 "%d %B %Y"]


def parse_date(s: str | None, fmt_hint: str | None = None) -> date | None:
    if not s:
        return None
    s = str(s).strip()
    for f in ([fmt_hint] if fmt_hint else []) + _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    return None


def _choose_date_format(values: list[str]) -> tuple[str | None, str]:
    vals = [v.strip() for v in values if v and v.strip()]
    if vals and all(re.fullmatch(r"\d{5}(\.0+)?", v) for v in vals):
        return "excel-serial", "Excel serial dates"
    best, best_score = None, None
    for f in _DATE_FORMATS:
        try:
            ds = [datetime.strptime(v, f).date() for v in vals]
        except ValueError:
            continue
        asc = sum(1 for a, b in zip(ds, ds[1:]) if b >= a)
        desc = sum(1 for a, b in zip(ds, ds[1:]) if b <= a)
        monotonic = max(asc, desc)
        span = (max(ds) - min(ds)).days if ds else 0
        score = (monotonic, -span)
        if best_score is None or score > best_score:
            best, best_score = f, score
    note = ""
    if best in {"%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d/%m/%y"}:
        note = f"Ambiguous day/month dates resolved as {best.replace('%', '')} by checking chronological order"
    return best, note


def _excel_date(v: str) -> date:
    return date(1899, 12, 30) + timedelta(days=int(float(v)))


# ---------------------------------------------------------------- CSV / XLSX
_HEADERS = {
    "date": ["date", "transaction date", "posted date", "posting date", "trans date", "value date", "date posted"],
    "description": ["description", "details", "payee", "transaction", "narrative", "name", "merchant",
                    "transaction details", "description 1", "memo"],
    "description2": ["description 2", "notes", "reference"],
    "debit": ["debit", "withdrawal", "withdrawals", "money out", "paid out", "amount out", "debits", "charges",
              "withdrawal amount", "debit amount", "purchases"],
    "credit": ["credit", "deposit", "deposits", "money in", "paid in", "amount in", "credits", "payments",
               "deposit amount", "credit amount"],
    "amount": ["amount", "transaction amount", "amount cad", "cad", "value", "amount usd"],
    "balance": ["balance", "running balance", "closing balance", "balance cad"],
    "type": ["type", "transaction type", "dr cr", "debit credit", "cr dr"],
}


def _norm_header(h: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (h or "").lower()).strip().replace("  ", " ")


def _map_header(row: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    normed = [_norm_header(c) for c in row]
    for field_, names in _HEADERS.items():
        for i, h in enumerate(normed):
            if i in mapping.values():
                continue
            if h in names:
                mapping.setdefault(field_, i)
                break
    for field_, names in _HEADERS.items():  # second pass: contains
        if field_ in mapping:
            continue
        for i, h in enumerate(normed):
            if i in mapping.values() or not h:
                continue
            if any(n in h for n in names if len(n) > 3):
                mapping[field_] = i
                break
    return mapping


def read_csv_rows(data: bytes) -> list[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:  # Excel on Windows saves CSV as Windows-1252
        text = data.decode("cp1252", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), dialect)]


def read_xlsx_rows(data: bytes) -> list[list[str]]:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(data))
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.iter(f"{ns}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{ns}t")))
    sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
    if not sheets:
        return []
    root = ET.fromstring(z.read(sheets[0]))
    rows: list[list[str]] = []
    for r in root.iter(f"{ns}row"):
        cells: dict[int, str] = {}
        for c in r.findall(f"{ns}c"):
            ref = c.get("r", "")
            letters = re.match(r"[A-Z]+", ref)
            col = 0
            for ch in (letters.group(0) if letters else "A"):
                col = col * 26 + (ord(ch) - 64)
            v = c.find(f"{ns}v")
            t = c.get("t")
            if t == "s" and v is not None:
                val = shared[int(v.text)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{ns}t"))
            else:
                val = v.text if v is not None and v.text is not None else ""
            cells[col - 1] = val
        rows.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
    return rows


def parse_table(rows: list[list[str]], filename: str, kind_hint: str | None = None) -> dict:
    """Parse a bank/card export into the extraction shape."""
    notes: list[str] = []
    header_idx, mapping = None, {}
    for i, row in enumerate(rows[:20]):
        m = _map_header(row)
        if "date" in m and ("amount" in m or "debit" in m or "credit" in m):
            header_idx, mapping = i, m
            break
    if header_idx is None:
        raise ValueError("Could not find a header row with date and amount columns")
    body = [r for r in rows[header_idx + 1:] if any(c.strip() for c in r)]
    body = [r + [""] * (len(rows[header_idx]) - len(r)) for r in body]
    cell = lambda r, k: (r[mapping[k]].strip() if k in mapping and mapping[k] < len(r) else "")  # noqa: E731

    fmt_, note = _choose_date_format([cell(r, "date") for r in body])
    if note:
        notes.append(note)
    # Statement kind: strong hints from the file name or the export's preamble lines; when the
    # hints are absent or conflicting, the running-balance chain decides (see below).
    preamble = " ".join(" ".join(c for c in r if c) for r in rows[:header_idx])
    hint_src = f"{Path(filename).stem.replace('_', ' ')} {preamble}"
    card_hint = re.search(r"visa|master ?card|amex|american express|credit[ \-]?card|\bcard\b", hint_src, re.I)
    bank_hint = re.search(r"chequing|checking|savings|current account|operating account", hint_src, re.I)
    kind = kind_hint or ("credit_card" if card_hint and not bank_hint else "bank")
    decide_by_chain = not kind_hint and not (card_hint and not bank_hint) and not bank_hint

    parsed = []
    for idx, r in enumerate(body, start=1):
        raw_date = cell(r, "date")
        d = _excel_date(raw_date) if fmt_ == "excel-serial" and raw_date else parse_date(raw_date, fmt_)
        if d is None:
            continue
        desc = " ".join(x for x in (cell(r, "description"), cell(r, "description2")) if x).strip() or "(no description)"
        bal = parse_amount(cell(r, "balance")) if "balance" in mapping else None
        dr, cr, amt = parse_amount(cell(r, "debit")), parse_amount(cell(r, "credit")), parse_amount(cell(r, "amount"))
        typ = cell(r, "type").upper()
        parsed.append({"row": idx, "date": d, "desc": desc, "dr": dr, "cr": cr, "amt": amt, "bal": bal, "type": typ,
                       "raw": ", ".join(c for c in r if c)})
    if not parsed:
        raise ValueError("No dated transaction rows found")
    if len(parsed) > 1 and parsed[0]["date"] > parsed[-1]["date"]:
        parsed.reverse()
        notes.append("Export was newest-first; re-ordered chronologically")

    def direction_for(p, convention: str) -> tuple[Decimal, str] | None:
        if p["dr"] or p["cr"]:
            if p["dr"] and abs(p["dr"]) > 0:
                return abs(p["dr"]), ("in" if p["dr"] < 0 else "out")
            return abs(p["cr"]), ("out" if p["cr"] < 0 else "in")
        if p["amt"] is None or p["amt"] == 0:
            return None
        if p["type"]:
            if re.search(r"\bDR\b|DEBIT|WITHDRAW|PURCHASE|CHARGE", p["type"]):
                return abs(p["amt"]), "out"
            if re.search(r"\bCR\b|CREDIT|DEPOSIT|PAYMENT|REFUND", p["type"]):
                return abs(p["amt"]), "in"
        neg_out = convention == "neg_out"
        return abs(p["amt"]), ("out" if (p["amt"] < 0) == neg_out else "in")

    def chain_score(convention: str, as_kind: str | None = None) -> int:
        k = as_kind or kind
        score, prev = 0, None
        for p in parsed:
            r = direction_for(p, convention)
            if r is None or p["bal"] is None:
                prev = p["bal"]
                continue
            a, dr_ = r
            d_ = (a if dr_ == "in" else -a) if k == "bank" else (a if dr_ == "out" else -a)
            if prev is not None and q(prev + d_) == p["bal"]:
                score += 1
            prev = p["bal"]
        return score

    convention = "neg_out"
    single = "amount" in mapping and "debit" not in mapping
    if single:
        if any(p["bal"] is not None for p in parsed):
            convention = max(("neg_out", "pos_out"), key=chain_score)
        elif kind == "credit_card":
            pays = [p["amt"] for p in parsed if p["amt"] is not None and re.search(r"PAYMENT|THANK|REFUND|CREDIT", p["desc"].upper())]
            if pays and sum(1 for a in pays if a < 0) > len(pays) / 2:
                convention = "pos_out"
        notes.append("Sign convention: " + ("negative amounts = money out" if convention == "neg_out" else "positive amounts = charges / money out"))
    if decide_by_chain and any(p["bal"] is not None for p in parsed) and not single:
        # Debit/Credit columns: a bank balance falls on debits, a card balance rises on them.
        if chain_score(convention, "credit_card") > chain_score(convention, "bank"):
            kind = "credit_card"
            notes.append("Identified as a credit-card account: the balance rises with debits (charges)")

    txns = []
    for p in parsed:
        r = direction_for(p, convention)
        if r is None:
            continue
        amount, direction = r
        txns.append({"page": None, "row": p["row"], "date": p["date"].isoformat(), "description": p["desc"],
                     "amount": str(amount), "direction": direction,
                     "balance": str(p["bal"]) if p["bal"] is not None else None, "raw_text": p["raw"]})

    opening = closing = None
    first, last = txns[0], txns[-1]
    if first["balance"] is not None:
        a = Decimal(first["amount"])
        d_ = (a if first["direction"] == "in" else -a) if kind == "bank" else (a if first["direction"] == "out" else -a)
        opening = str(q(Decimal(first["balance"]) - d_))
    if last["balance"] is not None:
        closing = last["balance"]
    tokens = re.split(r"[_\-. ]+", Path(filename).stem)
    last4 = next((t for t in reversed(tokens) if re.fullmatch(r"\d{4}", t) and not re.fullmatch(r"(19|20)\d\d", t)), None)
    if not last4:
        m = re.search(r"(?:account|acct|card|no\.?|number)[^0-9\n]{0,24}?(?:[*x•#]+\s*)?(\d[\d\s-]{2,})", preamble, re.I)
        digits = re.sub(r"\D", "", m.group(1)) if m else ""
        last4 = digits[-4:] if len(digits) >= 4 else None
    acct_words = {"chequing", "checking", "savings", "visa", "mastercard", "amex", "business"}
    acct_name = next((t.title() for t in tokens if t.lower() in acct_words), None)
    if not acct_name:
        m = re.search(r"((?:business |personal )?(?:chequing|checking|savings|visa|mastercard|credit card))", preamble, re.I)
        acct_name = m.group(1).title() if m else None
    # the first file-name word is an institution only in names like "lakeshore_chequing_4821_2026-11"
    looks_named = bool(last4 and last4 in tokens) or any(t.lower() in acct_words for t in tokens[1:])
    institution = tokens[0].title() if looks_named and tokens[0].isalpha() and tokens[0].lower() not in acct_words else None
    return {
        "document_type": "credit_card_statement" if kind == "credit_card" else "bank_statement",
        "legibility": "clear", "issuer": institution,
        "statement": {"account_holder": None, "account_name": acct_name, "account_last4": last4, "currency": "CAD",
                      "period_start": txns[0]["date"], "period_end": txns[-1]["date"], "opening_balance": opening,
                      "closing_balance": closing, "total_money_in": None, "total_money_out": None,
                      "balance_column_present": "balance" in mapping},
        "transactions": txns, "receipt": None, "notes": notes,
    }


# ---------------------------------------------------------------- AI extraction
def _prepare_image(data: bytes, fmt_: str) -> tuple[bytes, str, str | None]:
    """Downscale large phone photos (API limit 5 MB/image) and fix EXIF rotation when Pillow is available."""
    note = None
    try:
        from PIL import Image, ImageOps  # noqa: PLC0415
    except ImportError:
        if fmt_ not in IMAGE_TYPES:
            raise ValueError("TIFF/BMP images need Pillow - please upload PDF, JPG or PNG")
        return data, IMAGE_TYPES[fmt_], None
    if fmt_ in IMAGE_TYPES and len(data) <= 3_500_000:
        img = Image.open(io.BytesIO(data))
        if max(img.size) <= 2400:
            return data, IMAGE_TYPES[fmt_], None
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.thumbnail((2200, 2200))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    note = f"Image normalized to {img.size[0]}×{img.size[1]} JPEG for extraction"
    return buf.getvalue(), "image/jpeg", note


def ai_extract(llm: ClaudeClient, doc: Document, data: bytes, fmt_: str):
    if fmt_ == "pdf":
        pages = pdf_page_count(data)
        doc.pages = pages
        if pages > MAX_PDF_PAGES:
            raise ValueError(f"PDF has ~{pages} pages; the demo limit is {MAX_PDF_PAGES}")
        block = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.standard_b64encode(data).decode()}}
    else:
        img, media, note = _prepare_image(data, fmt_)
        if note:
            doc.notes.append(note)
        doc.pages = 1
        block = {"type": "image", "source": {"type": "base64", "media_type": media,
                                             "data": base64.standard_b64encode(img).decode()}}
    content = [block, {"type": "text", "text": f"File name: {doc.filename}\n{prompts.EXTRACT_INSTRUCTION}"}]
    return llm.json_call(stage="extract", action=f"Extract {doc.filename}", prompt_version=prompts.EXTRACT_VERSION,
                         model=llm.extract_model, effort=llm.extract_effort, system=prompts.EXTRACT_SYSTEM,
                         content=content, schema=prompts.EXTRACT_SCHEMA, max_tokens=64000)


def cached_sample_extraction(sha256: str) -> dict | None:
    p = SAMPLE_CACHE / f"{sha256}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


# ---------------------------------------------------------------- materialize
def _digits_last4(s: str | None) -> str:
    d = re.sub(r"\D", "", s or "")
    return d[-4:] if len(d) >= 4 else (d or "0000")


def is_sales_invoice(kind: str, issuer: str | None, bill_to: str | None, profile: dict) -> bool:
    """An invoice ISSUED by the business itself is a sale (AR), not a purchase (AP)."""
    if kind != "invoice" or not bill_to:
        return False
    business = merchants.normalize(profile.get("business_name") or "")[1]
    return bool(business) and merchants.similarity(merchants.normalize(issuer or "")[1], business) >= 0.8


def parse_any_table(rows: list[list[str]], filename: str) -> dict:
    """Route a CSV/XLSX to the right deterministic parser by its header row."""
    kind = sources.detect_table_kind(rows, filename)
    if kind == "processor_report":
        return sources.parse_processor_report(rows, filename, parse_date)
    if kind == "financial_statement":
        return sources.parse_financial_statement(rows, filename, parse_date)
    if kind == "gl_export":
        return sources.parse_gl_export(rows, filename, parse_date)
    return parse_table(rows, filename)


def materialize(run, doc: Document, ex: dict) -> None:
    """Turn an extraction dict into StatementAccount/Txn or Receipt objects on the run."""
    dt = ex.get("document_type", "other")
    doc.kind = dt
    doc.legibility = ex.get("legibility")
    doc.issuer = ex.get("issuer")
    doc.notes.extend(n for n in ex.get("notes") or [] if n)

    if dt in {"bank_statement", "credit_card_statement"}:
        st = ex.get("statement") or {}
        kind = "credit_card" if dt == "credit_card_statement" else "bank"
        last4 = _digits_last4(st.get("account_last4"))
        issuer = (ex.get("issuer") or "").strip()
        key = f"{kind}:{last4}"
        doc_sa = StatementAccount(
            key=key, kind=kind, institution=issuer, name=st.get("account_name") or "", last4=last4,
            currency=st.get("currency") or "CAD", opening_balance=parse_amount(st.get("opening_balance")),
            closing_balance=parse_amount(st.get("closing_balance")), period_start=parse_date(st.get("period_start")),
            period_end=parse_date(st.get("period_end")), doc_ids=[doc.id])
        run.doc_statements[doc.id] = doc_sa
        run.doc_printed_totals[doc.id] = {"total_money_in": parse_amount(st.get("total_money_in")),
                                          "total_money_out": parse_amount(st.get("total_money_out"))}
        sa = run.accounts.get(key)
        if sa is None:
            sa = StatementAccount(**{**doc_sa.__dict__, "doc_ids": [doc.id]})
            run.accounts[key] = sa
        else:  # second statement for the same account (another month, or the same one twice)
            sa.doc_ids.append(doc.id)
            if doc_sa.period_start and (sa.period_start is None or doc_sa.period_start < sa.period_start):
                sa.period_start, sa.opening_balance = doc_sa.period_start, doc_sa.opening_balance
            if doc_sa.period_end and (sa.period_end is None or doc_sa.period_end > sa.period_end):
                sa.period_end, sa.closing_balance = doc_sa.period_end, doc_sa.closing_balance
            sa.institution = sa.institution or doc_sa.institution
            sa.name = sa.name or doc_sa.name
        doc.account_key = key
        for i, t in enumerate(ex.get("transactions") or [], start=1):
            amount = parse_amount(t.get("amount"))
            d = parse_date(t.get("date"))
            if amount is None or d is None:
                doc.notes.append(f"Row {t.get('row', i)} skipped: unreadable amount or date ({t.get('raw_text', '')[:60]})")
                continue
            direction = t.get("direction", "out")
            if amount < 0:
                amount, direction = -amount, ("in" if direction == "out" else "out")
            name, mkey = merchants.normalize(t.get("description", ""))
            txn = Txn(id=run.next_id("T"), doc_id=doc.id, account_key=key, date=d,
                      description=(t.get("description") or "").strip(), amount=amount, direction=direction,
                      balance=parse_amount(t.get("balance")),
                      source=SourceRef(doc.id, t.get("page"), t.get("row") or i, t.get("raw_text") or ""),
                      merchant=name, merchant_key=mkey)
            run.txns.append(txn)
            doc.txn_ids.append(txn.id)

    elif dt in {"receipt", "invoice"}:
        r = ex.get("receipt") or {}
        name, mkey = merchants.normalize(r.get("merchant_name") or "Unknown merchant")
        lines = []
        for i, li in enumerate(r.get("line_items") or []):
            amt = parse_amount(li.get("amount"))
            if amt is None:
                continue
            lines.append(ReceiptLine(index=i, description=li.get("description") or "", amount=amt,
                                     quantity=li.get("quantity"), taxable=li.get("taxable")))
        taxes = []
        for t in r.get("taxes") or []:
            amt = parse_amount(t.get("amount"))
            if amt is None or amt == ZERO:
                continue
            rate = parse_amount(re.sub(r"[^0-9.]", "", t.get("rate") or "") or None)
            taxes.append(TaxLine(label=t.get("label") or "Tax", amount=amt, rate=rate))
        rec = Receipt(
            id=run.next_id("R"), doc_id=doc.id, doc_kind=dt, merchant=(r.get("merchant_name") or name).strip(),
            merchant_key=mkey, date=parse_date(r.get("date")), currency=r.get("currency") or "CAD",
            subtotal=parse_amount(r.get("subtotal")), taxes=taxes, tip=parse_amount(r.get("tip")),
            total=parse_amount(r.get("total")), payment_method=r.get("payment_method"),
            card_last4=_digits_last4(r.get("card_last4")) if r.get("card_last4") else None,
            supplier_tax_id=r.get("supplier_tax_id"), invoice_number=r.get("invoice_number"), lines=lines,
            source=SourceRef(doc.id, 1, None, r.get("merchant_address") or ""))
        if rec.total is None and rec.subtotal is not None:
            rec.total = q(rec.subtotal + sum((t.amount for t in taxes), ZERO) + (rec.tip or ZERO))
            doc.notes.append("Total not printed - computed from subtotal + tax")
        rec.due_date = parse_date(r.get("due_date"))
        if is_sales_invoice(dt, rec.merchant, r.get("bill_to"), run.profile):
            rec.doc_kind, rec.customer = "sales_invoice", (r.get("bill_to") or "Customer").strip().split("\n")[0]
            doc.kind = "sales_invoice"
            doc.notes.append(f"Issued BY {rec.merchant} to {rec.customer}: a sales invoice (accounts receivable), "
                             f"not a supplier bill")
        run.receipts.append(rec)
        doc.receipt_id = rec.id
    elif dt == "processor_report":
        sources.materialize_payouts(run, doc, ex, parse_date)
    elif dt == "financial_statement":
        sources.materialize_statement(run, doc, ex, parse_date)
    elif dt == "gl_export":
        sources.materialize_gl(run, doc, ex)
    else:
        doc.notes.append("Not a statement, receipt, invoice, payout report, financial statement or ledger export - "
                         "kept for reference only")
