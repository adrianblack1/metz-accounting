# METZ: accounting intelligence prototype

Upload a bank or credit-card statement and receipts, as PDF, phone photo, CSV or Excel. The system does six things:

1. Extracts every line.
2. Proves the numbers against the document.
3. Proposes a chart of accounts for the business.
4. Categorizes each transaction.
5. Drafts balanced journal entries.
6. Reconciles them back to the statement.

Every decision carries its evidence: which rule, which AI call, which guardrail and which human made it.

> **AI proposes · rules verify · humans approve.** There is no code path that posts to a ledger.

## Run it

You need Python 3.10+, with no other dependencies for rules-only mode. For the AI path, install the SDK:

```bash
python3 -m venv .venv && . .venv/bin/activate     # Debian/Ubuntu: sudo apt install python3-venv first
pip install -r requirements.txt                    # anthropic + Pillow
cp .env.example .env                               # then fill it in, or:
ant auth login   # or set ANTHROPIC_API_KEY
python server.py                                   # http://localhost:8000
```

Click **Use sample set** for a synthetic café month with deliberate traps, or upload your own documents. After the analysis, the sidebar walks through the results in pipeline order: Overview, Documents, Chart of accounts, Transactions, Review, Journal entries, Financials, Audit & cost. Click any transaction to see its proposed account, the decision trail (memory → rules → AI → guardrails), the journal entry and the source line it came from.

Without the SDK or credentials, the app runs in **rules-only mode**:
- CSV and XLSX work fully.
- The bundled samples replay their recorded extraction.
- Anything the rules can't decide is parked in Suspense for a human. The system never guesses.

### Turning AI on

The sidebar (bottom left) and the server console both show the AI status. AI turns on when two things are in place:

1. **The Claude SDK.** `pip install -r requirements.txt` inside the project's virtual environment. On Windows: `py -m venv .venv`, then `.venv\Scripts\python -m pip install -r requirements.txt`, and start the server with `.venv\Scripts\python server.py`.
2. **Claude credentials**, either of:
   - `ant auth login`, a browser sign-in to the Claude Console, with no key to manage. The server finds the sign-in in `~/.config/anthropic` (Linux/macOS) or `%APPDATA%\Anthropic` (Windows).
   - An API key from the Claude Console, in `.env` as `ANTHROPIC_API_KEY=...`. A deployed server always needs this, set in the host's environment settings (see [Put it online](#put-it-online)).

At startup the server checks the credentials and models with the free Models API and prints `Claude connection check: connected`. A rejected key (401), a key without access (403) or an unavailable model switches the app to rules-only mode and shows the reason in the sidebar, instead of failing halfway through a run. API usage is billed to the Console organization (separate from a claude.ai plan). With no credit, runs fail with "credit balance is too low" until credit is added under Billing.

Run the tests (offline, stdlib only):

```bash
python3 -m unittest discover -s tests -v
```

## Put it online

GitHub stores the code; a host runs the Python server and gives it an HTTPS URL. GitHub Pages can't run it, because it only serves static files.

### 1. Push the code to GitHub

1. Create an empty repository at github.com/new (Private is fine; Render can deploy private repositories). Don't add a README or .gitignore there, since the project has them.
2. Push this folder with **GitHub Desktop** (File > Add local repository > create one here > Publish) or with git:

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
2. When it asks for `ANTHROPIC_API_KEY`, paste a key from the Claude Console (platform.claude.com > API keys). It's stored as a secret in Render, not in GitHub.
3. Click **Deploy Blueprint**. The first build takes a few minutes. The URL is `https://metz-accounting-demo.onrender.com`, or similar if that name is taken.
4. Open the URL. The sidebar should say **Claude connected**, and the service's **Logs** tab should show `Claude connection check: connected`.

Every push to `main` redeploys automatically. On the free plan the service sleeps after 15 minutes without visitors, and the next visit takes about a minute to wake it. Open it a minute before a demo, or switch the plan to Starter to keep it awake.

### Settings for a public URL

Anyone with the link can use the app, and AI usage is billed to your Console account. `render.yaml` and the `Dockerfile` set these limits; change them under the service's **Environment** tab.

| Variable | Blueprint value | What it does |
|---|---|---|
| `METZ_DAILY_AI_BUDGET_USD` | 5 | Cap on AI spend per UTC day. When it's used up, new analyses run on rules only (the samples still work) and the sidebar says why. Unset locally, so no cap. |
| `METZ_RUNS_PER_HOUR` | 10 | New analyses per visitor per hour. |
| `METZ_MAX_CONCURRENT_RUNS` | 2 | Analyses processed at the same time. |
| `METZ_MAX_UPLOAD_MB` | 20 | Total size of the files in one analysis (default 32). |
| `METZ_MAX_STORED_MB` | 120 | Uploaded files kept in memory; the oldest finished analyses are dropped first (default 150). |
| `DEMO_ACCESS_CODE` | not set | Set it to require a code before anyone can run an analysis, for example when only a client should use the link. |

