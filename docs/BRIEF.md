# Invoice Flow: Technical Implementation Brief

*Three pages. The architecture diagrams are in `ARCHITECTURE.md`; the evidence is in `reports/eval_report.md`.*

**Core principle.** Getting money movement wrong costs far more than being slow. A wrong automatic payment is expensive and hard to reverse, while an extra minute of review is cheap. So the system has one probabilistic step (reading the document) and every step after it is deterministic. **AI proposes, rules decide, humans authorize.** In the prototype, the area I built in depth is the **validation, routing and resumable-workflow core, with reliable downstream submission**. I chose it because extraction keeps improving with every model release, but no better model makes payments safe.

## A. Document understanding and data extraction

**Layouts.** Each document goes through: text layer (pdfplumber) → OCR fallback (Tesseract) when there is no text layer → extraction. The extractor is behind an interface with three implementations:
1. a **label-driven layout heuristic** (offline, deterministic, free; the prototype default),
2. **Claude with structured tool output** (`extraction/claude.py`, tested with a fake client),
3. a managed document-AI service (not built; same contract).

In production I'd run the heuristic or a template as a first pass and the LLM on every document, and treat **disagreement between two independent extractors** as the confidence signal. Templates are worth building only for the top suppliers by volume, where they are cheaper and exactly repeatable.

**Evidence.** Every value carries the verbatim line it came from (page, character offsets, text method). The LLM must return a `_quote` for each field. If the quote can't be found in the document text, the value is marked *unverified* and its confidence capped at 0.4, so a hallucinated PO number can't get through (tested).

**Confidence.** Self-reported model confidence isn't used. Confidence comes from how the text was obtained (text layer 0.95, OCR 0.75), whether the value could be verified, and whether it normalised cleanly. Arithmetic checks act as a second, independent check on amounts. Fields below 0.85 must be verified by a person. OCR output therefore never auto-submits; a reviewer confirms it in one action.

**Missing, conflicting or uncertain values.** Missing values stay missing (`REQ-001` fails the invoice). They are never filled in. A second, different value for the same field lowers confidence and logs a warning. A document that looks like a bill but has an unknown layout is classified *uncertain* and sent to a human, not dropped as "not an invoice". Scenario 18 (a layout the extractor has never seen) proves the fail-safe: 8 of 9 fields are missed and the invoice goes to correction, with zero false submissions.

## B. Enterprise enrichment and business logic

**Supplier and PO.** The PO is looked up first, because it can back up a name match. Supplier candidates are ranked: tax ID (1.0) > exact legal name or alias (0.92) > fuzzy match (≤0.85), with a penalty when the tax ID contradicts the master. The supplier is **resolved only** on a unique tax-ID match, a single strong name match, or a name match that agrees with the PO's supplier. Otherwise the ranked candidates and reasons go to the reviewer (e.g. "Globex" → Globex Consulting GmbH and Globex Logistics Ltd). The legal entity comes from the bill-to block via the org directory. Unlike supplier matching, this compares names *with* legal suffixes, because "TechGlobal Inc." and "TechGlobal Ltd" are different companies. This was a real bug found during the build. PO lines are matched by description similarity and need a clear margin over the runner-up. An unmatched or ambiguous line becomes `PO_LINE_UNMATCHED` and is never assigned automatically.

**Deterministic vs AI-assisted.** Deterministic: normalisation, all arithmetic, tolerances (±$1.00 on totals; 2% unit-price variance, measured before tax), PO status and balance, the duplicate key, supplier status and entity authorisation, routing, and authorisation of humans. AI-assisted (proposes only): reading values from documents, and in later releases ranking supplier/PO-line candidates and drafting supplier queries.

**Defining, testing and versioning rules.** Each rule is a small pure function with `@rule(id, semver, description)`. Its result says whether it can be approved, and by which minimum role (`review`), or must be fixed in the data (`fail`). The ruleset hash is stamped on every validation run, so any past decision can be replayed against the exact rules that made it. Thresholds live in `config.py` next to the rules. Adding a rule means adding a function, a test and a golden scenario.

**Never substituting business data.** Enterprise values sit in their own layer and override document values when the invoice is submitted (e.g. payment terms come from the master; a disagreement shows up as `TERMS_DIFFER`). The original stays visible. Nothing writes to the Supplier Master or PO system: the adapters have no write methods.

