"""Engine tests - stdlib unittest, no network, no API key.

    python3 -m unittest discover -s tests -v

The AI path is exercised with tests/fake_sdk (a stand-in for the `anthropic` package that
records every request), so the structured-output request shape, refusal-fallback
parameters, receipt line splits and guardrail vetoes are all covered offline.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from metz.llm import ClaudeClient  # noqa: E402
from metz.merchants import normalize  # noqa: E402
from metz.money import allocate, parse_amount  # noqa: E402
from metz.pipeline import add_document, approve_entries, human_decision, process  # noqa: E402
from metz.store import MemoryStore, Run, RunStore  # noqa: E402

SAMPLES = ROOT / "samples"
FULL_SET = ["lakeshore_chequing_4821_2026-11.pdf", "lakeshore_visa_3307_2026-11.pdf",
            "receipt_harbourview_2026-11-08.png", "invoice_northgate_NFS-55812.png",
            "receipt_gilded_fork_2026-11-20.jpg"]
PROFILE = {"business_name": "Northside Café Inc.", "owner_name": "Priya Shah", "industry": "auto",
           "legal_structure": "corporation", "country": "CA", "province": "ON", "gst_registered": True,
           "cap_threshold": 2500}


def offline_llm() -> ClaudeClient:
    os.environ["METZ_DISABLE_AI"] = "1"
    try:
        return ClaudeClient()
    finally:
        del os.environ["METZ_DISABLE_AI"]


def run_docs(docs: list[tuple[str, bytes]], llm: ClaudeClient | None = None, profile: dict | None = None,
             memory: MemoryStore | None = None) -> Run:
    run = Run("tenant-a", dict(profile or PROFILE))
    for name, data in docs:
        add_document(run, name, data)
    process(run, llm or offline_llm(), memory or MemoryStore(Path(tempfile.mkdtemp()) / "memory.json"))
    return run


def samples(*names: str) -> list[tuple[str, bytes]]:
    return [(n, (SAMPLES / n).read_bytes()) for n in names]


def csv_doc(rows: list[str], name: str = "testbank_chequing_5555_2026-11.csv") -> tuple[str, bytes]:
    return name, ("Date,Description,Withdrawals,Deposits,Balance\n" + "\n".join(rows) + "\n").encode()


def by_desc(run: Run, needle: str):
    return next(t for t in run.txns if needle in t.description)


class MoneyTests(unittest.TestCase):
    def test_parse_amount_formats(self):
        self.assertEqual(parse_amount("$1,234.50"), Decimal("1234.50"))
        self.assertEqual(parse_amount("(45.10)"), Decimal("-45.10"))
        self.assertEqual(parse_amount("45.10-"), Decimal("-45.10"))
        self.assertIsNone(parse_amount(""))

    def test_allocate_sums_to_the_cent(self):
        parts = allocate(Decimal("10.00"), [Decimal("1"), Decimal("1"), Decimal("1")])
        self.assertEqual(sum(parts), Decimal("10.00"))
        self.assertEqual(sorted(parts), [Decimal("3.33"), Decimal("3.33"), Decimal("3.34")])

    def test_merchant_key_keeps_payee_for_transfers(self):
        self.assertEqual(normalize("E-TRANSFER TO J MORALES")[1], "E-TRANSFER TO J MORALES")
        self.assertEqual(normalize("PAD SYSCO TORONTO INV 88213")[1], "SYSCO TORONTO INV")


class VerificationTests(unittest.TestCase):
    def test_balance_break_is_caught_not_hidden(self):
        run = run_docs([csv_doc([
            "2026-11-02,SQUARE CANADA DEPOSIT SQ1,,1000.00,6000.00",
            "2026-11-03,ROGERS BUSINESS INTERNET,129.95,,5870.05",
            "2026-11-04,TORONTO HYDRO PAD,386.42,,5492.63",  # should be 5483.63 (off by 9.00)
            "2026-11-05,ENBRIDGE GAS PAD,100.00,,5392.63",
        ])])
        checks = run.documents[0].checks
        self.assertTrue(any(c.status == "fail" for c in checks), [c.__dict__ for c in checks])
        self.assertTrue(any(f.category in {"verification", "extraction"} for f in run.findings))

    def test_csv_is_parsed_without_ai(self):
        run = run_docs(samples("lakeshore_chequing_4821_2026-11.csv"))
        self.assertEqual(run.status, "done")
        self.assertIn("deterministic", run.documents[0].method)
        self.assertEqual(sum(1 for e in run.audit if e.model), 0)
        self.assertTrue(all(r["reconciled"] for r in run.recon))


    def test_debit_credit_export_is_read_as_a_bank_account(self):
        run = run_docs([("debit_credit.csv", b"Posted Date,Payee,Debit,Credit,Running Balance\n"
                         b"2026-11-01,Home Depot #4021,245.10,,4754.90\n2026-11-02,Client payment - Acme Ltd,,3200.00,7954.90\n")])
        self.assertEqual(run.documents[0].kind, "bank_statement")
        self.assertEqual([t.direction for t in run.txns], ["out", "in"])
        self.assertTrue(all(r["reconciled"] for r in run.recon))

    def test_card_export_without_hints_is_identified_by_its_balance(self):
        run = run_docs([("statement_export.csv", b"Date,Description,Debit,Credit,Balance\n2026-11-01,GOOGLE *ADS,150.00,,650.00\n"
                         b"2026-11-03,PAYMENT THANK YOU,,500.00,150.00\n2026-11-04,STAPLES 123,42.10,,192.10\n")])
        self.assertEqual(run.documents[0].kind, "credit_card_statement")
        self.assertTrue(all(r["reconciled"] for r in run.recon))
        payment = by_desc(run, "PAYMENT THANK YOU")
        self.assertNotEqual(run.chart.type_of(payment.decision.account_code), "revenue")


class AccountingRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = run_docs([csv_doc([
            "2026-11-02,SQUARE CANADA DEPOSIT SQ1,,1000.00,6000.00",
            "2026-11-03,BDC LOAN ADVANCE,,20000.00,26000.00",
            "2026-11-04,E-TRANSFER FROM PRIYA SHAH,,5000.00,31000.00",
            "2026-11-05,BREWTECH EQUIPMENT LTD,3451.50,,27548.50",
            "2026-11-06,ONLINE TRANSFER TO SAVINGS 7710,2000.00,,25548.50",
            "2026-11-07,MONTHLY ACCOUNT FEE,25.00,,25523.50",
        ])])

    def code(self, needle):
        return self.res.txn(by_desc(self.res, needle).id).decision.account_code

    def name(self, needle):
        return self.res.chart.name(self.code(needle))

    def test_processor_payout_goes_to_clearing_not_sales(self):
        self.assertIn("Clearing", self.name("SQUARE"))

    def test_loan_advance_is_a_liability_never_revenue(self):
        self.assertEqual(self.res.chart.type_of(self.code("BDC LOAN")), "liability")

    def test_owner_money_goes_to_shareholder_for_a_corporation(self):
        self.assertIn("Shareholder", self.name("PRIYA SHAH"))

    def test_equipment_above_threshold_is_capitalized_and_reviewed(self):
        t = by_desc(self.res, "BREWTECH")
        self.assertEqual(self.res.chart.type_of(t.decision.account_code), "asset")
        self.assertTrue(t.decision.needs_review)

    def test_no_revenue_recognized_from_financing_or_transfers(self):
        revenue = [t for t in self.res.txns if t.decision and self.res.chart.type_of(t.decision.account_code) == "revenue"]
        self.assertEqual(revenue, [])

    def test_every_entry_balances(self):
        self.assertTrue(self.res.entries)
        self.assertTrue(all(je.balanced for je in self.res.entries))


class SampleRunTests(unittest.TestCase):
    """Full offline run on the bundled sample set (recorded extractions replayed)."""

    @classmethod
    def setUpClass(cls):
        cls.res = run_docs(samples(*FULL_SET))

    def test_completes_balanced_and_reconciled(self):
        r = self.res
        self.assertEqual(r.status, "done", r.error)
        self.assertTrue(all(je.balanced for je in r.entries))
        self.assertTrue(r.tb["balanced"])
        self.assertEqual(len(r.recon), 2)
        self.assertTrue(all(x["reconciled"] for x in r.recon))

    def test_traps_are_caught(self):
        r = self.res
        dup = [t for t in r.txns if "possible_duplicate" in t.flags]
        self.assertEqual(len(dup), 1)
        self.assertTrue(dup[0].decision.needs_review)
        self.assertEqual(len([t for t in r.txns if t.status == "transfer_mirror"]), 1)  # Visa payment pair
        self.assertEqual(len([x for x in r.receipts if x.matched_txn_id]), 2)
        self.assertEqual(r.industry["key"], "cafe_restaurant")

    def test_ai_offline_never_guesses(self):
        for t in self.res.txns:
            if t.decision and t.decision.method == "fallback":
                self.assertEqual(t.decision.account_code, self.res.chart.roles["suspense"])
                self.assertTrue(t.decision.needs_review)

    def test_suspense_entries_cannot_be_approved(self):
        sus = self.res.chart.roles["suspense"]
        je = next(j for j in self.res.entries if any(ln.account_code == sus for ln in j.lines))
        approved, errors = approve_entries(self.res, [je.id], "tester")
        self.assertEqual(approved, [])
        self.assertTrue(errors)

    def test_humans_are_held_to_the_same_guardrails(self):
        owner = by_desc(self.res, "E-TRANSFER FROM PRIYA SHAH")
        revenue = next(a.code for a in self.res.chart.sorted_accounts() if a.type == "revenue")
        with self.assertRaises(ValueError):
            human_decision(self.res, MemoryStore(Path(tempfile.mkdtemp()) / "m.json"), owner.id, revenue, False, "tester")


class TenantAndMemoryTests(unittest.TestCase):
    def test_runs_are_tenant_isolated(self):
        store = RunStore()
        run = Run("tenant-a", dict(PROFILE))
        store.add(run)
        self.assertIs(store.get(run.id, "tenant-a"), run)
        self.assertIsNone(store.get(run.id, "tenant-b"))
        self.assertEqual(store.list("tenant-b"), [])

    def test_learned_decision_is_reused_without_ai(self):
        mem = MemoryStore(Path(tempfile.mkdtemp()) / "memory.json")
        rows = ["2026-11-02,E-TRANSFER TO J MORALES,650.00,,5350.00", "2026-11-03,ROGERS BUSINESS INTERNET,100.00,,5250.00"]
        first = run_docs([csv_doc(["2026-11-01,SQUARE CANADA DEPOSIT SQ1,,1000.00,6000.00"] + rows)], memory=mem)
        t = by_desc(first, "MORALES")
        wages = next(a.code for a in first.chart.sorted_accounts() if "Wages" in a.name)
        human_decision(first, mem, t.id, wages, True, "tester")
        self.assertEqual(mem.list("tenant-a")[0]["account_code"], wages)
        second = run_docs([csv_doc(["2026-12-01,SQUARE CANADA DEPOSIT SQ9,,1000.00,6000.00",
                                    "2026-12-02,E-TRANSFER TO J MORALES,650.00,,5350.00"],
                                   name="testbank_chequing_5555_2026-12.csv")], memory=mem)
        d = by_desc(second, "MORALES").decision
        self.assertEqual((d.method, d.account_code), ("memory", wages))
        self.assertIsNone(mem.lookup("tenant-b", "E-TRANSFER TO J MORALES", "out"))


class AIPathTests(unittest.TestCase):
    """Claude path with the fake SDK: request shape, receipts, guardrails, refusals."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tests" / "fake_sdk"))
        import anthropic  # the fake
        cls.sdk = anthropic
        cls.sdk.CALLS.clear()
        os.environ["ANTHROPIC_API_KEY"] = "test-key-not-real"
        try:
            cls.llm = ClaudeClient()
        finally:
            del os.environ["ANTHROPIC_API_KEY"]
        assert cls.llm.enabled, cls.llm.reason
        cls.res = run_docs(samples(*FULL_SET), llm=cls.llm)
        cls.calls = list(cls.sdk.CALLS)

    def test_requests_use_structured_outputs_and_refusal_fallbacks(self):
        self.assertEqual(len(self.calls), 7)  # 5 extractions + 1 categorization batch + 1 Sol analysis
        sol_calls = [c for c in self.calls if "headline" in c["output_config"]["format"]["schema"]["properties"]]
        self.assertEqual(len(sol_calls), 1)
        for c in self.calls:
            self.assertTrue(c["beta"])
            self.assertEqual(c["model"], "claude-opus-5-5")
            self.assertEqual(c["output_config"]["format"]["type"], "json_schema")
            self.assertIn("effort", c["output_config"])
            self.assertEqual(c["system"][0]["cache_control"], {"type": "ephemeral"})
            self.assertNotIn("thinking", c)

    def test_run_is_balanced_and_reconciled(self):
        self.assertEqual(self.res.status, "done", self.res.error)
        self.assertTrue(all(je.balanced for je in self.res.entries))
        self.assertTrue(all(x["reconciled"] for x in self.res.recon))
        self.assertGreater(sum(e.cost_usd for e in self.res.audit if e.model), 0)

    def test_guardrails_veto_bad_ai_output(self):
        d = by_desc(self.res, "MORALES").decision  # the fake deliberately answers "revenue"
        self.assertEqual(d.account_code, self.res.chart.roles["suspense"])
        self.assertTrue(any("veto" in r.lower() for r in d.review_reasons))

    def test_personal_receipt_line_gets_no_itc(self):
        r = next(x for x in self.res.receipts if "Harbourview" in x.merchant)
        je = next(j for j in self.res.entries if j.id == self.res.txn(r.matched_txn_id).je_id)
        owner = self.res.chart.owner_out()
        itc = sum(ln.debit for ln in je.lines if ln.account_code == self.res.chart.roles["sales_tax"])
        self.assertEqual(itc, Decimal("20.80"))  # 13% of the taxable business lines only
        self.assertEqual(sum(ln.debit for ln in je.lines if ln.account_code == owner), Decimal("21.49"))

    def test_meals_itc_is_limited_to_half(self):
        r = next(x for x in self.res.receipts if "Gilded" in x.merchant)
        je = next(j for j in self.res.entries if j.source_receipt_id == r.id)
        itc = sum(ln.debit for ln in je.lines if ln.account_code == self.res.chart.roles["sales_tax"])
        self.assertEqual(itc, Decimal("4.16"))  # 50% of 8.32 (ETA s.236)
        self.assertTrue(je.balanced)

    def test_refusal_routes_to_review_instead_of_crashing(self):
        self.sdk.REFUSE_NEXT["count"] = 1
        run = run_docs(samples("lakeshore_visa_3307_2026-11.pdf"), llm=self.llm)
        self.assertEqual(run.documents[0].status, "error")
        self.assertIn("refusal", run.documents[0].error)
        self.assertEqual(run.status, "done")


