# Scope of work: coverage

How the prototype meets each item in the METZ scope of work, where to see it, and what is still open. **Done** means it is implemented, exercised by the sample set and covered by tests or the evaluation. **Partial** means part of it works; the gap is stated.

Figures quoted below come from the bundled synthetic sample (Northside Café, two locations, November 2026) and the rules-only evaluation.

## 1. Intelligent document processing

| Requirement | How | Where | Status |
|---|---|---|---|
| Bank and credit-card statements | PDF/photo: Claude transcribes into a JSON schema exactly as printed. CSV/XLSX: parsed by code, which infers the sign convention from the balance chain. | `ingest.py`, Documents tab | Done |
| Receipts and invoices | Line items, taxes, tip, supplier tax number, bill-to and due date. Invoices issued *by* the business are recognized as sales invoices. | `ingest.py`, Documents tab | Done |
| CSV / Excel | Parsed without AI; headers decide whether a file is a bank export, payout report, financial statement or ledger export. | `ingest.py`, `sources.py` | Done |
| Scanned and digital PDFs | Sent to Claude as documents or images; photos are rotated and downscaled first. | `ingest.py` | Done |
| Prior-year financial statements | Balance sheet, income statement and trial balance, with bracketed negatives and subtotal rows skipped. A balance sheet must satisfy assets = liabilities + equity. | `sources.py`, Documents tab | Done for CSV/XLSX. PDF statements use the same extraction schema but have no test sample yet. |
| Accounting-system exports | General-ledger export (date, account, description, debit/credit, location/class) used as history. | `sources.py`, `history.py` | Done for a generic GL CSV/XLSX. Vendor-specific formats beyond these headers are not mapped. |
| POS and payment-processor reports | Payout report per payout: gross sales, discounts, tax, tips, refunds, chargebacks, fees, net and location. Arithmetic is checked row by row. | `sources.py`, `settlement.py` | Done (Square-style CSV; other processors with similar columns) |
| Extract, normalize, validate; trace to the source row | Every transaction, receipt, payout and statement line keeps its document, page and row. Code re-checks balance chains, totals, tax rates and payout arithmetic before anything is booked. | `validate.py`, "View source" in the transaction drawer | Done |

## 2. AI-powered chart of accounts

| Requirement | How | Where | Status |
|---|---|---|---|
| By industry | Templates for café/restaurant, contractor, professional services, retail/e-commerce and general; the industry is inferred from the data (97% for the sample) or set in the profile. | `coa.py` | Done |
| Operating model, multi-location | Locations from the profile, payout reports and ledger history; a P&L for each location. | `settlement.py`, `ledger.py`, Financials | Done |
| Legal structure | Equity accounts by corporation, sole proprietor or partnership. | `coa.py` | Done |
| Historical financial information | Prior statement lines and ledger accounts are mapped onto the chart (synonyms, then name matching, then Claude for leftovers, with the type checked in code). Unmatched lines become the client's own accounts, and prior amounts are shown. | `history.py`, Chart of accounts | Done |
| Transaction patterns | One account per real bank/card account, a clearing account per processor, loans, savings, receivables and tips payable when the data shows them. | `coa.py`, `ledger.py` | Done |
| Evidence, editable, approval | Each account shows its origin and evidence. A person can rename accounts and must approve the chart; AI-suggested accounts stay pending. | Chart of accounts | Partial: adding, merging or deleting accounts by hand is not in the UI yet. |

## 3. Intelligent transaction categorization

