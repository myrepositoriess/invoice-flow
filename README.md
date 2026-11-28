# Invoice Flow: intelligent invoice processing (prototype)

**AI proposes, deterministic rules decide, humans authorize.**

A working prototype of TechGlobal's AI-assisted accounts-payable pipeline. It covers shared-mailbox intake, extraction with evidence, normalisation, enrichment against mock enterprise systems, versioned business rules, routing, human review that resumes where it stopped, and P2P submission that survives lost responses without creating duplicates.

| Document | What it covers |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Architecture blueprint: components and boundaries, state machine, lineage model, submission sequence, platform concerns, release scoping |
| [`docs/BRIEF.md`](docs/BRIEF.md) | Technical implementation brief (≤3 pages, sections A–D) |
| [`reports/eval_report.md`](reports/eval_report.md) | Golden-set evaluation output |
| [`AI_USAGE.md`](AI_USAGE.md) | AI-assisted development disclosure |

## Quick start (about 2 minutes)

```bash
# Python 3.11+, plus the tesseract binary for the scanned-invoice case (apt install tesseract-ocr / brew install tesseract)
pip install -r requirements.txt

python -m invoiceflow demo     # scripted end-to-end walkthrough: start here
python -m invoiceflow eval     # golden-set evaluation; exits non-zero if a safety gate fails
python -m pytest -q            # 33 tests
```

`make demo`, `make eval`, `make test` and `make samples` do the same.

## What the demo shows

1. **Intake:** 18 emails arrive. A redelivered message is ignored, an email with no attachment is archived as correspondence, and an email with two invoices becomes two cases.
2. **Processing:** 5 invoices go straight through. The rest stop for a stated reason: a price variance over 2%, a PO balance exceeded, a closed PO, an ambiguous supplier ("Globex" matches two), a non-PO invoice, totals off by $5, an OCR scan, an inactive supplier, a re-sent invoice, a 2024 legacy duplicate, and a layout the extractor has never seen.
3. **Evidence:** for any case, every field shows its final value, where it came from (`document`, `enterprise` or `human`), its confidence and the exact line on the page, followed by every rule result.
4. **Human in the loop:** a viewer is refused. A specialist approves a price variance with a reason. Totals that don't add up can only be *corrected*, not approved. The supplier is resolved, then the non-PO approval is refused for the specialist and granted to the manager. OCR values are verified, and a closed-PO invoice is rejected.
5. **Resume without redoing work:** after a correction, generation 2 runs only `validate → decide → submit`.
6. **Lost response:** P2P accepts NW-88400 but the response times out. The case becomes `SUBMISSION_UNKNOWN`; the reconciler looks it up, finds it and marks it submitted. **P2P still holds exactly one record.**
7. **Trace:** all five lineage layers of a corrected total, from document text to the human correction to the P2P reference.

## Try it yourself

```bash
python -m invoiceflow reset && python -m invoiceflow ingest && python -m invoiceflow run
python -m invoiceflow queue                         # review queue
python -m invoiceflow show C0002                    # evidence view
python -m invoiceflow approve C0002 PRICE_VARIANCE --user alice --reason "Contract amendment #7"
python -m invoiceflow correct C0012 total 2500.00 --user alice --reason "Supplier confirmed by phone"
python -m invoiceflow resolve-supplier C0005 SUP-004 --user alice --reason "UK freight forwarder"
python -m invoiceflow approve C0005 NONPO_APPROVAL_REQUIRED --user bob --reason "Q4 expedite"
python -m invoiceflow steps C0012                   # what ran in each generation
python -m invoiceflow events C0014                  # audit log
python -m invoiceflow trace C0002 "lines[1].unit_price"
python -m invoiceflow run --now                     # fast-forward scheduled reconcile/retry jobs
python -m invoiceflow p2p                           # what the downstream system holds
python -m invoiceflow serve                         # REST API → http://127.0.0.1:8000/docs (header X-User: alice|bob|carol)
```

Users: `alice` (AP specialist), `bob` (AP manager), `carol` (viewer).

## Repository layout

```
invoiceflow/
  intake.py           mailbox events → cases (Message-ID + sha256 dedupe)
  documents.py        text layer → OCR fallback; classify invoice / not / uncertain
  extraction/         extractor contract; heuristic (default); Claude (structured output + quote verification)
  normalize.py        numbers, dates, terms, invoice-number key; refuses to guess ambiguous formats
  enrich.py           legal entity, supplier candidates + resolution, PO lookup, PO-line matching
  rules/              versioned rule engine + the TechGlobal AP rules
  decision.py         rule results → one route
  workflow.py         persisted state machine, resume pointer, job runner with retry/backoff
  review.py           correct / verify / resolve / approve / reject, with RBAC and audit
  submission.py       registry claim + outbox + lookup-before-create + reconcile
  trace.py            field-level lineage
  evaluation.py       golden-set evaluation + CI gates
  enterprise/         mock Supplier Master, PO, Org, Registry, users, and a deliberately non-idempotent P2P
data/
  enterprise/         seed data for the mock systems
  documents/ inbox/   generated invoices and emails (scripts/generate_samples.py)
  golden/labels.json  ground truth for every document and email
```

## Implementation depth

The area built in depth is the **validation, routing and resumable-workflow core, with reliable downstream submission**: versioned pure-function rules with role-scoped approvability, routing that never lets confidence alone authorise anything, step-level persistence with a resume pointer, four layers of duplicate protection, and submission that is correct under timeouts. Extraction is deliberately simpler (a deterministic heuristic, plus an LLM extractor behind the same contract), because extraction quality keeps improving with every model release, while getting payments right doesn't come from a better model.

## Known limitations (deliberate for the prototype)

- One invoice per attachment. Multi-invoice PDFs and credit notes are v2.
- Freight and discounts are checked at header level, not allocated to PO lines. There is no goods-receipt (3-way) match.
- The review interface is the CLI and REST API. There is no UI and no page-image highlighting yet.
- SQLite and an in-process job runner stand in for Postgres and Temporal. Single process.
- The Claude extractor is unit-tested but wasn't run live in the build environment (see `AI_USAGE.md`).