Also set a monthly spend limit for the key's workspace in the Claude Console, as a backstop. Analyses and uploaded files are held in memory, so a restart or redeploy clears them. Learned client rules are saved in `data/memory.json`, which on Render also resets on each deploy.

### Other hosts

| Option | How |
|---|---|
| DigitalOcean App Platform | Create an app from the GitHub repo; it detects the `Dockerfile`. Add `ANTHROPIC_API_KEY` as an encrypted environment variable. HTTP port 8000. |
| Any VM with Docker | `docker build -t metz . && docker run -p 8000:8000 --env-file .env metz` |
| Quick share from a laptop | `python server.py`, then `ssh -R 80:localhost:8000 nokey@localhost.run`. The tunnel provider relays the traffic, so use it only with synthetic documents. |

## Pipeline

| # | Stage | What happens | AI? |
|---|---|---|---|
| 1 | **Extract** | CSV/XLSX are parsed by code. The parser infers the sign convention from the balance chain and handles newest-first exports. PDFs and photos are transcribed by Claude into a strict JSON schema, *exactly as printed*: no arithmetic, no corrections. | PDFs and images only |
| 2 | **Verify** | Code recomputes everything: the running-balance chain row by row, opening + activity = closing, printed totals, and dates inside the period. A row whose direction was misread is auto-corrected **only** when the balance chain proves it. Breaks are reported with a hint (a difference divisible by 9 means a likely transposition). Receipts are checked too: lines = subtotal, subtotal + tax + tip = total, the tax rate is plausible for the province, and CRA documentation thresholds apply. | No |
| 3 | **Match** | Overlapping uploads (the same statement as PDF and CSV) are de-duplicated. Identical charges on the same statement are kept, because both left the account, and flagged as possible double billing. Transfers between the business's own accounts are paired only with evidence (same amount, within 4 days, a transfer pattern or the account's last 4 digits) and booked once. Receipts are matched to payments on amount (exact, ±0.05, or within a tip window), date, merchant similarity and card last 4. | No |
| 4 | **Chart of accounts** | Built from three sources, described below. The AI can only *suggest* a new account, and it stays pending until approved. | Suggest only |
| 5 | **Categorize** | Decided in this order of authority: transfer match → client memory → rules → AI. Guardrails then re-check every proposal, whichever layer made it. | Leftovers only |
| 6 | **Journal** | Deterministic `Decimal` code turns the chosen accounts into balanced entries: largest-remainder allocation to the cent, receipt line splits, and tax treatment. The AI never writes an amount. | No |
| 7 | **Reconcile** | GL vs statement closing balance per account, trial balance, P&L, findings, close-readiness score, and the Sol insights preview. | No |

## Chart of accounts

The chart combines three sources:

- **Industry template.** Café/restaurant, contractor, professional services, retail/e-commerce or general. The industry is inferred from the transactions (Sysco, espresso, Square and so on), or set in the profile, in which case the system flags when the data disagrees.
- **What the data proves.** One GL account per real bank or card account, so each can reconcile. One clearing account per payment processor. Petty cash, a loan liability, and a savings account seen only in transfers.
- **Policy.** GST/HST payable for a registrant. Equity by legal structure: Due to Shareholder for a corporation, Owner's Capital and Drawings for a sole proprietor. Suspense, and Opening Balance Equity.

Each account shows its origin, the evidence for it, its usage and examples.

## How the rules and the AI work together

**Rules are the first authority.** `metz/rules.py` (rules/1.4) covers:

| Rules | What they catch |
|---|---|
| R01–R03 | Card payments and own-account transfers |
| R04–R07 | Loan proceeds and repayments, interest charged and earned |
| R08, R11 | Bank and merchant fees |
| R12–R16 | Payroll, sales-tax, payroll and corporate-tax remittances |
| R17–R18 | Owner contributions and withdrawals |
| R19–R23 | Cash, cheques and e-Transfers |
| R24–R26 | Rent, refunds and chargebacks |

On top of these sits a merchant knowledge base mapped to industry-specific accounts.

**How a rule hit is used:**
- A hit at confidence ≥ 0.85 is final.
- A weaker hit is passed to the AI as a *prior* (`rule_hint`). The AI may agree, or disagree with evidence.