class ConnectionCheckTests(unittest.TestCase):
    """Startup check: free Models API call; bad credentials fall back to rules-only with a reason."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tests" / "fake_sdk"))
        import anthropic  # the fake
        cls.sdk = anthropic

    def make(self) -> ClaudeClient:
        os.environ["ANTHROPIC_API_KEY"] = "test-key-not-real"
        try:
            return ClaudeClient()
        finally:
            del os.environ["ANTHROPIC_API_KEY"]

    def tearDown(self):
        self.sdk.MODELS_ERROR["error"] = None

    def test_valid_credentials_are_verified(self):
        llm = self.make()
        self.assertEqual(llm.describe()["check"]["state"], "pending")
        self.assertEqual(llm.verify()["state"], "ok")
        self.assertTrue(llm.enabled)

    def test_rejected_key_switches_to_rules_only_with_reason(self):
        self.sdk.MODELS_ERROR["error"] = self.sdk.AuthenticationError("invalid x-api-key", 401)
        llm = self.make()
        self.assertEqual(llm.verify()["state"], "failed")
        self.assertFalse(llm.enabled)
        self.assertIn("401", llm.reason)

    def test_unknown_model_is_reported(self):
        self.sdk.MODELS_ERROR["error"] = self.sdk.NotFoundError("model not found", 404)
        llm = self.make()
        llm.verify()
        self.assertFalse(llm.enabled)
        self.assertIn("METZ_EXTRACT_MODEL", llm.reason)

    def test_network_problem_keeps_ai_on_but_warns(self):
        self.sdk.MODELS_ERROR["error"] = self.sdk.APIConnectionError("no route")
        llm = self.make()
        self.assertEqual(llm.verify()["state"], "unreachable")
        self.assertTrue(llm.enabled)

    def test_ant_sign_in_is_found_in_windows_appdata(self):
        import tempfile
        from metz import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            creds = Path(tmp) / "Anthropic" / "credentials"
            creds.mkdir(parents=True)
            saved = {k: os.environ.get(k) for k in ("APPDATA", "ANTHROPIC_CONFIG_DIR", "XDG_CONFIG_HOME", "HOME", "USERPROFILE")}
            try:
                for k in ("ANTHROPIC_CONFIG_DIR", "XDG_CONFIG_HOME"):
                    os.environ.pop(k, None)
                os.environ["APPDATA"] = tmp
                os.environ["HOME"] = os.environ["USERPROFILE"] = str(Path(tmp) / "home")
                self.assertFalse(llm_mod._signed_in_with_ant())
                (creds / "default.json").write_text("{}", encoding="utf-8")
                self.assertTrue(llm_mod._signed_in_with_ant())
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class PublicDeploymentTests(unittest.TestCase):
    """Safeguards for a public URL: daily AI budget, memory cap on uploads, per-visitor run limit."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tests" / "fake_sdk"))
        import anthropic  # the fake
        cls.sdk = anthropic

    def make(self, budget: str) -> ClaudeClient:
        os.environ.update(ANTHROPIC_API_KEY="test-key-not-real", METZ_DAILY_AI_BUDGET_USD=budget)
        try:
            return ClaudeClient()
        finally:
            for k in ("ANTHROPIC_API_KEY", "METZ_DAILY_AI_BUDGET_USD"):
                del os.environ[k]

    def test_spent_budget_switches_new_work_to_rules_only_until_the_next_day(self):
        from metz import llm as llm_mod
        llm = self.make("0.50")
        self.assertTrue(llm.enabled)
        llm._record_spend(0.30)
        self.assertTrue(llm.enabled)
        self.assertEqual(llm.describe()["budget"], {"daily_usd": 0.5, "spent_usd": 0.3})
        llm._record_spend(0.25)
        self.assertFalse(llm.enabled)
        self.assertIn("budget", llm.describe()["reason"])
        real_day = llm_mod._utc_day
        llm_mod._utc_day = lambda: "2099-01-01"
        try:
            self.assertTrue(llm.enabled)
            self.assertEqual(llm.spent_today(), 0.0)
        finally:
            llm_mod._utc_day = real_day

    def test_calls_are_counted_against_the_budget(self):
        llm = self.make("1000")
        run = run_docs(samples("receipt_harbourview_2026-11-08.png"), llm=llm)
        spent = sum(e.cost_usd for e in run.audit if e.model)
        self.assertGreater(spent, 0)
        self.assertAlmostEqual(llm.spent_today(), spent, places=6)

    def test_samples_still_work_once_the_budget_is_spent(self):
        llm = self.make("0.01")
        llm._record_spend(0.02)
        self.sdk.CALLS.clear()
        run = run_docs(samples(*FULL_SET), llm=llm)
        self.assertEqual(run.status, "done", run.error)
        self.assertEqual(self.sdk.CALLS, [])
        self.assertTrue(all(je.balanced for je in run.entries))

    def test_finished_runs_are_dropped_to_stay_under_the_memory_cap(self):
        store = RunStore(max_runs=10, max_bytes=250)
        runs = []
        for i in range(3):
            r = Run("tenant-a", {})
            r.files["D1"] = b"x" * 100
            r.status = "running" if i == 0 else "done"
            store.add(r)
            runs.append(r)
        # 300 bytes > 250: the oldest finished run goes; the oldest one is still processing and stays
        self.assertIsNotNone(store.get(runs[0].id, "tenant-a"))
        self.assertIsNone(store.get(runs[1].id, "tenant-a"))
        self.assertIsNotNone(store.get(runs[2].id, "tenant-a"))
        self.assertEqual(store.active(), 1)

    def test_visitor_run_limit(self):
        from metz.store import RateLimiter
        lim = RateLimiter(2, window=3600)
        self.assertEqual(lim.check("1.2.3.4", now=0), 0)
        self.assertEqual(lim.check("1.2.3.4", now=10), 0)
        self.assertAlmostEqual(lim.check("1.2.3.4", now=20), 3580)  # oldest hit (t=0) leaves the window at 3600
        self.assertEqual(lim.check("5.6.7.8", now=20), 0)  # other visitors are unaffected
        self.assertEqual(lim.check("1.2.3.4", now=3601), 0)  # the window slides
        self.assertEqual(RateLimiter(0).check("anyone"), 0)  # 0 = no limit