| Requirement | How | Where | Status |
|---|---|---|---|
| Merchant, description and amount | Merchant normalization, knowledge base, rules (rules/1.4). | `merchants.py`, `rules.py` | Done |
| Historical patterns | A per-client classifier trained on the ledger export. It decides consistent suppliers; it never decides person-to-person transfers or merchants with several possible categories on its own. Past bookings that break policy are not learned. | `history.py` | Done |
| Receipt and invoice line items | Receipts are coded line by line, with personal lines going to the owner. | `categorize.py` | Done |
| Industry context | Industry-specific accounts and knowledge-base mapping. | `coa.py`, `merchants.py` | Done |
| Previously approved decisions | Corrections saved with *remember* apply to similar merchants immediately and in future uploads, and feed the history classifier. | Review, `store.py` (memory) | Done |
| Department / location | From the description, payout report or client history (≥ 80% of past rows). | `categorize.py` | Done |
| Supporting documents | Receipts and invoices matched to payments; sales invoices matched to customer payments. | `matching.py`, `settlement.py` | Done |
| Controlled supplier research | Web search only for merchants still unknown, above a materiality floor, at most 4 per run. Only the merchant name and country are sent; results are cached per client, cost-tracked, and used as evidence for one re-classification that still passes the guardrails. | `research.py`, Audit & cost | Done (AI mode only) |
| Business, personal, assets, liabilities, transfers, financing, owner contributions and distributions, revenue | Each decision has a *nature*; code guardrails enforce it (for example, loans, transfers and owner money can never be revenue). | `categorize.py` | Done |
| Recognize insufficient information | Confidence recalibrated by code; below 0.80 or any review reason goes to the review queue with one question for the owner; nothing is guessed in rules-only mode. | Review | Done |

## 4. Accounting reasoning and reconciliation

| Requirement | How | Status |
|---|---|---|
| Bank and credit-card reconciliation | GL balance against each statement's closing balance, to the cent (sample: both accounts reconciled). | Done |
| Receipt matching | Amount (exact, ±0.05 or within a tip window), date, merchant similarity, card last 4. | Done |
| Internal transfers | Paired only with evidence and booked once. | Done |
| Duplicates | Duplicate files and overlapping exports removed; identical charges kept and flagged as possible double billing. | Done |
| Processor settlements | Payouts booked from the processor report into sales, fees, refunds, tax and tips; clearing settles per deposit; in-transit payouts flagged. Payouts without a report stay in clearing and revenue is marked incomplete. | Done |
| Merchant fees, refunds, chargebacks | From the payout report, with the tax on refunds reversed. | Done |
| Loan principal and interest | Split using the rate on the prior balance sheet or the profile. | Partial: an estimate until the lender's amortization schedule is ingested; flagged as such. |
| Equipment capitalization | At or above the threshold, capitalized and confirmed with a person. | Done (no depreciation run) |
| Accounts payable and receivable | Unmatched supplier invoices to AP; sales invoices to AR, cleared by the customer's payment. | Done |
| GST/HST | Input tax credits on business lines, none on personal lines, 50% on meals; tax collected on sales and payouts; provincial rates checked. | Done |
| Split transactions | Receipt line splits; payout splits; loan split. | Done |
| Multi-location expense allocation | Direct lines stay at their location; shared lines allocated by sales share or equally; locations sum to the company P&L to the cent. | Done |
| Missing transactions and discrepancies | Balance-chain breaks, deposits without a report, payouts without a deposit, statements referenced but not uploaded, unmatched receipts, opening balances that don't tie out. | Done |
| Structured, balanced proposals | Every entry is balanced `Decimal` arithmetic, linked to its sources, and stays *proposed* until a person approves it. | Done |

## 5. Financial intelligence (Sol)

| Requirement | How | Status |
|---|---|---|
| Performance, profitability, cost and margin analysis | Revenue, gross margin, operating expenses, net result, cost of sales %, labour %, prime cost, occupancy %, card-fee rate, top cost lines, results by location. | Done |
| Revenue and expense trends | Weekly revenue against spending; comparison with last year's monthly average from the prior income statement. | Done. Month-over-month trends need several periods uploaded. |
| Cash-flow monitoring | Opening and closing cash, operating, investing and financing flows, money moved to savings, daily burn, days of cash on hand, fixed commitments. | Done |
| Anomalies and unusual spending | Possible duplicates, outliers (robust z-score, first-time large vendors), personal spending, cost lines far above last year. | Done |
| Business-specific recommendations and risks | Each tied to the facts that motivate it, with impact and effort. | Done |
| Close readiness | Score and open checklist items. | Done |
| Plain-language statements | Income statement, balance sheet and cash flow explained for the owner; Ask Sol answers questions. | Done |
| Supported by verified data and traceable evidence | Sol may use only ~90 code-computed facts, each linked to transactions, accounts, documents or entries. Code removes any item that cites nothing or contains a number not in its cited facts (sample: 29 of 29 items pass; the tests prove invented figures are removed). | Done |
| Recognize limitations | Facts carry *estimate* or *incomplete* status and caveats; a limitations list says what the data can't show; Ask Sol says when a question can't be answered and what data it would need. | Done |