## C. Workflow orchestration and extensibility

**Structure.** Eight steps (read → classify → extract → normalize → enrich → validate → decide → submit). Each step is a function from (case, invoice) to (next step, state, output), so steps can be changed independently. Each step's output and component version are saved. A durable job queue drives the steps. In production this maps directly onto Temporal activities.

**State across asynchronous work and human review.** The case row holds the canonical invoice (all five lineage layers), the `next_step` pointer and a `generation` counter. A human action writes a correction or approval layer, then **resumes at the earliest affected step**: `enrich` for identity or linking fields, `validate` for amounts and approvals. Extraction is never repeated. A test asserts that generation 2 of a corrected case runs exactly `validate → decide → submit`.

**Retries and partial failure.** A transient error (e.g. P2P returns 503) retries the *same* step with exponential backoff, up to 3 times, then dead-letters the job. Earlier step outputs are reused (tested: extraction runs once). Unexpected errors park the case as `FAILED` with the stack trace stored on the step run.

**No duplicate processing.** Four layers, each tested: Message-ID dedupe (a redelivered email) → sha256 dedupe (the same file forwarded again) → the business key in the Invoice Registry (`supplier | entity | normalised invoice #`; catches a re-sent invoice with different bytes and the 2024 legacy record) → an atomic registry claim, plus an outbox with **lookup before create**. A **timeout is treated as UNKNOWN**: the reconciler looks the invoice up before any retry. The mock P2P is deliberately non-idempotent, and a test shows that a blind retry would have created a second invoice.

**Evolution.** New document types mean a new classifier label plus an extractor profile. New enterprise systems mean a new adapter behind the same interface. New rules mean a new function. New routes mean an entry in `ROUTE_BY_CODE`. Moving to Temporal, Postgres or a real ERP changes `app.py` (the composition root), not the steps.

## D. Governance, traceability and evaluation

**Tracing.** `trace(case, field)` (CLI, and the API at `/cases/{id}/trace/{field}`) returns the document snippet with page and offsets, the extractor and its version, the normalisation note, the enterprise source record, any human correction (who, role, reason, time), the rules that read the field, and the P2P reference it was submitted under. The `provenance` value on each field (`document | enterprise | human`) separates AI-derived values from authoritative ones in every view.

**Corrections and approvals** are stored on the invoice (`correction`, `approvals[]`) *and* as append-only events with before and after values. Reviewer identity comes from the directory, and every approval requires a reason. A non-PO approval requires `ap_manager`. Arithmetic, closed-PO, inactive-supplier and duplicate failures can't be approved at all, only corrected or rejected. There is no AI principal in the directory.

**Regression testing.** Run `python -m invoiceflow eval` against 17 labelled documents and 18 emails covering every row of the brief's scenario table. It reports extraction accuracy per field, confidence calibration, route accuracy, **false auto-submits (CI gate: must be 0)**, missed STP, **downstream duplicates (CI gate: must be 0)**, STP rate and exception mix. Any change to a rule, prompt, model or threshold has to pass this. Hard truth: on the 16 known-layout documents, extraction is 100% accurate because the heuristic was developed on them. That makes the set a regression suite, not proof that the approach generalises. The unseen-layout case is the honest generalisation test, and the plan is to grow the golden set from real, PII-scrubbed invoices that AP specialists label in shadow mode.

**Observability per run.** The case's event log, its step runs with component versions, the ruleset version, the route and its reason codes, time in each state, and submission attempts and outcomes. In production these become OTel spans with the case ID as the trace ID, plus business metrics: STP rate, exceptions by route, time to clear an exception, and the age of unknown submissions.

**Sensitive data.** Originals are stored content-addressed and encrypted, with retention set by legal entity. Bank details are masked in views and never taken from invoice text. A changed bank account on an invoice should go to vendor management as possible fraud, never into the payment run. PII is redacted before any LLM call, using a zero-retention endpoint. Access to cases follows legal entity and role.

**Key assumptions.** One invoice per attachment. Tolerances and balances are measured before tax. Freight and discounts are header-level, not allocated to lines (v2). PO balances are consumed when P2P creates the invoice. "$" alone is ambiguous and never mapped to USD without an ISO code or PO currency. These, and their trade-offs, are discussed in `ARCHITECTURE.md`.