# ---------------------------------------------------------------------------------------------------
ALL_SAMPLES = sorted(p.name for p in SAMPLES.iterdir()
                     if p.is_file() and p.name != "lakeshore_chequing_4821_2026-11.csv")  # the CSV duplicates the PDF


def money_of(run: Run, code: str) -> Decimal:
    """Debit-positive balance of an account across all proposed entries."""
    return sum((ln.debit - ln.credit for je in run.entries for ln in je.lines if ln.account_code == code), Decimal(0))


class FullSampleTests(unittest.TestCase):
    """All ten sample documents (rules only): processor report, prior statements, ledger history, sales invoice."""

    @classmethod
    def setUpClass(cls):
        cls.r = run_docs(samples(*ALL_SAMPLES))

    def test_every_new_document_kind_is_recognized(self):
        kinds = {d.filename: d.kind for d in self.r.documents}
        self.assertEqual(kinds["square_payouts_2026-11.csv"], "processor_report")
        self.assertEqual(kinds["northside_balance_sheet_2026-10-31.csv"], "financial_statement")
        self.assertEqual(kinds["northside_income_statement_FY2025.csv"], "financial_statement")
        self.assertEqual(kinds["northside_general_ledger_2026-01_to_10.csv"], "gl_export")
        self.assertEqual(kinds["invoice_INV-2026-118_lakeview_dental.png"], "sales_invoice")
        self.assertEqual(self.r.status, "done", self.r.error)

    def test_balanced_reconciled_and_traceable(self):
        self.assertTrue(all(je.balanced for je in self.r.entries))
        self.assertTrue(self.r.tb["balanced"])
        self.assertTrue(all(x["reconciled"] for x in self.r.recon))
        for je in self.r.entries:  # every entry points back to a source row, receipt, payout or statement
            self.assertTrue(je.source_txn_ids or je.source_receipt_id or je.source_payout_id or je.kind == "opening_balance", je.id)

    def test_payout_report_settles_clearing_and_flags_what_it_cannot(self):
        self.assertTrue(all(c.status == "pass" for p in self.r.payouts for c in p.checks if c.name == "Payout arithmetic"))
        matched = [p for p in self.r.payouts if p.matched_txn_id]
        self.assertGreaterEqual(len({p.payout_id for p in matched}), 9)
        states = {c["name"]: c.get("state") for c in self.r.pnl["unrecognized_clearing"]}
        self.assertEqual(states.get("Square Clearing"), "in_transit")    # Nov 30 payout lands in December
        self.assertEqual(states.get("Uber Eats Clearing"), "unrecognized")  # no Uber Eats report uploaded
        self.assertEqual(money_of(self.r, "2350"), Decimal("-1280.00"))  # card tips are owed to staff, not revenue

    def test_prior_balance_sheet_becomes_the_opening_entry(self):
        opening = [je for je in self.r.entries if je.kind == "opening_balance"]
        self.assertEqual(len(opening), 1)
        self.assertNotIn(self.r.chart.roles.get("obe", "3950"), {ln.account_code for ln in opening[0].lines})
        self.assertTrue(next(i for i in self.r.readiness["items"] if "Opening" in i["label"])["ok"])

    def test_blended_loan_payment_is_split_into_interest_and_principal(self):
        self.assertEqual(money_of(self.r, "6030"), Decimal("314.40"))  # 52,400 x 7.20% / 12

    def test_sales_invoice_is_a_receivable_not_a_supplier_bill(self):
        self.assertEqual(money_of(self.r, "1100"), Decimal("1808.00"))
        je = next(j for j in self.r.entries if j.kind == "sales_invoice")
        self.assertTrue(je.balanced)
        self.assertEqual(sum(ln.credit for ln in je.lines if ln.account_code == "4500"), Decimal("1600.00"))
        self.assertEqual(sum(ln.credit for ln in je.lines if ln.account_code == self.r.chart.roles["sales_tax"]), Decimal("208.00"))

    def test_location_pnl_adds_up_to_the_company(self):
        loc = self.r.by_location
        self.assertEqual(set(loc["locations"]), {"Ossington", "Queen West"})
        self.assertEqual(Decimal(str(loc["net_total"])), Decimal(str(self.r.pnl["net_income"])))
        nets = [loc["totals"][x]["net"] for x in loc["locations"]]
        self.assertNotEqual(nets[0], nets[1])  # learned from the ledger history, not an equal split of everything

    def test_history_is_learned_but_policy_breaking_bookings_are_not(self):
        h = self.r.history
        self.assertGreater(h["classifier"]["rows"], 100)
        rejected = h["rejected_by_policy"]
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all("SQUARE" in r["description"].upper() for r in rejected))  # deposits once booked to sales
        e_transfer = by_desc(self.r, "MORALES").decision
        self.assertTrue(e_transfer.needs_review)  # history alone never auto-decides a person-to-person transfer

    def test_sol_facts_and_rules_narrative_are_fully_supported(self):
        facts = {f["id"]: f for f in self.r.analytics["facts"]}
        for fid in ("pnl.revenue", "pnl.net_income", "cash.closing", "close.score", "trend.revenue_vs_py"):
            self.assertIn(fid, facts)
        self.assertEqual(facts["pnl.revenue"]["status"], "incomplete")  # Uber Eats payouts not recognized
        sol = self.r.sol
        self.assertEqual(sol["source"], "rules")
        self.assertEqual(sol["validation"]["passed"], sol["validation"]["checked"])
        self.assertFalse(sol["validation"]["rejected"])
        for item in sol["narrative"]["sections"] + sol["narrative"]["recommendations"]:
            self.assertTrue(item["fact_ids"])

    def test_ask_without_ai_answers_from_verified_facts_only(self):
        from metz.sol import ask
        a = ask(self.r, offline_llm(), "How much did card processing fees cost?")
        self.assertEqual(a["source"], "rules")
        self.assertIn("cost.fee_rate", a["fact_ids"])
        none = ask(self.r, offline_llm(), "xyzzy plugh?")
        self.assertTrue(none["cannot_answer"])


