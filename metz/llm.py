"""Claude API wrapper: structured JSON outputs, cost accounting, audit events.

* Uses the official `anthropic` SDK (installed via requirements.txt). If the SDK or
  credentials are missing the system runs in rules-only mode and routes everything
  the rules cannot decide to human review - it never guesses.
* Every call is recorded as an AuditEvent: model, prompt version, input hash,
  tokens, cost, latency and request id.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from .models import AuditEvent, now_iso

# USD per million tokens (input, output). Thinking tokens are billed as output.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5": (5.00, 25.00),
    "claude-sonnet-5": (2.00, 10.00),
}
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}
WEB_SEARCH_USD = 0.01  # $10 per 1,000 searches, on top of tokens


class LLMError(Exception):
    pass


class LLMUnavailable(LLMError):
    pass


def cost_usd(model: str, tokens_in: int, tokens_out: int, cache_write: int = 0, cache_read: int = 0) -> float:
    pin, pout = PRICES.get(model, (4.00, 20.00))
    return round((tokens_in * pin + cache_write * pin * 1.25 + cache_read * pin * 0.10 + tokens_out * pout) / 1e6, 6)


def _hash_content(system: str, content: list) -> str:
    h = hashlib.sha256(system.encode())
    for block in content:
        if block.get("type") == "text":
            h.update(block["text"].encode())
        else:
            h.update(block.get("source", {}).get("data", "")[:4096].encode())
            h.update(str(len(block.get("source", {}).get("data", ""))).encode())
    return h.hexdigest()[:12]


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name) or default))
    except ValueError:
        return default


def _utc_day() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _signed_in_with_ant() -> bool:
    """True if `ant auth login` left a profile on this machine. Only checks that a credentials file
    exists in the CLI's store (ANTHROPIC_CONFIG_DIR, %APPDATA%\\Anthropic on Windows,
    ~/.config/anthropic elsewhere); the file itself is never opened."""
    dirs = []
    for var, sub in (("ANTHROPIC_CONFIG_DIR", ""), ("APPDATA", "Anthropic"), ("XDG_CONFIG_HOME", "anthropic")):
        if os.getenv(var):
            dirs.append(Path(os.environ[var]) / sub if sub else Path(os.environ[var]))
    dirs.append(Path.home() / ".config" / "anthropic")
    for d in dirs:
        try:
            if any((d / "credentials").glob("*.json")):
                return True
        except OSError:
            continue
    return False


class ClaudeClient:
    def __init__(self) -> None:
        self.extract_model = os.getenv("METZ_EXTRACT_MODEL", "claude-opus-5-5")
        self.classify_model = os.getenv("METZ_CLASSIFY_MODEL", "claude-opus-5-5")
        self.extract_effort = os.getenv("METZ_EXTRACT_EFFORT", "medium")
        self.classify_effort = os.getenv("METZ_CLASSIFY_EFFORT", "medium")
        self.analysis_model = os.getenv("METZ_ANALYSIS_MODEL", self.classify_model)
        self.analysis_effort = os.getenv("METZ_ANALYSIS_EFFORT", "medium")
        self.use_fallbacks = os.getenv("METZ_REFUSAL_FALLBACKS", "1") != "0"
        self._lock = threading.Lock()
        self._client = None
        self._sdk = None
        self.reason = ""
        # Public deployments: once a UTC day's AI spend reaches this, new work runs on rules only.
        self.daily_budget = _env_float("METZ_DAILY_AI_BUDGET_USD", 0.0)  # 0 = no cap
        self._spend_day, self._spent = _utc_day(), 0.0
        self.check = {"state": "off", "message": ""}
        if os.getenv("METZ_DISABLE_AI") == "1":
            self.reason = "AI disabled by METZ_DISABLE_AI=1"
            return
        try:
            import anthropic  # noqa: PLC0415
        except ImportError:
            self.reason = "The 'anthropic' package is not installed (pip install -r requirements.txt)"
            return
        has_creds = bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
                         or os.getenv("ANTHROPIC_PROFILE") or _signed_in_with_ant())
        if not has_creds:
            self.reason = "No Claude credentials: run `ant auth login`, or set ANTHROPIC_API_KEY in .env"
            return
        self._sdk = anthropic
        self._client = anthropic.Anthropic(max_retries=3, timeout=600.0)
        self.check = {"state": "pending", "message": "Connection not checked yet"}

    @property
    def reason(self) -> str:
        if self._client is not None and self.budget_used_up():
            return (f"Today's AI budget (${self.daily_budget:,.2f}) is used up, so new work runs on rules only. "
                    "It resets at 00:00 UTC")
        return self._reason

    @reason.setter
    def reason(self, value: str) -> None:
        self._reason = value

    @property
    def enabled(self) -> bool:
        return self._client is not None and not self.budget_used_up()

    def spent_today(self) -> float:
        with self._lock:
            if self._spend_day != _utc_day():
                self._spend_day, self._spent = _utc_day(), 0.0
            return self._spent

    def budget_used_up(self) -> bool:
        return self.daily_budget > 0 and self.spent_today() >= self.daily_budget

    def _record_spend(self, usd: float) -> None:
        self.spent_today()  # roll the day over first
        with self._lock:
            self._spent += usd

    def describe(self) -> dict:
        out = {"enabled": self.enabled, "reason": self.reason, "check": dict(self.check), "extract_model": self.extract_model,
               "classify_model": self.classify_model, "extract_effort": self.extract_effort,
               "classify_effort": self.classify_effort}
        if self.daily_budget > 0:
            out["budget"] = {"daily_usd": self.daily_budget, "spent_usd": round(self.spent_today(), 4)}
        return out

    def verify(self) -> dict:
        """Confirm the credentials and models with the free Models API (no tokens billed).

        Rejected credentials or an unavailable model switch the server to rules-only mode with the
        reason shown in the UI, instead of failing halfway through a run. A network problem keeps AI
        on (it may be temporary) but is reported."""
        if not self.enabled:
            return dict(self.check)
        sdk = self._sdk
        try:
            probe = self._client.with_options(timeout=15.0, max_retries=1)
            for model in dict.fromkeys([self.extract_model, self.classify_model]):
                probe.models.retrieve(model)
            self.check = {"state": "ok", "message": "Credentials and models verified"}
        except sdk.AuthenticationError:
            self._disable("Claude rejected the credentials (401). Check ANTHROPIC_API_KEY, or run `ant auth login` again")
        except sdk.PermissionDeniedError:
            self._disable("These credentials are not allowed to use the Claude API (403). Check the key's workspace in the Claude Console")
        except sdk.NotFoundError:
            self._disable(f"A configured model is not available to this account ({self.extract_model} / {self.classify_model}). "
                          "Change METZ_EXTRACT_MODEL / METZ_CLASSIFY_MODEL")
        except sdk.APIConnectionError:
            self.check = {"state": "unreachable", "message": "Cannot reach the Claude API. Check the internet connection, proxy or firewall"}
        except TypeError as e:  # the SDK found no usable credential
            self._disable(f"The SDK found no usable Claude credential ({e}). Run `ant auth status`, or set ANTHROPIC_API_KEY; "
                          "if you signed in with ant, update the SDK: pip install -U anthropic")
        except Exception as e:  # noqa: BLE001 - an unknown check result must not stop the server
            self.check = {"state": "unknown", "message": f"Connection check inconclusive: {type(e).__name__}"}
        return dict(self.check)

    def _disable(self, reason: str) -> None:
        self._client = None
        self.reason = reason
        self.check = {"state": "failed", "message": reason}

    # ------------------------------------------------------------------
    def json_call(self, *, stage: str, action: str, prompt_version: str, model: str, effort: str, system: str,
                  content: list, schema: dict, max_tokens: int = 32000) -> tuple[dict, AuditEvent]:
        if not self.enabled:
            raise LLMUnavailable(self.reason)
        params = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        }
        input_hash = _hash_content(system, content)
        t0 = time.time()
        msg = self._call(params)
        latency = int((time.time() - t0) * 1000)
        u = msg.usage
        tin, tout = int(u.input_tokens or 0), int(u.output_tokens or 0)
        cw = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
        cr = int(getattr(u, "cache_read_input_tokens", 0) or 0)
        served_by = getattr(msg, "model", model) or model
        cost = cost_usd(served_by, tin, tout, cw, cr)
        self._record_spend(cost)  # refused or truncated calls are billed too

        if msg.stop_reason == "refusal":
            raise LLMError("The model declined this request (refusal) - routed to human review")
        if msg.stop_reason == "max_tokens":
            raise LLMError("Model output was truncated (max_tokens) - document too large for a single pass")
        text = next((b.text for b in msg.content if getattr(b, "type", None) == "text"), None)
        if not text:
            raise LLMError("Model returned no JSON text block")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError(f"Model returned invalid JSON: {e}") from e

        event = AuditEvent(
            ts=now_iso(), stage=stage, actor=served_by, action=action,
            detail=f"stop_reason={msg.stop_reason}; effort={effort}", model=served_by,
            prompt_version=prompt_version, input_hash=input_hash, tokens_in=tin + cw + cr, tokens_out=tout,
            cache_read=cr, cost_usd=cost, latency_ms=latency,
            request_id=getattr(msg, "_request_id", None),
        )
        return data, event

    def research_call(self, *, stage: str, action: str, prompt_version: str, model: str, system: str, question: str,
                      max_uses: int = 3, blocked_domains: list[str] | None = None) -> tuple[str, list[dict], int, AuditEvent]:
        """One web-search-grounded text answer (no structured output: search results carry citations).

        Returns (text, sources, searches, event). Server-tool errors come back inside the result
        block (HTTP 200), so they are reported as 'no sources' instead of raising."""
        if not self.enabled:
            raise LLMUnavailable(self.reason)
        tool = {"type": "web_search_20260318", "name": "web_search", "max_uses": max_uses}
        if blocked_domains:
            tool["blocked_domains"] = blocked_domains
        messages = [{"role": "user", "content": question}]
        params = {"model": model, "max_tokens": 4000, "tools": [tool], "output_config": {"effort": "low"},
                  "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]}
        t0 = time.time()
        tin = tout = cw = cr = searches = 0
        texts, sources, errors = [], [], []
        msg = None
        for _ in range(4):  # pause_turn: resend the conversation so the server can continue
            msg = self._call({**params, "messages": messages})
            u = msg.usage
            tin += int(u.input_tokens or 0)
            tout += int(u.output_tokens or 0)
            cw += int(getattr(u, "cache_creation_input_tokens", 0) or 0)
            cr += int(getattr(u, "cache_read_input_tokens", 0) or 0)
            stu = getattr(u, "server_tool_use", None)
            searches += int(getattr(stu, "web_search_requests", 0) or 0) if stu else 0
            for b in msg.content:
                typ = getattr(b, "type", None)
                if typ == "text":
                    texts.append(b.text)
                    for c in getattr(b, "citations", None) or []:
                        url = getattr(c, "url", None)
                        if url and all(s["url"] != url for s in sources):
                            sources.append({"url": url, "title": getattr(c, "title", "") or url})
                elif typ == "web_search_tool_result":
                    content = getattr(b, "content", None)
                    if isinstance(content, list):
                        for r in content[:5]:
                            url = getattr(r, "url", None)
                            if url and all(s["url"] != url for s in sources):
                                sources.append({"url": url, "title": getattr(r, "title", "") or url})
                    elif content is not None:
                        errors.append(str(getattr(content, "error_code", "search_error")))
            if msg.stop_reason != "pause_turn":
                break
            messages = [messages[0], {"role": "assistant", "content": msg.content}]
        served_by = getattr(msg, "model", model) or model
        cost = round(cost_usd(served_by, tin, tout, cw, cr) + searches * WEB_SEARCH_USD, 6)
        self._record_spend(cost)
        if msg.stop_reason == "refusal":
            raise LLMError("The model declined this request (refusal)")
        event = AuditEvent(
            ts=now_iso(), stage=stage, actor=served_by, action=action,
            detail=f"web searches={searches}" + (f"; search errors: {', '.join(errors)}" if errors else ""),
            model=served_by, prompt_version=prompt_version, input_hash=_hash_content(system, [{"type": "text", "text": question}]),
            tokens_in=tin + cw + cr, tokens_out=tout, cache_read=cr, cost_usd=cost,
            latency_ms=int((time.time() - t0) * 1000), request_id=getattr(msg, "_request_id", None))
        return "\n".join(t.strip() for t in texts if t.strip()), sources[:6], searches, event

    def _call(self, params: dict):
        sdk = self._sdk
        try:
            if self.use_fallbacks and params["model"] in FALLBACK_MODELS:
                try:
                    # Server-side refusal fallback: if a safety classifier declines, the API
                    # re-runs the request on a fallback model inside the same call.
                    with self._client.beta.messages.stream(
                        **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                    ) as stream:
                        return stream.get_final_message()
                except (TypeError, sdk.BadRequestError) as e:
                    if isinstance(e, sdk.BadRequestError) and "fallback" not in str(e).lower():
                        raise
                    with self._lock:
                        self.use_fallbacks = False  # SDK/account without fallbacks: use the standard endpoint
            with self._client.messages.stream(**params) as stream:
                return stream.get_final_message()
        except TypeError as e:
            raise LLMError(f"The installed anthropic SDK does not accept this request ({e}) - run: pip install -U anthropic") from e
        except sdk.AuthenticationError as e:
            raise LLMError("Claude rejected the API key (authentication error)") from e
        except sdk.PermissionDeniedError as e:
            raise LLMError("API key lacks permission for this model") from e
        except sdk.NotFoundError as e:
            raise LLMError(f"Model not found: {params['model']}") from e
        except sdk.RateLimitError as e:
            raise LLMError("Rate limited by the Claude API after retries - try again shortly") from e
        except sdk.BadRequestError as e:
            raise LLMError(f"Claude API rejected the request: {getattr(e, 'message', e)}") from e
        except sdk.APIStatusError as e:
            raise LLMError(f"Claude API error {e.status_code}: {getattr(e, 'message', e)}") from e
        except sdk.APIConnectionError as e:
            raise LLMError("Could not reach the Claude API (network)") from e
