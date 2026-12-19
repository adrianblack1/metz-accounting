#!/usr/bin/env python3
"""METZ accounting-AI demo server (Python standard library only).

    python3 server.py            # http://localhost:8000

The HTTP layer is intentionally thin and dependency-free so the demo runs anywhere;
the same `metz.pipeline` functions are what a FastAPI/queue worker would expose to the
NestJS backend in production. Optional: `pip install -r requirements.txt` for the
Claude SDK (needed to read PDFs/images and to categorize ambiguous items).
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

from metz import ENGINE_VERSION  # noqa: E402
from metz.coa import INDUSTRIES  # noqa: E402
from metz.llm import ClaudeClient  # noqa: E402
from metz.models import to_jsonable  # noqa: E402
from metz.pipeline import add_document, approve_coa, approve_entries, human_decision, process, regenerate_sol  # noqa: E402
from metz.sol import ask as ask_sol  # noqa: E402
from metz.store import MemoryStore, RateLimiter, Run, RunStore  # noqa: E402

def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name) or default))
    except ValueError:
        return default


MB = 1024 * 1024
LLM = ClaudeClient()
RUNS = RunStore(max_bytes=_env_int("METZ_MAX_STORED_MB", 150) * MB)
MEMORY = MemoryStore(ROOT / "data" / "memory.json")
ACCESS_CODE = os.getenv("DEMO_ACCESS_CODE", "")
MAX_FILES = 12
MAX_UPLOAD = max(1, _env_int("METZ_MAX_UPLOAD_MB", 32)) * MB  # all files in one analysis
MAX_FILE = min(15 * MB, MAX_UPLOAD)
MAX_BODY = MAX_UPLOAD * 4 // 3 + MB  # files arrive base64-encoded in JSON
MAX_CONCURRENT = max(1, _env_int("METZ_MAX_CONCURRENT_RUNS", 3))
RUN_LIMIT = RateLimiter(_env_int("METZ_RUNS_PER_HOUR", 0))  # new analyses per visitor per hour; 0 = no limit
ASK_LIMIT = RateLimiter(_env_int("METZ_QUESTIONS_PER_HOUR", 0))  # Ask-Sol questions / Sol regenerations per visitor
EVAL_CACHE: dict = {}
EVAL_LOCK = threading.Lock()
STATIC = ROOT / "static"
SAMPLES = ROOT / "samples"
CTYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
          ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
          ".jpeg": "image/jpeg", ".pdf": "application/pdf", ".csv": "text/csv; charset=utf-8", ".json": "application/json",
          ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".webp": "image/webp",
          ".gif": "image/gif", ".ico": "image/x-icon", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
RUN_PATH = re.compile(r"^/api/runs/([a-f0-9]{12})(?:/(.*))?$")
TENANT_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PROVINCES = {"ON", "BC", "AB", "QC", "NS", "NB", "NL", "PE", "MB", "SK", "YT", "NT", "NU"}


def sample_files() -> list[dict]:
    out = []
    for p in sorted(SAMPLES.glob("*")):
        if p.is_file() and p.suffix.lower() in {".pdf", ".png", ".jpg", ".csv", ".xlsx"}:
            out.append({"name": p.name, "size": p.stat().st_size})
    return out


def clean_profile(p: dict) -> dict:
    p = p or {}
    def s(k, n):
        return str(p.get(k) or "").strip()[:n]
    cap = p.get("cap_threshold", 2500)
    try:
        cap = max(0, min(100000, float(cap)))
    except (TypeError, ValueError):
        cap = 2500
    country = "US" if p.get("country") == "US" else "CA"
    prov = s("province", 2).upper()
    return {
        "business_name": s("business_name", 80),
        "industry": p.get("industry") if p.get("industry") in INDUSTRIES else "auto",
        "legal_structure": p.get("legal_structure") if p.get("legal_structure") in {"corporation", "sole_proprietor", "partnership"} else "corporation",
        "country": country,
        "province": prov if (country == "CA" and prov in PROVINCES) else ("ON" if country == "CA" else prov or "NY"),
        "gst_registered": bool(p.get("gst_registered", True)) if country == "CA" else False,
        "owner_name": s("owner_name", 60),
        "cap_threshold": cap,
        "locations": ", ".join(x.strip()[:30] for x in s("locations", 200).split(",") if x.strip())[:200],
        "allocation": "equal" if p.get("allocation") == "equal" else "sales",
        "supplier_research": p.get("supplier_research", True) is not False,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "metz-demo/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # concise access log
        sys.stderr.write(f"[{self.log_date_time_string()}] {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}\n")

    # ------------------------------------------------------------ helpers
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        extra = dict(extra or {})
        self.send_header("Cache-Control", extra.pop("Cache-Control", "no-store"))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(to_jsonable(obj)).encode(), "application/json")

    def _err(self, status: int, msg: str) -> None:
        self._json(status, {"error": msg})

    def _visitor(self) -> str:
        # Behind a hosting proxy (Render, DigitalOcean) the visitor's address is the first X-Forwarded-For
        # entry. A client can forge it, so the per-visitor limit is a courtesy; the daily AI budget is the
        # hard cap on spend.
        fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return fwd or self.client_address[0]

    def _tenant(self) -> str | None:
        t = self.headers.get("X-Tenant-Id", "")
        return t if TENANT_RE.match(t) else None

    def _authorized(self) -> bool:
        if not ACCESS_CODE:
            return True
        return hmac.compare_digest(self.headers.get("X-Access-Code", ""), ACCESS_CODE)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError(f"Upload too large (max {MAX_UPLOAD // MB} MB per analysis)")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def _static(self, base: Path, rel: str) -> None:
        target = (base / rel).resolve()
        if not str(target).startswith(str(base.resolve())) or not target.is_file() or "_extractions" in target.parts:
            return self._err(404, "Not found")
        extra = {}
        if base == SAMPLES:
            extra["Content-Disposition"] = f'inline; filename="{target.name}"'
        if target.suffix.lower() == ".woff2":
            extra["Cache-Control"] = "public, max-age=604800, immutable"
        self._send(200, target.read_bytes(), CTYPES.get(target.suffix.lower(), "application/octet-stream"), extra)

    def _guard(self) -> str | None:
        if not self._authorized():
            self._err(401, "Access code required")
            return None
        tenant = self._tenant()
        if tenant is None:
            self._err(400, "Missing X-Tenant-Id header")
            return None
        return tenant

    # ------------------------------------------------------------ GET
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        if path in {"/", "/index.html"}:
            return self._static(STATIC, "index.html")
        if path.startswith("/static/"):
            return self._static(STATIC, path[len("/static/"):])
        if path.startswith("/samples/"):
            return self._static(SAMPLES, path[len("/samples/"):])
        if path == "/api/config":
            return self._json(200, {"ai": LLM.describe(), "access_required": bool(ACCESS_CODE), "samples": sample_files(),
                                    "industries": INDUSTRIES, "engine": ENGINE_VERSION,
                                    "limits": {"max_files": MAX_FILES, "max_file_mb": MAX_FILE // MB,
                                               "max_upload_mb": MAX_UPLOAD // MB,
                                               "questions_per_hour": ASK_LIMIT.limit}})
        if path == "/api/health":
            return self._json(200, {"ok": True, "engine": ENGINE_VERSION, "ai_enabled": LLM.enabled})
        tenant = self._guard()
        if tenant is None:
            return
        if path == "/api/runs":
            return self._json(200, [{"id": r.id, "created_at": r.created_at, "status": r.status,
                                     "business": r.profile.get("business_name"), "documents": len(r.documents)}
                                    for r in RUNS.list(tenant)])
        if path == "/api/memory":
            return self._json(200, MEMORY.list(tenant))
        if path == "/api/eval":
            return self._json(200, _eval_report())
        m = RUN_PATH.match(path)
        if not m:
            return self._err(404, "Not found")
        run = RUNS.get(m.group(1), tenant)
        if run is None:
            return self._err(404, "Run not found")  # also returned for other tenants' runs
        sub = m.group(2) or ""
        if sub == "":
            since = parse_qs(url.query).get("since", [None])[0]
            if since is not None and since.isdigit() and int(since) == run.version and run.status in {"done", "error"}:
                return self._json(200, {"unchanged": True, "version": run.version})
            if run.status in {"queued", "running"}:
                return self._json(200, {"id": run.id, "status": run.status, "version": run.version, "stages": run.stages,
                                        "documents": [{"id": d.id, "filename": d.filename, "status": d.status, "kind": d.kind}
                                                      for d in run.documents],
                                        "ai_cost_usd": round(sum(e.cost_usd for e in run.audit), 4),
                                        "ai_calls": sum(1 for e in run.audit if e.model)})
            return self._json(200, run.snapshot())
        fm = re.match(r"^files/(D\d+)$", sub)
        if fm:
            doc = next((d for d in run.documents if d.id == fm.group(1)), None)
            if doc is None:
                return self._err(404, "File not found")
            ext = Path(doc.filename).suffix.lower()
            return self._send(200, run.files[doc.id], CTYPES.get(ext, doc.mime or "application/octet-stream"),
                              {"Content-Disposition": f'inline; filename="{doc.id}{ext}"'})
        if sub == "export":
            body = json.dumps(run.snapshot(), indent=1).encode()
            return self._send(200, body, "application/json",
                              {"Content-Disposition": f'attachment; filename="metz-run-{run.id}.json"'})
        return self._err(404, "Not found")

    # ------------------------------------------------------------ POST
    def do_POST(self):
        path = urlparse(self.path).path
        tenant = self._guard()
        if tenant is None:
            return
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as e:
            return self._err(400, str(e))
        try:
            if path == "/api/runs":
                return self._create_run(tenant, body)
            if path == "/api/memory/reset":
                return self._json(200, {"forgotten": MEMORY.forget(tenant)})
            m = RUN_PATH.match(path)
            if not m:
                return self._err(404, "Not found")
            run = RUNS.get(m.group(1), tenant)
            if run is None:
                return self._err(404, "Run not found")
            if run.status != "done":
                return self._err(409, "Run is not finished yet")
            sub = m.group(2) or ""
            user = str(body.get("user") or "Reviewer")[:40]
            if sub == "decisions":
                res = human_decision(run, MEMORY, str(body.get("txn_id")), str(body.get("account_code")),
                                     bool(body.get("remember")), user)
                return self._json(200, {**res, "version": run.version})
            if sub == "approve":
                if body.get("mode") == "high_confidence":
                    ids = [je.id for je in run.entries if je.status == "proposed" and je.confidence >= 0.9 and je.balanced]
                else:
                    ids = [str(x) for x in body.get("entry_ids") or []]
                approved, errors = approve_entries(run, ids, user)
                return self._json(200, {"approved": approved, "errors": errors, "version": run.version})
            if sub == "coa":
                codes = body.get("codes")
                n = approve_coa(run, None if codes is None else [str(c) for c in codes], user, body.get("rename"))
                return self._json(200, {"changed": n, "version": run.version})
            if sub in {"ask", "sol"}:
                wait = ASK_LIMIT.check(self._visitor())
                if wait:
                    return self._err(429, f"Question limit reached ({ASK_LIMIT.limit} per hour) - try again in about "
                                          f"{max(1, int(wait // 60))} minute(s)")
                if sub == "sol":
                    regenerate_sol(run, LLM)
                    return self._json(200, {"sol": to_jsonable(run.sol), "version": run.version})
                question = str(body.get("question") or "").strip()
                if len(question) < 3:
                    return self._err(400, "Ask a question about these books")
                with run.lock:
                    answer = ask_sol(run, LLM, question)
                    run.questions = (run.questions + [answer])[-20:]
                    run.version += 1
                return self._json(200, {"answer": to_jsonable(answer), "version": run.version})
            return self._err(404, "Not found")
        except ValueError as e:
            return self._err(400, str(e))

    def _create_run(self, tenant: str, body: dict):
        if RUNS.active() >= MAX_CONCURRENT:
            return self._err(429, "The demo server is busy processing other uploads - try again in a minute")
        files = body.get("files") or []
        samples = body.get("samples") or []
        if not files and not samples:
            return self._err(400, "Upload at least one document")
        if len(files) + len(samples) > MAX_FILES:
            return self._err(400, f"At most {MAX_FILES} documents per run")
        run = Run(tenant, clean_profile(body.get("profile")))
        allowed = {s["name"] for s in sample_files()}
        for name in samples:
            if name not in allowed:
                return self._err(400, f"Unknown sample {name}")
            add_document(run, name, (SAMPLES / name).read_bytes())
        total = 0
        for f in files:
            name = re.sub(r"[^\w.\- ()]", "_", str(f.get("name") or "upload"))[:120]
            try:
                data = base64.b64decode(f.get("data") or "", validate=True)
            except ValueError:
                return self._err(400, f"{name}: invalid file encoding")
            if not data:
                return self._err(400, f"{name} is empty")
            if len(data) > MAX_FILE:
                return self._err(400, f"{name} is larger than {MAX_FILE // MB} MB")
            total += len(data)
            if total > MAX_UPLOAD:
                return self._err(400, f"These files add up to more than {MAX_UPLOAD // MB} MB - split them across two analyses")
            add_document(run, name, data, str(f.get("type") or ""))
        wait = RUN_LIMIT.check(self._visitor())
        if wait:
            mins = max(1, round(wait / 60))
            return self._err(429, f"This demo allows {RUN_LIMIT.limit} analyses per hour from one place. "
                                  f"Try again in about {mins} minute{'s' if mins != 1 else ''}")
        RUNS.add(run)
        threading.Thread(target=process, args=(run, LLM, MEMORY), daemon=True).start()
        return self._json(202, {"run_id": run.id})


def _eval_report() -> dict:
    """The rules-only acceptance evaluation (deterministic, free); computed once per server start."""
    with EVAL_LOCK:
        if not EVAL_CACHE:
            from metz.evaluation import evaluate  # noqa: PLC0415
            rep = evaluate(None)
            EVAL_CACHE.update({k: v for k, v in rep.items() if k != "datasets"})
            EVAL_CACHE["datasets"] = {k: {kk: vv for kk, vv in v.items() if kk not in {"errors"}} | {"errors": v["errors"][:10]}
                                      for k, v in rep["datasets"].items()}
        return EVAL_CACHE


def main() -> None:
    port = int(os.getenv("PORT", "8000"))
    host = os.getenv("HOST", "0.0.0.0")
    srv = ThreadingHTTPServer((host, port), Handler)
    ai = LLM.describe()
    print(f"METZ accounting-AI demo · {ENGINE_VERSION}")
    print(f"  AI: {'ON - extract ' + ai['extract_model'] + ', classify ' + ai['classify_model'] if ai['enabled'] else 'OFF - ' + ai['reason']}")
    print(f"  Access code: {'required' if ACCESS_CODE else 'not set - anyone with the link can run analyses'}")
    budget = f"${LLM.daily_budget:,.2f} a day" if LLM.daily_budget else "no daily cap (set METZ_DAILY_AI_BUDGET_USD before going public)"
    per_hour = f"{RUN_LIMIT.limit} analyses per visitor per hour" if RUN_LIMIT.limit else "no per-visitor limit"
    print(f"  AI budget: {budget} · {per_hour}")
    print(f"  Open http://localhost:{port}")
    if ai["enabled"]:
        def _check() -> None:
            res = LLM.verify()
            mark = {"ok": "connected", "failed": "OFF", "unreachable": "warning"}.get(res["state"], "note")
            print(f"  Claude connection check: {mark} - {res['message']}", flush=True)
        threading.Thread(target=_check, name="claude-check", daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