class SolValidatorTests(unittest.TestCase):
    FACTS = [{"id": "pnl.revenue", "group": "performance", "label": "Revenue", "value": 21196.12, "unit": "cad",
              "display": "$21,196.12", "basis": "Sum of revenue accounts", "refs": [], "status": "verified", "caveat": ""},
             {"id": "pnl.gross_margin", "group": "performance", "label": "Gross margin", "value": 68.6, "unit": "pct",
              "display": "68.6%", "basis": "Gross profit ÷ revenue", "refs": [], "status": "verified", "caveat": ""}]

    def narrative(self, **over):
        base = {"headline": "", "summary": "", "sections": [], "recommendations": [], "risks": [],
                "statement_explanations": [], "limitations": [], "questions_for_owner": []}
        return {**base, **over}

    def test_supported_and_rounded_numbers_pass(self):
        from metz.sol import validate
        clean, rep = validate(self.narrative(sections=[{"key": "performance", "fact_ids": ["pnl.revenue", "pnl.gross_margin"],
                                                       "body": "Revenue was about $21,196 at a 69% gross margin."}]), self.FACTS)
        self.assertEqual(len(clean["sections"]), 1)
        self.assertFalse(rep["rejected"])

    def test_invented_or_uncited_numbers_are_removed(self):
        from metz.sol import validate
        clean, rep = validate(self.narrative(
            sections=[{"key": "performance", "fact_ids": ["pnl.revenue"], "body": "Revenue was $25,000."},
                      {"key": "trends", "fact_ids": [], "body": "Sales are growing."},
                      {"key": "costs_margins", "fact_ids": ["pnl.revenue"], "body": "Gross margin was 68.6%."}],
            headline="Revenue doubled to $42,392"), self.FACTS)
        self.assertEqual(clean["sections"], [])  # wrong number; no citation; number from an uncited fact
        self.assertEqual(clean["headline"], "")
        reasons = " ".join(r["reason"] for r in rep["rejected"])
        self.assertIn("cites no fact", reasons)
        self.assertIn("25,000", reasons)