## 6. AI architecture and reliability

| Requirement | How | Status |
|---|---|---|
| Deterministic logic + structured automation + ML + LLMs | Rules and `Decimal` ledger code; a per-client classifier trained on history; Claude for reading documents, leftovers, mapping, research and narrative. | Done |
| Reliable, testable calculations | All amounts in code; 54 unit and end-to-end tests. | Done |
| Structured outputs with schema validation | JSON schemas with enums for account codes, natures and fact ids; results re-checked in code. | Done |
| Confidence scores and human review | Recalibrated confidence; review queue; approval required for every entry. | Done |
| Independent verification | Guardrails re-check every proposal (AI or human); Sol's output is re-checked against the facts. | Done |
| Error handling and retries | SDK retries (3) with timeouts; refusals use server-side fallbacks, then become review items; rules-only fallback when AI is unavailable or over budget. | Done |
| Model and prompt versioning, audit trail | Every call logs model, prompt version, input hash, tokens, cost and latency; human actions are logged with the reviewer's name. | Done |
| Client-specific corrections and learning | Tenant-scoped memory; history classifier per client. | Done |
| Cost monitoring | Cost per call and per run, daily budget cap, projected cost per 1,000 transactions, share decided without AI (sample: 100% in rules-only mode). | Done |
| Model evaluation and regression testing | `eval/run_eval.py` scores the acceptance targets on labelled sets and fails on regression against `eval/baseline.json`; `--ai` scores the Claude path. | Done. The labelled sets are small (see below). |
| Privacy and tenant isolation | Every request is scoped to a tenant id; runs, memory, history and research caches never cross; supplier research sends only a merchant name and country. | Partial: no user accounts, encryption at rest or data retention policy yet (prototype). |
| Never post unapproved entries or release statements | No posting code path; statements are labelled proposed and unaudited; entries in Suspense or out of balance cannot be approved. | Done |
| High accuracy without unnecessary AI cost | AI sees only what transfers, invoices, memory, rules and history could not decide; CSV exports cost $0 to read. | Done |

## Acceptance targets

Measured by `python3 eval/run_eval.py` (rules only) on three labelled sets: the café sample, a contractor and a professional-services firm (97 eligible lines).

| Target | Required | Result |
|---|---|---|
| Categorization accuracy on eligible lines | ≥ 95% | 100% (97 of 97) |
| Chart-of-accounts alignment | ≥ 90% | 100% |
| Required cash, bank, card and clearing accounts | all | 100% |
| Loans or transfers booked as revenue | none | 0 |
| Balanced outputs | all | 100% |
| Reconciled to verified source data | all | 100% |
| Traceable calculations and recommendations | all | 100% |
| Uncertain lines escalated | all | 100% (13 of 13) |
| Unauthorized posting or cross-client exposure | none | 0; 7 of 7 isolation checks pass |

**How to read these numbers.** The sets are small and hand-labelled, and the rules were built alongside them, so 100% here shows the targets are measurable and enforced, not that real-world accuracy is 100%. Before the ≥ 95% target can be claimed for clients, it has to be measured on a larger labelled sample of real client data, and the AI path measured with real credentials (`--ai`).

## Removed as unnecessary

- **The old "Sol insights" preview** on the Overview. Its insights were written by fixed code and could not be checked against evidence; it is replaced by the Sol analysis and a short summary on the Overview.
- **"Quick share from a laptop"** in the README. It routed traffic through a third-party tunnel; Render is the supported way to share the demo.

## Next steps

1. Label a larger sample of real client transactions and run `eval/run_eval.py --ai` on it.
2. Ingest payroll registers and loan amortization schedules, replacing the net-pay and loan-split estimates.
3. Add, merge and delete accounts by hand in the Chart of accounts page.
4. User accounts, encryption at rest and a retention policy before any real client data is uploaded.
5. A posting integration (for example to the client's accounting system) that only sends approved entries.
