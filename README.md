# METZ: accounting intelligence prototype

Upload a period's documents: bank and credit-card statements, receipts and supplier invoices, your own sales invoices, a payment-processor payout report, last year's financial statements and an export from your accounting system. They can be PDFs, phone photos, CSV or Excel files. The system:

1. Extracts every line and proves the numbers against the document.
2. Proposes a chart of accounts from the industry, the data and the client's own history.
3. Categorizes each transaction, researching unknown suppliers when it must.
4. Drafts balanced journal entries, including processor settlements, loan interest, receivables and opening balances.
5. Reconciles them back to the statements and builds a P&L for each location.
6. Explains the period in plain language (**Sol**), using only figures that code has verified.

Every decision carries its evidence: which rule, which AI call, which guardrail and which person made it.

> **AI proposes · rules verify · humans approve.** No code path posts to a ledger.

The requirement-by-requirement coverage, with what is and isn't done, is in [REQUIREMENTS.md](REQUIREMENTS.md).

## Run it

You need Python 3.10 or newer. Rules-only mode has no other dependencies.

**Ubuntu / macOS**

```bash
cd AccountingDemo
python3 server.py                 # open http://localhost:8000
```

**Windows 10/11**

```powershell
cd AccountingDemo
py server.py                      # open http://localhost:8000
```

**With AI.** Install the SDK in a virtual environment, then sign in:

```bash
python3 -m venv .venv && . .venv/bin/activate      # Ubuntu: sudo apt install python3-venv first
pip install -r requirements.txt                     # anthropic + Pillow
ant auth login   # or set ANTHROPIC_API_KEY in .env (copy .env.example)
python server.py
```

On Windows: `py -m venv .venv`, then `.venv\Scripts\python -m pip install -r requirements.txt`, then `.venv\Scripts\python server.py`.

Click **Use sample set** to load a synthetic two-location café's November (10 documents with deliberate traps), or upload your own. The sidebar walks through the results: Overview, Sol analysis, Documents, Chart of accounts, Transactions, Review, Journal entries, Financials, Audit & cost. Click any transaction to see its proposed account, the decision trail, the journal entry and the source line.

Without the SDK or credentials, the app runs in **rules-only mode**:
- CSV and XLSX files work fully.
- The bundled samples replay their recorded extraction.
- Sol writes its analysis from a rules template, using the same verified figures.
- Anything the rules can't decide is parked in Suspense for a person. The system never guesses.

### Turning AI on

The sidebar (bottom left) and the server console both show the AI status. AI turns on when two things are in place:

1. **The Claude SDK**, installed with `pip install -r requirements.txt` inside the project's virtual environment.
2. **Claude credentials**, either of:
   - `ant auth login`, a browser sign-in to the Claude Console with no key to manage. The server finds the sign-in in `~/.config/anthropic` (Linux/macOS) or `%APPDATA%\Anthropic` (Windows).
   - An API key from the Claude Console, in `.env` as `ANTHROPIC_API_KEY=...`. A deployed server always needs a key, set in the host's environment settings (see [Put it online](#put-it-online)).

At startup the server checks the credentials and models with the free Models API and prints `Claude connection check: connected`. A rejected key (401), a key without access (403) or an unavailable model switches the app to rules-only mode and shows the reason in the sidebar, instead of failing halfway through a run. API usage is billed to the Console organization, which is separate from a claude.ai plan.

### Tests and the acceptance evaluation

```bash
python3 -m unittest discover -s tests -v    # 54 tests, offline: the AI path runs against tests/fake_sdk
python3 eval/run_eval.py                    # acceptance targets on the labelled sets, rules only, $0
python3 eval/run_eval.py --ai               # the same with Claude (needs credentials; billed, the report prints the cost)
```

`run_eval.py` exits with code 1 if a target is missed or a metric regresses against `eval/baseline.json`. Use `--save-baseline` to accept new results, `--json FILE` for the full report, and `--dataset NAME` to run one set. The **Audit & cost** page shows the same evaluation.

## Put it online

GitHub stores the code; a host runs the Python server and gives it an HTTPS URL. GitHub Pages can't run it, because it only serves static files.

### 1. Push the code to GitHub

1. Create an empty repository at github.com/new. Don't add a README or .gitignore there, since the project has them.
2. Push this folder with GitHub Desktop or with git:

   ```bash
   git init -b main
   git add .
   git commit -m "METZ accounting demo"
   git remote add origin https://github.com/<you>/<repo>.git
   git push -u origin main
   ```

Before the first commit, check that `.env` is **not** in the list of changes; `.gitignore` excludes it, along with `.venv/` and `data/`. Don't use the website's "upload files" page: it ignores `.gitignore` and would publish your API key.

### 2. Deploy on Render