class EvaluationTests(unittest.TestCase):
    def test_acceptance_targets_are_met_on_the_labelled_sets(self):
        from metz.evaluation import evaluate
        rep = evaluate(None)
        failed = {k: v["value"] for k, v in rep["verdict"].items() if not v["pass"]}
        self.assertFalse(failed, failed)
        self.assertGreaterEqual(len(rep["datasets"]), 3)
        self.assertEqual(rep["isolation"]["passed"], rep["isolation"]["total"])


class SolAndResearchAITests(unittest.TestCase):
    """Sol, Ask Sol, statement mapping and supplier research through the fake SDK."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tests" / "fake_sdk"))
        import anthropic  # the fake
        cls.sdk = anthropic
        os.environ["ANTHROPIC_API_KEY"] = "test-key-not-real"
        try:
            cls.llm = ClaudeClient()
        finally:
            del os.environ["ANTHROPIC_API_KEY"]
        cls.r = run_docs(samples("lakeshore_chequing_4821_2026-11.csv", "northside_income_statement_FY2025.csv"), llm=cls.llm)

    def test_ai_narrative_is_kept_only_where_code_can_verify_it(self):
        sol = self.r.sol
        self.assertEqual(sol["source"], "ai")
        titles = [r["title"] for r in sol["narrative"]["recommendations"]]
        self.assertIn("Clear the review queue", titles)
        self.assertNotIn("Cut costs by $4,000", titles)  # invented figure removed
        self.assertNotIn("trends", [s["key"] for s in sol["narrative"]["sections"]])  # uncited section removed
        self.assertEqual(len(sol["validation"]["rejected"]), 2)
        self.assertTrue(any(e.stage == "analysis" and e.prompt_version == "sol.v1" for e in self.r.audit))

    def test_ask_sol_answers_withholds_and_admits_limits(self):
        from metz.sol import ask
        ok = ask(self.r, self.llm, "What was revenue?")
        self.assertTrue(ok["validated"])
        self.assertEqual(ok["fact_ids"], ["pnl.revenue"])
        made_up = ask(self.r, self.llm, "Invent a forecast for next month")
        self.assertFalse(made_up["validated"])
        self.assertNotIn("123,456", made_up["answer"])  # the unsupported figure is never shown
        cannot = ask(self.r, self.llm, "What will the weather be?")
        self.assertTrue(cannot["cannot_answer"])

    def test_supplier_research_sends_only_the_name_and_is_reclassified(self):
        from metz import research
        research._cache.clear()
        before = len(self.sdk.CALLS)
        run = run_docs([csv_doc(["2026-11-03,OPENING,,,5000.00", "2026-11-05,KITCHENPRO RENTALS 4471,412.50,,4587.50",
                                 "2026-11-07,ZZQ HOLDINGS 9921,250.00,,4337.50"])], llm=self.llm)
        tool_calls = [c for c in self.sdk.CALLS[before:] if c.get("tools")]
        self.assertEqual({c["tools"][0]["type"] for c in tool_calls}, {"web_search_20260318"})
        sent = " ".join(str(c["messages"][0]["content"]) for c in tool_calls)
        for private in ("412.50", "250.00", "Northside", "2026-11"):
            self.assertNotIn(private, sent)
        found = {r["merchant"].split()[0].upper(): r for r in run.research}
        self.assertTrue(found["KITCHENPRO"]["identified"])
        self.assertEqual(found["KITCHENPRO"]["searches"], 1)  # counted across the pause_turn round trip
        self.assertTrue(found["KITCHENPRO"]["sources"])
        self.assertFalse(found["ZZQ"]["identified"])
        self.assertEqual(by_desc(run, "KITCHENPRO").decision.method, "ai+research")
        self.assertNotEqual(by_desc(run, "ZZQ").decision.method, "ai+research")
        self.assertTrue(by_desc(run, "KITCHENPRO").decision.needs_review)  # research is evidence, not a decision
        ev = [e for e in run.audit if e.prompt_version == "research.v1"]
        self.assertTrue(ev and all(e.cost_usd >= 0.01 for e in ev if "searches=1" in e.detail))

    def test_ai_statement_mapping_is_type_checked_in_code(self):
        from metz.history import _ai_map
        out = _ai_map(self.llm, self.r, self.r.chart,
                      {"a": ("Office rent", "expense"), "b": ("Rent", "asset"), "c": ("Qwerty reserve", "liability")})
        self.assertEqual(self.r.chart.type_of(out["a"][0]), "expense")
        self.assertLessEqual(out["a"][1], 0.9)  # AI confidence is capped
        self.assertNotIn("b", out)  # an expense account offered for an asset line is refused
        self.assertNotIn("c", out)  # "NEW": becomes the client's own account


class ServerEndpointTests(unittest.TestCase):
    """The HTTP API end to end (rules only): run, Ask Sol, regenerate, evaluation, tenant isolation."""

    @classmethod
    def setUpClass(cls):
        import importlib
        import threading
        from http.server import ThreadingHTTPServer
        os.environ["METZ_DISABLE_AI"] = "1"
        try:
            cls.server_mod = importlib.import_module("server")
        finally:
            del os.environ["METZ_DISABLE_AI"]
        cls.server_mod.MEMORY = MemoryStore(Path(tempfile.mkdtemp()) / "memory.json")  # keep the real data/ untouched
        handler = type("QuietHandler", (cls.server_mod.Handler,), {"log_message": lambda *a, **k: None})
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, path, body=None, tenant="t-servertest-0001"):
        import json
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-Tenant-Id": tenant},
                                     method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_run_ask_regenerate_eval_and_isolation(self):
        import time
        code, res = self.call("/api/runs", {"samples": ["lakeshore_chequing_4821_2026-11.csv", "square_payouts_2026-11.csv"],
                                            "profile": PROFILE})
        self.assertEqual(code, 202, res)
        rid = res["run_id"]
        for _ in range(200):
            code, run = self.call(f"/api/runs/{rid}")
            if run.get("status") in {"done", "error"}:
                break
            time.sleep(0.05)
        self.assertEqual(run["status"], "done", run.get("error"))
        self.assertTrue(run["sol"]["narrative"]["headline"])
        code, a = self.call(f"/api/runs/{rid}/ask", {"question": "What was revenue?"})
        self.assertEqual(code, 200)
        self.assertIn("pnl.revenue", a["answer"]["fact_ids"])
        self.assertEqual(self.call(f"/api/runs/{rid}/ask", {"question": "?"})[0], 400)
        code, s = self.call(f"/api/runs/{rid}/sol", {})
        self.assertEqual((code, s["sol"]["source"]), (200, "rules"))
        self.assertEqual(len(self.call(f"/api/runs/{rid}")[1]["questions"]), 1)
        self.assertEqual(self.call(f"/api/runs/{rid}", tenant="t-someone-else-0002")[0], 404)
        self.assertEqual(self.call(f"/api/runs/{rid}/ask", {"question": "What was revenue?"}, tenant="t-someone-else-0002")[0], 404)
        code, ev = self.call("/api/eval")
        self.assertEqual(code, 200)
        self.assertTrue(ev["passed"])


if __name__ == "__main__":
    unittest.main()
