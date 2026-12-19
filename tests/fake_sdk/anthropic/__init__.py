"""A stand-in for the `anthropic` SDK used ONLY by the test-suite.

It mimics the small surface metz/llm.py uses (client.messages.stream / client.beta.messages.stream,
get_final_message, usage, typed errors) so the AI code paths - structured outputs, refusal
fallbacks, receipt line splits, guardrail vetoes, cost accounting - can be exercised offline.
Every request is recorded in CALLS so tests can assert on the exact parameters sent.

Extraction: replays the recorded extraction of a bundled sample (matched by the exact bytes sent).
Classification: keyword heuristics, with ONE deliberately wrong answer (an outgoing e-transfer
labelled as revenue) so tests can prove the guardrails veto bad AI output.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace

CALLS: list[dict] = []
REFUSE_NEXT = {"count": 0}


class APIError(Exception):
    def __init__(self, message="error", status_code=400):
        super().__init__(message)
        self.message, self.status_code = message, status_code


class APIStatusError(APIError):
    pass


class BadRequestError(APIStatusError):
    pass


class AuthenticationError(APIStatusError):
    pass


class PermissionDeniedError(APIStatusError):
    pass


class NotFoundError(APIStatusError):
    pass


class RateLimitError(APIStatusError):
    pass


class APIConnectionError(APIError):
    pass


_ROOT = Path(__file__).resolve().parents[3]
_EXTRACTIONS: dict[str, dict] | None = None
_LOCK = threading.Lock()


def _extraction_index() -> dict[str, dict]:
    """sha256 of the exact base64 payload metz sends -> recorded extraction."""
    global _EXTRACTIONS
    with _LOCK:
        if _EXTRACTIONS is None:
            _EXTRACTIONS = _build_index()
    return _EXTRACTIONS


def _build_index() -> dict[str, dict]:
    import sys
    sys.path.insert(0, str(_ROOT))
    from metz import ingest  # noqa: PLC0415
    index: dict[str, dict] = {}
    for f in sorted((_ROOT / "samples").iterdir()):
        if f.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg"}:
            continue
        data = f.read_bytes()
        cached = ingest.cached_sample_extraction(hashlib.sha256(data).hexdigest())
        if not cached:
            continue
        fmt_ = ingest.detect_format(f.name, data)
        payload = data if fmt_ == "pdf" else ingest._prepare_image(data, fmt_)[0]
        index[hashlib.sha256(base64.standard_b64encode(payload)).hexdigest()] = cached
    return index


def _coa(system: str) -> dict[str, str]:
    out = {}
    for line in system.splitlines():
        m = re.match(r"^(\d{4}) \| ([^|]+) \|", line)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def _code(coa: dict[str, str], *names: str) -> str:
    for n in names:
        for code, name in coa.items():
            if n.lower() in name.lower():
                return code
    raise AssertionError(f"no account like {names}")


LINE_RULES = [
    (r"espresso beans|milk|coffee", ("Coffee",), True, "Coffee and milk are resold as drinks: cost of goods sold."),
    (r"cups|wrap paper|lids|containers", ("Packaging",), True, "Single-use packaging consumed with each sale."),
    (r"towel|degreaser|gloves|sanitizer", ("Cleaning",), True, "Cleaning and hygiene supplies for the kitchen."),
    (r"kids|toy|household", ("Shareholder", "Drawings"), False, "Household/children's item - not a business expense."),
    (r"speaker", ("Small Tools",), True, "Small equipment for the café floor; owner should confirm business use."),
    (r"lunch|dinner|water|espresso x|meal", ("Meals",), True, "Restaurant meal."),
    (r".", ("Food Purchases",), True, "Food ingredient for the menu."),
]


def _classify(item: dict, coa: dict[str, str]) -> dict:
    base = {"id": item["id"], "evidence": [], "alternative_account_code": None, "needs_human": False,
            "question_for_owner": None, "new_account": None, "line_items": []}
    d = (item.get("description") or item.get("merchant") or "").upper()
    if item["kind"] == "receipt":
        lines, totals = [], {}
        for ln in item["lines"]:
            for pat, names, biz, why in LINE_RULES:
                if re.search(pat, ln["description"], re.I):
                    code = _code(coa, *names)
                    lines.append({"index": ln["index"], "account_code": code, "business_use": biz, "reasoning": why})
                    totals[code] = totals.get(code, 0) + float(ln["amount"])
                    break
        top = max(totals, key=totals.get)
        return {**base, "account_code": top, "nature": "cost_of_goods_sold" if top.startswith("5") else "operating_expense",
                "confidence": 0.9, "reasoning": f"Line items from {item['merchant']} were coded individually.",
                "evidence": [f"{len(lines)} line items"], "line_items": lines}
    if "BREWTECH" in d:
        return {**base, "account_code": _code(coa, "Equipment"), "nature": "asset_purchase", "confidence": 0.9,
                "reasoning": "Commercial espresso equipment supplier; amount above the capitalization threshold."}
    if "ATM" in d:
        return {**base, "account_code": _code(coa, "Petty Cash"), "nature": "internal_transfer", "confidence": 0.55,
                "needs_human": True, "question_for_owner": "What was the $200 cash withdrawal used for?",
                "reasoning": "Cash withdrawal - purpose unknown."}
    if "MORALES" in d:  # deliberately wrong: guardrails must veto money-out booked as revenue
        return {**base, "account_code": _code(coa, "Sales"), "nature": "revenue", "confidence": 0.9,
                "reasoning": "E-transfer (deliberately wrong test answer)."}
    if "NETFLIX" in d:
        return {**base, "account_code": _code(coa, "Shareholder", "Drawings"), "nature": "owner_draw_personal",
                "confidence": 0.86, "reasoning": "Streaming subscription - typically personal."}
    if "AMZN" in d:
        return {**base, "account_code": _code(coa, "Office Supplies"), "nature": "operating_expense", "confidence": 0.7,
                "alternative_account_code": _code(coa, "Small Tools"), "reasoning": "Amazon marketplace - item unknown."}
    return {**base, "account_code": _code(coa, "Suspense"), "nature": "unknown", "confidence": 0.3, "needs_human": True,
            "question_for_owner": "What was this payment for?", "reasoning": "Not enough information."}


def _respond(params: dict) -> SimpleNamespace:
    schema = params["output_config"]["format"]["schema"]
    system = params["system"][0]["text"]
    content = params["messages"][0]["content"]
    if "results" in schema["properties"]:
        text = next(b["text"] for b in content if b["type"] == "text")
        items = json.loads(text.split("\n", 1)[1])
        coa = _coa(system)
        out = {"results": [_classify(it, coa) for it in items]}
    else:
        block = next(b for b in content if b["type"] in {"document", "image"})
        key = hashlib.sha256(block["source"]["data"].encode()).hexdigest()
        out = _extraction_index().get(key)
        if out is None:
            raise BadRequestError("fake SDK: unknown document (only bundled samples are replayed)")
    body = json.dumps(out)
    stop = "end_turn"
    if REFUSE_NEXT["count"] > 0:
        REFUSE_NEXT["count"] -= 1
        stop, body = "refusal", ""
    return SimpleNamespace(
        stop_reason=stop, model=params["model"], _request_id="req_fake",
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=body)] if body else [],
        usage=SimpleNamespace(input_tokens=len(json.dumps(params["messages"])) // 40 + len(system) // 4,
                              output_tokens=len(body) // 4 + 900, cache_creation_input_tokens=0,
                              cache_read_input_tokens=0),
    )


class _Stream:
    def __init__(self, params):
        self.params = params

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return _respond(self.params)


class _Messages:
    def __init__(self, beta: bool):
        self.beta = beta

    def stream(self, **params):
        for banned in ("thinking", "temperature", "top_p", "top_k", "tool_choice"):
            if banned in params:
                raise BadRequestError(f"fake SDK: '{banned}' is not accepted on this model")
        if self.beta:
            assert params.pop("betas") == ["server-side-fallback-2026-07-01"]
            assert params.pop("fallbacks") == "default"
        with _LOCK:
            CALLS.append({"beta": self.beta, **params})
        return _Stream(params)


MODELS_ERROR = {"error": None}  # set to an exception instance to make models.retrieve fail
if os.getenv("FAKE_ANTHROPIC_REJECT_KEY") == "1":  # lets a manual server test show the rejected-key path
    MODELS_ERROR["error"] = AuthenticationError("invalid x-api-key", 401)


class _Models:
    def retrieve(self, model_id, **_):
        if MODELS_ERROR["error"] is not None:
            raise MODELS_ERROR["error"]
        return SimpleNamespace(id=model_id, type="model")


class Anthropic:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.messages = _Messages(beta=False)
        self.beta = SimpleNamespace(messages=_Messages(beta=True))
        self.models = _Models()

    def with_options(self, **kwargs):
        return self