1. Sign in at render.com with GitHub, then **New > Blueprint** and pick the repository. Render reads `render.yaml`.
2. When it asks for `ANTHROPIC_API_KEY`, paste a key from the Claude Console. It's stored as a secret in Render, not in GitHub.
3. Click **Deploy Blueprint**. The first build takes a few minutes.
4. Open the URL. The sidebar should say **Claude connected**.

Every push to `main` redeploys. On the free plan the service sleeps after 15 minutes without visitors, and the next visit takes about a minute to wake it.

### Settings for a public URL

Anyone with the link can use the app, and AI usage is billed to your Console account. `render.yaml` sets these limits; change them under the service's **Environment** tab.

| Variable | Blueprint value | What it does |
|---|---|---|
| `METZ_DAILY_AI_BUDGET_USD` | 5 | Cap on AI spend per UTC day, including web searches. When it's used up, new work runs on rules only and the sidebar says why. Unset locally, so no cap. |
| `METZ_RUNS_PER_HOUR` | 10 | New analyses per visitor per hour. |
| `METZ_QUESTIONS_PER_HOUR` | 30 | Ask Sol questions and Sol regenerations per visitor per hour. |
| `METZ_MAX_CONCURRENT_RUNS` | 2 | Analyses processed at the same time. |
| `METZ_MAX_UPLOAD_MB` | 20 | Total size of the files in one analysis (default 32). |
| `METZ_MAX_STORED_MB` | 120 | Uploaded files kept in memory; the oldest finished analyses are dropped first (default 150). |
| `DEMO_ACCESS_CODE` | not set | Require a code before anyone can run an analysis. |

Also set a monthly spend limit for the key's workspace in the Claude Console, as a backstop. Analyses are held in memory, so a restart or redeploy clears them.

Other hosts: any host that runs a `Dockerfile` works (`docker build -t metz . && docker run -p 8000:8000 --env-file .env metz`).

## Pipeline

| # | Stage | What happens | AI? |
|---|---|---|---|
| 1 | **Extract** | CSV/XLSX files are parsed by code and routed by their headers: bank or card export, processor payout report, financial statement (balance sheet, income statement, trial balance) or ledger export. PDFs and photos are transcribed by Claude into a strict JSON schema, *exactly as printed*. An invoice whose issuer is the business itself is recognized as a **sales invoice**. Every row keeps its page and row number. | PDFs and images only |
| 2 | **Verify** | Code recomputes everything: the running-balance chain, opening + activity = closing, printed totals, receipt lines = subtotal, subtotal + tax + tip = total, the provincial tax rate, payout arithmetic (net sales + tax + tips − refunds − chargebacks − fees = payout), and assets = liabilities + equity on prior statements. | No |
| 3 | **Match** | Duplicates across uploads; transfers between the business's own accounts; receipts to payments; **payouts to bank deposits** (by payout id, or same amount within 4 days), with payouts still in transit flagged; **customer payments to sales invoices**; and locations from payout reports and the profile. | No |
| 4 | **Chart of accounts** | Industry template + what the data proves + policy + **the client's history**: prior-statement lines and ledger accounts are mapped onto the chart (synonyms and name matching first, Claude only for leftovers, with the account type checked in code). Ledger history trains a per-client classifier. | Leftover mapping only |
| 5 | **Categorize** | Transfer match → invoice match → client memory → rules → client history → AI → supplier research → guardrails → locations. | Leftovers only |
| 6 | **Journal** | Deterministic `Decimal` code builds balanced entries: receipt line splits and tax, processor settlements, loan interest and principal, receivables, and an opening entry from the prior balance sheet. The AI never writes an amount. | No |
| 7 | **Reconcile** | GL against each statement's closing balance, trial balance, P&L, P&L by location, findings, close readiness, and the **verified facts** that Sol may use. | No |
| 8 | **Sol analysis** | Claude explains the facts in plain language; code removes every sentence that cites nothing or uses a number it cannot trace. | Narrative only |

## Chart of accounts

The chart combines four sources, and each account shows which one it came from, with evidence:

- **Industry template.** Café/restaurant, contractor, professional services, retail/e-commerce or general. The industry is inferred from the transactions, or set in the profile, in which case the system flags when the data disagrees.
- **What the data proves.** One GL account per real bank or card account, so each can reconcile. A clearing account per payment processor. Petty cash, loans, savings seen only in transfers, accounts receivable when sales invoices exist, tips payable when payouts include tips.
- **Policy.** GST/HST payable for a registrant. Equity by legal structure. Suspense and Opening Balance Equity.
- **Client history.** Accounts on the prior balance sheet, income statement and ledger export, with their prior amounts. Lines with no match become the client's own accounts.

The chart stays *proposed* until a person approves it, and accounts can be renamed.

## How the rules and the AI work together

Each layer only sees what the layers before it could not settle:

1. **Transfer and invoice matching.** Money between the business's own accounts, and customer payments of issued invoices.
2. **Client memory.** A person's earlier correction, saved with *remember*, applies with no AI call.
3. **Rules** (`metz/rules.py`, rules/1.4): card payments, transfers, loans, interest, bank and merchant fees, payroll and tax remittances, owner money, cash, cheques, e-Transfers, rent, refunds and chargebacks, plus a merchant knowledge base mapped to industry accounts. A hit at confidence ≥ 0.85 is final; a weaker one is passed on as a prior.
4. **Client history.** The classifier trained on the client's ledger export. A supplier booked consistently (≥ 80% to one account, at least twice) is decided by history. Person-to-person transfers and merchants that could be several categories are never decided by history alone. Past bookings that break policy (for example processor deposits booked as sales) are not learned, and are listed on the Chart of accounts page.
5. **AI for leftovers**, in batches, with the profile, the chart (codes are an enum in the output schema, so it can't invent one), the policies, the rule prior and the history hint. It returns an account, the nature of the transaction, a confidence, evidence, an alternative, and one question for the owner.
6. **Supplier research.** For merchants still unknown after all of the above (materiality floor, at most 4 merchants per run), Claude searches the web. Only the merchant name and country are sent: no amounts, dates, client name or ids. The finding is shown to the reviewer and fed back as evidence for one re-classification. It never decides on its own.
7. **Guardrails** are code, and they apply to the AI *and* to people. Loans, transfers, owner money and card payments can never be revenue; payouts must go to clearing; the direction must fit the account type; the capitalization threshold is enforced; personal-use screen; accounts must exist and be approved. A vetoed proposal falls back to the rule prior if that passes, otherwise to Suspense, marked for review.

**Confidence is recalibrated by code**, not taken at face value. Anything below 0.80, or with a review reason, goes to the review queue.

## Accounting treatment

- **Processor payouts** go to a clearing account. When the processor's report is uploaded, each payout is booked from it: gross sales by channel, discounts and refunds net of tax, chargebacks, fees, sales tax collected and tips owed to staff. Clearing then returns to zero for each matched deposit. A payout dated in the period but deposited after it is shown as *in transit*. Payouts without a report stay in clearing, and the P&L says revenue is incomplete.
- **Sales invoices** are booked when issued (Dr accounts receivable, Cr sales and HST collected). The customer's later deposit clears the receivable.
- **Loan payments** are split into interest and principal when the rate is known from the prior balance sheet ("BDC term loan (7.20%)") or the profile: interest = principal × rate ÷ 12. The split is marked as an estimate to confirm against the lender's statement.
- **Opening balances** come from the latest prior balance sheet or trial balance. Every statement account is tied out, and a difference goes to Opening Balance Equity with a failed check, not hidden.
- **Locations.** Lines tagged to a location (from payout reports, descriptions or the client's history) stay there. Shared costs are allocated by share of sales or equally, and the location P&Ls add up to the company P&L to the cent.
- **Owner money**: Due to Shareholder for a corporation; Capital or Drawings for a sole proprietor. Personal items paid by the business go to the owner, with no input tax credit (ITC).
- **Receipts** are split line by line. Recoverable GST/HST on business lines becomes an ITC; tax on personal lines is never claimed; meals claim 50% of the tax (ETA s.236).
- **Equipment** at or above the capitalization threshold (default $2,500) is capitalized and confirmed with a person.

## Sol: financial analysis

Sol is built so that it cannot state a number the books don't support.

1. **Facts, computed by code** (`metz/analytics.py`). About 90 figures per period, grouped into these areas:
   - performance, margins, costs and the top cost lines
   - trends against last year's income statement
   - cash flow and days of cash on hand
   - balances and location results
   - unusual activity: possible duplicates, outliers by robust z-score, personal spending
   - risks, close readiness, and the limits of the data

   Each fact has an id, value, display, how it was computed, links to its evidence (transactions, accounts, documents, entries), a status (*verified*, *estimate*, *incomplete*) and a caveat.
2. **Narrative, written by Claude** (`metz/sol.py`, `sol.v1`). Claude receives only the facts and writes:
   - a headline and a summary
   - sections and recommendations
   - risks and plain-language explanations of the statements
   - limitations and questions for the owner

   The output schema restricts citations to real fact ids.
3. **Independent check, in code.** Every item must cite at least one fact, and every number in it must appear in a cited fact (rounding allowed). Items that fail are removed and listed under *Removed before you saw them*. Without AI, or if Claude is unavailable, a rules template writes the narrative from the same facts.
4. **Ask Sol.** Questions are answered from the facts and transactions only (`ask.v1`), with citations. An answer whose figures can't be verified is withheld, and a question the books can't answer is answered with what data would be needed. Without AI, a keyword lookup returns the matching verified figures.

When a person changes a decision, the facts are recomputed at once and the narrative is marked *stale* until it is regenerated.

## Claude API usage

The code is in `metz/llm.py`.

| Call | Prompt | Output |
|---|---|---|
| Read a PDF or photo | `extract.v4` | Structured JSON: rows, receipt lines, payouts, statement lines |
| Categorize leftovers | `classify.v3` | Structured JSON with account-code enum |
| Map historical account names | `map.v1` | Structured JSON; type checked in code |
| Supplier research | `research.v1` | Text with citations, `web_search_20260318` tool |
| Sol analysis | `sol.v1` | Structured JSON with fact-id enum; validated in code |
| Ask Sol | `ask.v1` | Structured JSON with fact and transaction enums; validated in code |

- Official `anthropic` SDK; default model `claude-opus-5-5`. Override it with `METZ_EXTRACT_MODEL`, `METZ_CLASSIFY_MODEL` and `METZ_ANALYSIS_MODEL`, and the effort levels with `METZ_*_EFFORT`.
- **Structured outputs** via `output_config.format`. Web search isn't combined with structured output: research is a text call, followed by a separate structured re-classification.
- **Refusal fallbacks** use the server-side fallback beta (`fallbacks="default"`); disable with `METZ_REFUSAL_FALLBACKS=0`. A refusal becomes a document error or a review item, never a crash.
- The system prompt is cached. Responses are streamed. Web search handles `pause_turn`; search errors (returned inside a 200 response) are recorded, not raised.
- Every call is audited: model, prompt version, input hash, tokens, cost (including $0.01 per web search) and latency.

### Cost levers

- CSV/XLSX exports cost $0 to extract.
- Transfer matching, memory, rules and client history remove most lines from AI categorization; the share sent to AI is shown per run.
- Supplier research only runs above `METZ_RESEARCH_MIN_AMOUNT` (default 50), for at most `METZ_RESEARCH_MAX_MERCHANTS` (4) merchants and `METZ_RESEARCH_MAX_SEARCHES` (3) searches each, and results are cached per client. `METZ_SUPPLIER_RESEARCH=0` turns it off; so does the profile switch.
- A cheaper model is a configuration change, to adopt only after `eval/run_eval.py --ai` shows it still meets the targets.

## Security and isolation

- Every API call carries a tenant id. Runs, files, learned rules, the history classifier and research results are scoped to that tenant; other tenants get a 404. The evaluation runs seven isolation checks.
- No code path approves or posts an entry without a person, and entries in Suspense or out of balance can't be approved.
- Optional access code. Upload limits: 12 files, 15 MB each, 32 MB per analysis. Daily AI budget and per-visitor limits for public deployments.
- All document text is HTML-escaped in the UI; only `http(s)` links from research are clickable.
- Synthetic sample data only.

## Limitations

This is a prototype, not a ledger:
- Runs are in memory only; learned client rules are saved to `data/memory.json`.
- No posting integration, by design.
- The labelled evaluation sets are small hand-made starter sets (97 lines across 3 businesses). The ≥95% accuracy target has to be confirmed on a larger sample of real client data, and the AI path measured with real credentials (`--ai`).
- Payroll registers and loan amortization schedules aren't ingested: wages are seen as net pay from the bank, and the loan split is an estimate from the stated rate. Both are flagged.
- No inventory count or depreciation run, so cost of goods sold is purchases, and Sol says so.

## Layout

```
server.py             stdlib HTTP server + JSON API (runs, decisions, approvals, Ask Sol, evaluation)
metz/ingest.py        format detection, CSV/XLSX router, Claude extraction, sales-invoice detection
metz/sources.py       processor reports, financial statements, ledger exports
metz/validate.py      statement + receipt verification
metz/matching.py      duplicates, transfers, receipt ↔ payment
metz/settlement.py    payout ↔ deposit, invoice ↔ customer payment, locations
metz/coa.py           industry templates, roles, chart builder
metz/history.py       prior statements and ledger history → chart mapping + per-client classifier
metz/rules.py         deterministic rules + merchant knowledge base (metz/merchants.py)
metz/categorize.py    transfers → invoices → memory → rules → history → AI → research → guardrails
metz/research.py      controlled supplier research (web search)
metz/ledger.py        journal entries, tax, settlements, loan split, opening balances, TB, P&L, locations
metz/findings.py      findings and close readiness
metz/analytics.py     verified, evidence-linked facts for Sol
metz/sol.py           Sol narrative, validator, Ask Sol
metz/evaluation.py    acceptance metrics, isolation checks
eval/                 labelled datasets, baseline, run_eval.py
static/               single-page UI (no framework, no external requests)
samples/              synthetic documents + recorded extractions
tests/                unittest suite + fake SDK for the AI path
```