**The AI receives only the leftovers**, plus receipts that need line-level coding. It gets them in batches with:
- the business profile
- the chart of accounts (codes are an enum in the output schema, so it can't invent one)
- the accounting policies

It returns:
- an account and the nature of the transaction
- a calibrated confidence and its evidence
- an alternative account
- `needs_human` and **one specific question for the owner**

**Confidence is recalibrated by code**, not taken at face value:
- capped at 0.93
- −0.12 when the AI disagrees with the rule prior
- +0.04 when receipt lines support the decision
- −0.04 when the AI offers an alternative

Anything below 0.80, or with a review reason, goes to the review queue.

**Guardrails are code**, and they apply to the AI *and* to humans:
- Loans, transfers, owner money and card payments can never be revenue.
- Processor payouts must go to clearing.
- The direction must make sense for the account type.
- Balance-sheet natures must land on balance-sheet accounts.
- The capitalization threshold is enforced.
- A personal-use screen runs on every proposal.
- Accounts must exist and be approved.

A vetoed proposal falls back to the rule prior if that passes, otherwise to Suspense, and is marked for review.

**Client memory:** when a person corrects a category and ticks *remember*, it becomes a tenant-scoped rule. It applies immediately to similar transactions and to future uploads, with no AI call and no cost.

## Accounting treatment

- **Processor and delivery payouts** (Square, Stripe, Uber Eats…) go to a clearing account, not sales. They are net of fees, refunds and chargebacks, and include sales tax. Sales are recognized from the processor's report, and the P&L says so instead of overstating revenue.
- **Owner money:**
  - A corporation books it to Due to Shareholder.
  - A sole proprietor books it to Capital or Drawings.
  - Personal items paid by the business go to the owner, with no ITC.
- **Receipts** are split line by line:
  - Recoverable GST/HST (or QST) on business lines → ITC.
  - PST and US sales tax stay in the cost.
  - Tax on personal lines is never claimed.
  - Meals and entertainment claim only **50%** of the tax (ETA s.236), and the expense is flagged as 50% deductible (ITA s.67.1).
  - A tip or terminal difference is spread over the business lines and disclosed.
- **Loan payments** are booked to the liability and flagged for a principal/interest split, which needs the lender's statement.
- **Equipment** at or above the capitalization threshold (default $2,500) is capitalized and confirmed with a person.
- **Opening balances** go to Opening Balance Equity until the prior-year balance sheet is loaded. Tax and payroll liabilities that show a debit (remittances for an earlier period) are explained rather than hidden.
- **Unmatched receipts:**
  - An invoice books to Accounts Payable.
  - Cash books to Petty cash.
  - A card not among the uploads books to Due to Shareholder, pending confirmation.

## Claude API usage

The code is in `metz/llm.py`, with prompts in `metz/prompts.py` (`extract.v3`, `classify.v3`).

- Official `anthropic` SDK. The default model is `claude-opus-5-5`, configurable through `METZ_EXTRACT_MODEL` and `METZ_CLASSIFY_MODEL`.
- Effort is set through `METZ_*_EFFORT`. Responses are streamed and read with `get_final_message()`.
- **Structured outputs** via `output_config.format` (JSON schema). The schema's enums restrict account codes and natures.
- **Refusal fallbacks** use the server-side fallback beta (`fallbacks="default"`). If a safety classifier declines, the API re-runs the request on a fallback model in the same call. Disable it with `METZ_REFUSAL_FALLBACKS=0`. A refusal that still occurs becomes a document error or a review item, never a crash.
- The system prompt is cached (`cache_control`). PDFs are sent as document blocks; large phone photos are EXIF-rotated and downscaled before sending.
- Every call is audited: model, prompt version, input hash, tokens (including cache reads), cost and latency. The **Audit & cost** page projects the cost of 1,000 bank transactions + 100 receipts from the run's *observed* usage.

### Cost levers

- **CSV/XLSX exports** cost $0 to extract.
- **Rules and memory** remove most lines from AI categorization; the share sent to AI is shown per run.
- **A cheaper model** (for example `claude-haiku-5-5` for categorization) is a configuration change. It should be adopted only after it matches accuracy on a labelled regression set.

## Security and isolation

- Every API call carries a tenant id. A run, its files and its learned rules are visible only to that tenant; other tenants get a 404.
- Optional access code.
- Upload limits: 12 files, 15 MB each, 32 MB per analysis (configurable). At most 3 concurrent runs.
- Public deployments: a daily AI spend cap, a per-visitor hourly limit on analyses, and a memory cap on stored uploads (see [Settings for a public URL](#settings-for-a-public-url)).
- All document text is HTML-escaped in the UI.
- Synthetic sample data only.

## Limitations

This is a prototype, not a ledger. Known gaps:
- Runs are in-memory only.
- There is no posting integration, by design.
- Processor sales reports, payroll registers and loan schedules aren't ingested yet; the findings ask for them.
- Accuracy targets (≥95%) need a labelled evaluation set built from real client data before they can be claimed.

## Layout

```
server.py            stdlib HTTP server + JSON API
metz/ingest.py       format detection, CSV/XLSX parser, Claude extraction
metz/validate.py     statement + receipt verification
metz/matching.py     duplicates, transfers, receipt ↔ payment
metz/coa.py          industry templates, roles, chart builder
metz/rules.py        deterministic rules + merchant knowledge base
metz/categorize.py   memory → rules → AI → guardrails, confidence calibration
metz/ledger.py       journal entries, tax splits, TB, P&L, reconciliation
metz/findings.py     findings, close readiness, Sol insights
static/              single-page UI (no framework, no external requests; Inter font bundled, SIL OFL)
samples/             synthetic documents + recorded extractions
tests/               unittest suite + fake SDK for the AI path
```
