# Invoice Flow – System Architecture Blueprint

*Updated Nov 30, 2026 · synced to the prototype at commit `afbd060`*

Invoice Flow is a pipeline of single-purpose steps around one persisted case record: AI proposes values, deterministic rules decide, people authorize, and one submitter writes to P2P. Section 1 shows the end-to-end architecture, section 2 answers each responsibility the brief lists, split into the initial release and later releases, and section 3 explains why the boundaries sit where they do. Implementation detail is in the appendix.

## 1. End-to-end architecture

Each band is a boundary with its own contract. Everything except the dashed exception agent (a later release) is in the initial release and runs in the prototype today; the external systems are mocked in the prototype.

```mermaid
flowchart TB
  subgraph Intake["Intake and storage"]
    MB[["Shared mailbox<br/>(external)"]] --> IN["Intake service<br/>Message-ID + SHA-256 dedupe"]
    IN --> DS[("Document store<br/>content-addressed")]
    IN --> JQ[("Job queue<br/>claimed once")]
  end
  subgraph Interp["Document interpretation (proposes)"]
    RD["Read document<br/>text layer, then OCR"] --> CL["Classify<br/>invoice / not / uncertain"] --> EX["Extract (AI)<br/>heuristic or Claude, quoted"]
  end
  subgraph Core["Deterministic core (decides)"]
    NO["Normalize"] --> EN["Enrich"] --> VA["Validate<br/>18 versioned rules"] --> DE["Decide<br/>one route"]
  end
  subgraph Orch["Orchestration and review"]
    WF["Workflow engine<br/>step runs, resume pointer"]
    RV["Review service<br/>roles, reason required"]
    EV[("Event log<br/>lineage, alerts")]
    AG["Exception agent<br/>(planned, v3)"]
  end
  subgraph Int["Enterprise integration"]
    AD["Enterprise adapters<br/>read-only"]
    SU["Submitter<br/>registry claim, outbox, lookup before create"]
  end
  SM[["Supplier Master"]] --> AD
  PO[["PO system"]] --> AD
  SU <--> REG[["Invoice Registry"]]
  SU --> P2P[["P2P platform"]]
  JQ --> RD
  EX --> NO
  EN -. reads .-> AD
  DE -->|auto / after review| SU
  DE -->|exception| RV
  RV -->|resume at enrich or validate| WF
  AG -. proposes only .-> RV
  style AG stroke-dasharray: 5 5
```

The flow of one invoice:

1. **Intake.** A mailbox event arrives; it is deduplicated by Message-ID and attachment hash, the original is stored, a case is created and a `process` job is queued.
2. **Read and classify.** Text comes from the PDF text layer, or OCR for scans. A deterministic classifier labels the document as an invoice, not an invoice, or uncertain.
3. **Extract.** Candidate values, each with the verbatim document text it came from (heuristic extractor, or Claude behind the same contract).
4. **Normalize.** Typed values; ambiguous number and date formats are refused, not guessed.
5. **Enrich.** Legal entity, supplier, PO and PO lines from read-only adapters.
6. **Validate.** 18 versioned rules return pass, info, review or fail.
7. **Decide.** One route: straight through, one of six review queues, or duplicate.
8. **Review, if needed.** A person corrects, verifies, resolves or approves; the case resumes at enrich or validate.
9. **Submit.** Registry claim, outbox, lookup, then create. An unknown outcome is reconciled by lookup before any retry.

Every step writes its output to `step_runs` and an event to the append-only log.

## 2. Responsibilities by area

Each table answers the brief's questions. "Initial release" is what v1 ships and the prototype runs today; "Later releases" is what production or v1.1–v3 adds without moving the boundary.

### 2.1 Invoice intake and document processing

**Boundary:** intake makes delivery idempotent before any expensive or probabilistic work happens.

| Responsibility | Initial release | Later releases |
| --- | --- | --- |
| How email events and attachments enter | Mailbox events replayed from JSON or `.eml` (CLI `ingest`, or `POST` on the API); one case per attachment | Graph or Gmail push connector delivering at least once; supplier-portal intake (v2) |
| Validation | PDF, PNG, JPEG or TIFF up to 20 MB; anything else logged and skipped; emails without attachments archived as correspondence | Malware scanning, sender allow-lists |
| Deduplication | Message-ID (event), SHA-256 (document), supplier + legal entity + normalized invoice number (business key: DUP-001 rule and atomic registry claim) | Same keys, enforced in Postgres |
| Scheduling | Case row plus a `process` job in a durable jobs table; workers claim each job once | Temporal task queues, priority by due date |
| Parsing and interpretation | PDF text layer; Tesseract OCR when there are fewer than 40 characters of text; deterministic classifier: invoice, not an invoice (closed), or uncertain (to a person) | Multi-invoice PDF splitting and credit notes (v2) |
| Storage of originals and extractions | Originals content-addressed in `var/blobs`; page text cached by hash; extractions and lineage on the case record in SQLite | Object store with object lock, KMS and retention per legal entity; Postgres for lineage |

### 2.2 AI and data processing

**Boundary:** extraction is the only probabilistic step; everything that can change a financial outcome is deterministic code.

| Responsibility | Initial release | Later releases |
| --- | --- | --- |
| Where AI, OCR and document intelligence are used | OCR (Tesseract) for scans. AI only in extraction: heuristic by default, Claude behind the same contract with the heuristic as fallback. Classification, matching and decisions use no model. | Managed document-AI as another extractor; LLM ranking of supplier and PO-line candidates; exception agent (v3) |
| Validating structured model output | Strict tool schema, re-validated locally; every value needs a verbatim quote found in the document, otherwise confidence drops to 0.4; Claude–heuristic disagreement caps confidence at 0.80; anything below 0.85 goes to review (CONF-001); instructions inside documents are reported, never followed | Live accuracy and calibration tracking per supplier; reviewer corrections fed into the golden set (v1.1) |
| Supplier and PO enrichment | Read-only adapters. Legal entity from the bill-to; PO looked up first; supplier by tax ID, then exact name or alias, then fuzzy name, resolved only on unambiguous evidence | Real connectors with caching |
| Deterministic normalization, matching and calculations | `normalize.py`: number and date formats, terms, invoice-number key, ambiguous formats refused. `enrich.py`: entity, supplier and PO-line matching with fixed thresholds. Rules MATH-001 to 003 and PO-003/004: line math, totals within $1.00, 2% price tolerance, pre-tax PO balance, all in decimal arithmetic | Freight and discount allocation to lines; 3-way match with goods receipts (v2) |
| Tracing extracted values to source evidence | Five layers per field: document (page, line, offsets, file hash), extracted (extractor version, confidence), normalized, enterprise (source record), human (who, role, reason). Final value is human, then enterprise, then normalized. `trace` shows every layer, the rules that read the field and the P2P record | Page-image highlighting in a review UI (v1.1) |

### 2.3 Workflow orchestration

**Boundary:** the workflow owns order, state and resumption; steps are pure or idempotent and know nothing about each other, retries or people.

```mermaid
stateDiagram-v2
  [*] --> RECEIVED
  RECEIVED --> PROCESSING
  PROCESSING --> NOT_INVOICE: classify
  PROCESSING --> DUPLICATE: duplicate key
  PROCESSING --> AWAITING_REVIEW: exception
  PROCESSING --> READY_TO_SUBMIT: rules pass
  AWAITING_REVIEW --> QUEUED: correction or approval
  QUEUED --> PROCESSING: resume at enrich or validate
  AWAITING_REVIEW --> REJECTED: reject
  READY_TO_SUBMIT --> SUBMITTED
  READY_TO_SUBMIT --> SUBMISSION_UNKNOWN: timeout
  READY_TO_SUBMIT --> AWAITING_REVIEW: P2P rejected
  SUBMISSION_UNKNOWN --> SUBMITTED: found by lookup
  SUBMISSION_UNKNOWN --> READY_TO_SUBMIT: absent, retry same key
  SUBMISSION_UNKNOWN --> MANUAL_RECONCILIATION: 3 attempts used
  PROCESSING --> FAILED: retries exhausted
```

A review action sends the case back to enrich or validate, never to extraction. A timeout after sending is an unknown outcome, resolved by lookup before any retry.

| Responsibility | Initial release | Later releases |
| --- | --- | --- |
| Coordinating processing stages | Fixed step list `read_document → classify → extract → normalize → enrich → validate → decide → submit`; each step returns its next step, new state and output | Temporal workflow; each step becomes an activity unchanged |
| Persisting invoice state | SQLite: the case (state, canonical invoice, `next_step` resume pointer, `generation`), `step_runs` with component versions, append-only `events` | Postgres; workflow history replaces `step_runs` |
| Asynchronous work and retries | Durable jobs table, each job claimed once; transient errors retried with exponential backoff up to 3 attempts, then dead-lettered (FAILED); a reconcile job 30 seconds after an unknown submission | Many workers, SLA timers, priority queues |
| Exceptions | Rules return review or fail results; `decide` routes to one queue (duplicate, needs correction, supplier resolution, supplier issue, PO discrepancy, non-PO approval); an unexpected error parks the case as FAILED with its evidence | Alerts on case age per queue |
| Human intervention | Review service on CLI and REST: correct, verify, resolve supplier, approve, reject; role-checked, reason required, written as a new layer | Web review UI with evidence view, delegation, SSO |
| Resuming after a failure or correction | Resume pointer: identity changes (supplier, PO, entity, currency) resume at enrich, everything else at validate, so extraction never re-runs; a FAILED case resumes from the step that failed | The same, through Temporal signals |

### 2.4 Enterprise integration

**Boundary:** enterprise systems are read through adapters, and one submitter is the only code that writes downstream.

| Responsibility | Initial release | Later releases |
| --- | --- | --- |
| Accessing enterprise data | Typed adapters for Supplier Master, PO system, org directory, user directory, Invoice Registry and P2P, over seeded mocks | Real APIs behind the same adapters; read-only service accounts, caching, circuit breakers |
| Enforcing source-of-truth boundaries | Adapters expose no writes to master data; supplier-owned values (terms, legal name) always come from Supplier Master; a different document value is shown, never written back | Bank-detail changes on invoices routed to vendor management |
| Mapping to P2P | `build_payload`: final values only, matched PO lines, approvals, source document and case reference | Mapping versioned per P2P API version, with contract tests |
| Authorizing submission | Only `AUTO_SUBMIT` (no human input) or `SUBMIT_AFTER_REVIEW` reach submit, which re-checks for open issues; approvals by role (AP specialist or AP manager) | Segregation of duties, approval limits by amount |
| Rate limiting | P2P client spaces calls at 5 per second; transient P2P errors retried with backoff | Per-integration quotas, queue concurrency caps |
| Reconciliation | Registry claim, outbox, lookup, then create. A timeout is unknown, reconciled by lookup after 30 seconds; after 3 attempts, manual reconciliation. The P2P mock is deliberately not idempotent to prove this. | Scheduled status sync of submitted invoices; alerts on aged unknowns |

### 2.5 Platform considerations

| Concern | Initial release | Later releases |
| --- | --- | --- |
| Authentication and authorization | `X-User` header, user directory, roles (viewer, AP specialist, AP manager); no AI identity exists | OIDC with signed role claims; segregation of duties |
| Data storage and retention | SQLite for cases, step runs, events, jobs and outbox; content-addressed document files | Postgres with an insert-only audit table; WORM object store; retention per legal entity (7–10 years is typical) |
| Logging, metrics and tracing | Append-only event log, step runs with component versions, Slack or file alerts, evaluation report with CI gates | OpenTelemetry trace per case; dashboards for STP rate, exception mix, queue age, P2P latency, confidence drift |
| Error handling and recovery | Transient: retry. Permanent: exception to review. Unexpected: FAILED with the resume pointer kept. Unknown submission: reconcile. | Dead-letter dashboards and replay tooling |
| Security and sensitive data | Bank details never taken from invoices; alerts carry identifiers only; master data masked; nothing leaves the machine in heuristic mode | Redaction before LLM calls, zero-retention endpoint, field-level encryption, KMS; remit-to check (closes gap TC-06) |
| Deployment and scaling | Single Python process (CLI and FastAPI) | Containers for intake, workers, reconciler and review API; workers scale on queue depth; extraction cached by document hash |

## 3. Why these boundaries

| Boundary | Why it is drawn there | What it buys |
| --- | --- | --- |
| Extraction is its own step | It is the only probabilistic part | Extractors are swappable and tested against a golden set; a model change can only affect outcomes through values the rules re-check |
| Normalization is separate from extraction | Reading "12.000,00" is a decision about financial meaning | The same result whichever extractor ran; ambiguity escalated |
| Enrichment proposes, resolution is a rule | Name matching is fuzzy | Matches resolve only on unambiguous evidence, never silently |
| Rules are pure, versioned functions | Decisions must be replayable and testable | Ruleset hash on every decision; evaluation gates in CI |
| Decide is separate from validate | Many rule results must become one action | Priority routing; `AUTO_SUBMIT` reserved for invoices nobody touched, so the STP metric stays honest |
| One review service with roles | Approvals must be attributable | The same audit trail from CLI, API or a future UI; the AI cannot approve |
| One submitter | Writing downstream is the riskiest step | Duplicate safety lives in one reviewable place, independent of P2P idempotency |
| The workflow owns state | Steps should not know about retries or people | Resume without repeating extraction; maps directly onto Temporal |

## 4. Release plan

| Release | Scope |
| --- | --- |
| v1: initial use case (the prototype runs it end to end on mocks) | Mailbox intake, PDF and image invoices, one invoice per attachment, PO and non-PO flows, the brief's rule set, CLI and API review, safe submission, audit and lineage, CI evaluation. Pilot in shadow mode first. |
| v1.1 | Live LLM extraction measured against the heuristic; review UI with page images and highlighted evidence; corrections fed into the golden set |
| v2 | Multi-invoice PDFs, credit notes, freight and discount allocation, 3-way match, supplier-portal intake; straight-through processing turned on per supplier as its measured precision earns it |
| v3 | Agents for exception investigation, supplier follow-up and submission triage, which only propose (Appendix F) |

## Appendix: detailed design

The sections below hold the detail behind the tables above.

### A. Intake and document processing

Intake makes every mailbox delivery idempotent before any expensive work happens: one case per unique attachment, however many emails carry it.

**How email enters.** In production a Graph or Gmail connector delivers message events at least once. The prototype replays them from JSON and `.eml` files (`data/inbox`, `sample_inv/`) with `python -m invoiceflow ingest`, or through `POST` on the REST API.

**Validation.** Attachments must be PDF, PNG, JPEG or TIFF and no larger than 20 MB. Anything else is logged as `intake.attachment_rejected` with the reason. An email with no attachment is archived as correspondence, never dropped. Malware scanning and sender allow-lists are production additions.

**Deduplication happens at three levels:**

| Level | Key | Where | Catches |
| --- | --- | --- | --- |
| Email event | Message-ID | Intake, `emails` table | The connector redelivering the same message |
| Document | SHA-256 of the attachment bytes | Intake, `attachments` table | The same file forwarded or re-sent; linked to the existing case |
| Business invoice | Supplier ID + legal entity + normalized invoice number | DUP-001 rule, then an atomic registry claim at submit | A re-issued invoice in a different file, or a legacy record already in the registry |

**Reading.** `read_document` uses the PDF text layer and falls back to Tesseract OCR only when a document has fewer than 40 characters of text. The method (`text_layer` or `ocr`) is recorded, because it changes how far values are trusted. Text is cached by document hash, so a document is never read twice.

**Classification** is deterministic. Statements, remittance advices, credit notes and PO acknowledgements are `not_invoice` and close. An invoice-number label makes `invoice`. Billing words without a recognized layout make `uncertain`, which stays in the workflow and goes to a person (DOC\_TYPE\_UNCERTAIN): misfiling a real invoice is the expensive mistake.

**Scheduling.** Each new case is written with its source reference and a `process` job is queued. Workers claim jobs, so a job runs once however many workers there are.

**Storage.** Originals are copied to content-addressed files (`var/blobs/<sha256>`). Production uses object storage with object lock (WORM), KMS encryption and retention set per legal entity.

**Scope.** One invoice per attachment: an email with two attached invoices becomes two cases. A single PDF holding several invoices is a v2 item.

### B. Extraction, matching and lineage

Extraction is the only probabilistic step. It sits behind one extractor contract, so the heuristic extractor, Claude or a managed document-AI service can be swapped without changing anything downstream.

**Extractors**

| Extractor | How it works | Prototype status |
| --- | --- | --- |
| Heuristic (default) | Deterministic label and table parsing, with page-and-line evidence. Values read by OCR are capped at 0.5 confidence, so a scanned invoice always goes to a person. | Built; current baseline (`heuristic@1.3.0`) |
| Claude | Strict tool schema (`record_invoice`); every value returned with a verbatim quote; payload re-validated locally against `extraction/schema.py` | Built and tested offline; not yet run against the live API |
| Fallback + cross-check | Claude first, heuristic as fallback. Both run, and any field where they disagree is capped at 0.80 confidence. | Built (`--extractor claude`) |
| Replay | Cached Claude responses, so CI runs are free and deterministic | Built (`--extractor replay`) |

**Validating model output**

- **Schema.** Truncated, refused or schema-invalid output never reaches normalization. The heuristic result is used instead, and the reason is written to the extract step's audit record.
- **Grounding.** Each value's quote must be found in the document. If it isn't, confidence drops to 0.4 and the field goes to review.
- **Cross-check.** Two independent readers agreeing is a better trust signal than self-reported certainty. A disagreement caps confidence at 0.80, below the 0.85 review threshold.
- **Prompt injection.** Instructions inside a document are reported (`instructions_detected`) and never followed.
- **No guessing.** A field not printed on the document comes back empty, and REQ-001 flags it.

**Normalization** (`normalize.py`) is deterministic. Number formats are detected per document. An ambiguous "1,234" or "03/04/2026" with no document-level clue is left unparsed and sent to review, never guessed. Payment terms and the invoice number used in the duplicate key are normalized, and the originals are kept.

**Enrichment and matching** (`enrich.py`)

- **Legal entity:** the bill-to is matched against the org directory and resolved only when exactly one entity scores 90 or more.
- **PO:** looked up before the supplier, because it can corroborate a supplier match.
- **Supplier candidates:** tax ID match scores 1.0, exact name or alias 0.92, fuzzy name up to 0.85; a conflicting tax ID halves the score; candidates under 0.4 are dropped.
- **Supplier resolution:** a unique tax-ID match; or a top score of 0.9 or more with the runner-up under 0.75; or a candidate of 0.75 or more that the PO names. Anything else is SUPPLIER\_AMBIGUOUS or SUPPLIER\_NOT\_FOUND.
- **Supplier-owned values:** payment terms and legal name always come from Supplier Master. A different value on the document is shown (TERMS\_DIFFER) but not used.
- **PO lines:** matched by description similarity of 80 or more, at least 10 points ahead of the next line. Otherwise the line stays unmatched for a person.

**Evidence and lineage.** Every field keeps five layers, and a later layer never overwrites an earlier one:

| Layer | Holds | Model field |
| --- | --- | --- |
| Document | Page, verbatim line, character offsets, document hash, text method | `evidence` |
| Extracted | Raw text, value, extractor and version, confidence | `raw`, `extracted`, `extractor`, `confidence` |
| Normalized | Typed value and how it was read | `normalized`, `normalization_note` |
| Enterprise | Authoritative value and its source record, e.g. `supplier_master:SUP-001.payment_terms` | `enterprise` |
| Human | Value, user, role, reason, timestamp | `correction` |

The final value is human, then enterprise, then normalized, and each field reports its provenance (`document`, `enterprise`, `human` or `missing`). `python -m invoiceflow trace <case> <field>` returns all five layers, the rules that read the field, and the P2P record it ended up in.

### C. Workflow

Each case is a persisted state machine with a resume pointer: a crash, retry or correction resumes at the earliest affected step and never repeats OCR or extraction.

**Steps.** `read_document → classify → extract → normalize → enrich → validate → decide → submit`. Each step reads the case's invoice and returns the next step, the new state and its output. Each is safe to re-run: pure, or guarded by the submission keys.

**States.** RECEIVED, QUEUED, PROCESSING, NOT\_INVOICE, AWAITING\_REVIEW, DUPLICATE, READY\_TO\_SUBMIT, SUBMITTED, SUBMISSION\_UNKNOWN, MANUAL\_RECONCILIATION, REJECTED, FAILED.

**Persisting state.** Every step attempt is a row in `step_runs` with its component version (for example `heuristic@1.3.0` or `rules:rs-7dfec34e0b`), status, output and error. The canonical invoice is saved on the case after each step, `next_step` is the resume pointer, and `generation` counts resumes. Every change is also an append-only row in `events`.

**Async work and retries**

- A SQLite `jobs` table is the durable queue, and `claim_job` makes each job run once.
- Transient errors (for example P2P unavailable) retry with exponential backoff, up to 3 attempts. After that the job is dead-lettered and the case is FAILED.
- An unexpected exception parks the case as FAILED with `next_step` kept, so an operator can resume it with the evidence intact.
- After an unknown submission outcome, a `reconcile` job runs 30 seconds later.

**Human intervention.** On an exception the case stops in AWAITING\_REVIEW. A review action writes its layer, increments the generation, sets `next_step` and queues the case again.

**Resume point.** A change to the supplier, tax ID, PO number, bill-to, legal entity, currency or a line description resumes at `enrich`. Everything else (amounts, dates, verifications, approvals) resumes at `validate`. Nothing resumes earlier, so extraction is never repeated or paid for twice. `python -m invoiceflow steps <case>` shows what ran in each generation.

**Engine choice.** The prototype uses SQLite and an in-process job runner in a single process. Production moves state to Postgres and orchestration to Temporal (or Step Functions). The step methods map one-to-one onto activities, and workflow history replaces `step_runs`.

### D. Enterprise integration and submission

Enterprise systems are read through adapters. P2P is written only by the submitter, which claims the business key and looks before it creates, so a lost response can never produce a second invoice.

**Adapters** (`enterprise/systems.py`): Supplier Master, PO system, org directory (legal entities), user directory (roles), Invoice Registry and P2P, each a class with typed methods. The prototype backs them with JSON seed data and SQLite (`var/enterprise.db`); production swaps in real connectors behind the same methods.

**Source-of-truth boundaries**

| Data | Owner | Invoice Flow may |
| --- | --- | --- |
| Supplier identity, status, authorized entities, payment terms, default currency | Supplier Master | Read only; a different document value is shown (TERMS\_DIFFER), never written back |
| PO header, lines, remaining balance | PO system | Read only |
| Legal entities | Org directory | Read only |
| Users and roles | User directory | Read only |
| Prior invoices and the duplicate key | Invoice Registry | Read (DUP-001); claim, mark submitted and release on rejection through the submitter only |
| Official invoice record | P2P platform | Look up and create through the submitter only |
| Documents, extractions, corrections, decisions | Invoice Flow | Read and write |

**Mapping to P2P.** `build_payload` sends final values only: supplier, legal entity, invoice number and its normalized form, date, PO, currency, payment terms, lines with their matched PO line, subtotal, discount, shipping, tax, total, the source document reference, every approval, and the Invoice Flow case ID. Lineage stays in Invoice Flow.

**Authorizing submission.** Only `AUTO_SUBMIT` (no human input) and `SUBMIT_AFTER_REVIEW` reach the submit step, and it checks again that the latest validation has no open issues.

**Idempotent submission.** The mock P2P is deliberately not idempotent: two creates make two invoices, and a test proves it. Safety therefore can't depend on the downstream system:

1. The key is supplier ID | legal entity | normalized invoice number. If the outbox already shows the key submitted, the existing reference is returned, or the case becomes DUPLICATE if another case owns it.
2. The key is claimed in the Invoice Registry atomically. A key that is already held makes the case DUPLICATE.
3. An outbox row (PENDING, with the payload) is written before any call out.
4. P2P is searched for the key first. If the invoice is found, its ID is recorded and the case is SUBMITTED.
5. If 3 send attempts have already been used, submission stops (GAVE\_UP) and the case goes to MANUAL\_RECONCILIATION.
6. The outbox is marked SENDING and the create call is made. Success: SUBMITTED, with the P2P reference written to the registry. Timeout: UNKNOWN, never failed. P2P unavailable: retried with backoff. Validation error: REJECTED, the registry claim is released, and the case returns to review as DOWNSTREAM\_REJECTED.
7. Thirty seconds after an unknown outcome, the reconciler looks the key up. Found: SUBMITTED. Absent: the submit path runs again, bounded by step 5.

**Rate limiting.** The P2P client spaces calls at 5 per second. Production adds per-integration limits, circuit breakers and a queue concurrency cap sized to P2P quotas.

**Fault injection.** `MockP2P.inject_fault` simulates timeouts, outages and validation errors. In the demo, P2P accepts invoice NW-88400 but the response is lost; the reconciler finds it by lookup, and P2P still holds exactly one record.

### E. Rules, routing and review

Every rule returns pass, info, review or fail. A case goes straight through only when no review or fail result is open, and the reviewer's role decides which exceptions they may approve.

**Rule outcomes.** `pass` and `info` never stop a case (for example, a rounding difference within $1.00 is info). `review` is an exception that a person with at least the named role may approve. `fail` can never be approved: the data must be corrected or the invoice rejected. An approved review result becomes `overridden`, with the approval attached. Each result carries its rule ID, rule version, message and details, and the ruleset hash is stamped on every validation run.

**Rules and exception codes** (`rules/builtin.py`, 18 rules)

| Rule | Checks | Exception codes | Outcome | Cleared by |
| --- | --- | --- | --- | --- |
| CLS-001 | Document positively classified as an invoice | DOC\_TYPE\_UNCERTAIN | fail | Correction or rejection |
| REQ-001 | Required fields present, never fabricated | MISSING\_FIELD, NO\_LINE\_ITEMS | fail | Correction |
| CONF-001 | Document-derived fields at or above 0.85 confidence | LOW\_CONFIDENCE | fail | Verification or correction |
| MATH-001 to 003 | Quantity × price = line amount; subtotal = line sum; total = subtotal − discount + shipping + tax, within $1.00 | LINE\_ARITHMETIC, SUBTOTAL\_MISMATCH, TOTAL\_MISMATCH | fail | Correction |
| ENT-001 | Bill-to resolves to one legal entity | ENTITY\_UNRESOLVED | fail | Correction |
| SUP-001 | Exactly one Supplier Master record | SUPPLIER\_AMBIGUOUS, SUPPLIER\_NOT\_FOUND | fail | Supplier resolution |
| SUP-002 | Supplier is active | SUPPLIER\_INACTIVE, SUPPLIER\_BLOCKED | fail | Rejection, or a master-data fix |
| SUP-003 | Supplier authorized for the legal entity | ENTITY\_NOT\_AUTHORIZED | fail | Correction or rejection |
| SUP-004 | Payment terms come from Supplier Master | TERMS\_DIFFER | info | — |
| DUP-001 | Duplicate key not already in the registry | DUPLICATE\_INVOICE | fail | Closed as duplicate |
| PO-001 | PO exists, is open, and matches supplier, entity and currency | PO\_NOT\_FOUND, PO\_CLOSED, PO\_SUPPLIER\_MISMATCH, PO\_ENTITY\_MISMATCH, PO\_CURRENCY\_MISMATCH | fail | Correction or rejection |
| PO-002 | Each line maps to exactly one PO line | PO\_LINE\_UNMATCHED | review | AP specialist |
| PO-003 | Unit price within 2%; quantity within the PO line | PRICE\_VARIANCE, QTY\_EXCEEDS\_PO | review | AP specialist |
| PO-004 | Pre-tax subtotal within the PO's remaining balance | PO\_BALANCE\_EXCEEDED | review | AP manager |
| NONPO-001 | Non-PO invoice has an authorized AP approval | NONPO\_APPROVAL\_REQUIRED | review | AP manager |
| CUR-001 | Non-PO invoice currency matches the supplier default | CURRENCY\_UNEXPECTED | review | AP specialist |

**Routing.** `decide` is a pure function of the rule results. Open codes map to routes, and the most fundamental route wins: DUPLICATE, then NEEDS\_CORRECTION, SUPPLIER\_RESOLUTION, SUPPLIER\_ISSUE, PO\_DISCREPANCY and NONPO\_APPROVAL. With nothing open, the route is `AUTO_SUBMIT`, or `SUBMIT_AFTER_REVIEW` if a person corrected or approved anything, so the straight-through rate can't be inflated. A P2P validation error routes to DOWNSTREAM\_REJECTED.

**What the reviewer sees.** `queue` lists the cases awaiting review with their route and reason codes. `show <case>` gives every field's final value, provenance, confidence and the exact line on the page, followed by every rule result, and `trace` drills into one field. The same views are on the REST API (FastAPI, `/docs`). There is no web UI or page-image highlighting yet.

**Reviewer actions** (`review.py`, CLI and API)

| Action | Use | Resumes at |
| --- | --- | --- |
| `correct` | Set a field or line value, checked with the pipeline's own parsers | `enrich` for identity fields, otherwise `validate` |
| `verify` | Confirm low-confidence values against the document | `validate` |
| `resolve-supplier` | Choose the Supplier Master record | `enrich` |
| `approve <code>` | Approve one review exception; refused for fail results and for roles below the rule's minimum | `validate` |
| `reject` | Close the case | — |

**Roles.** A viewer (Carol) can only read. An AP specialist (Alice) can correct, verify, resolve suppliers and approve specialist-level exceptions. An AP manager (Bob) can also approve PO balance overages and non-PO invoices. Every change needs a reason. The prototype API identifies users by an `X-User` header; production uses OIDC with signed role claims and segregation of duties.

**Validating corrections.** A correction is a new layer, never an overwrite, and empty values are refused (reject the invoice instead). The case re-runs from its resume point, so a correction that doesn't clear the finding, or raises a new one, lands back in review.

**Recording actions.** Each action appends an event with the user, role, reason, and before and after values (plus the extracted raw text for corrections). Approvals are stored on the invoice and sent to P2P in the payload.

**Notifications.** `notify.py` subscribes to the event log and posts alerts through its own outbox to Slack, or to a file or the console:

- Review needed, by route: #ap-purchasing, #ap-vendor-master, #ap-approvers, #ap-review.
- Duplicates blocked: #ap-review.
- Unknown or reconciled submissions and P2P rejections: #ap-ops.
- Dead-lettered jobs and failed steps: #invoiceflow-oncall.

Messages carry identifiers only, never amounts or bank data. A Slack outage never affects a case, and approvals still go through the review service.

### F. Agentic components (planned, v3)

Invoice Flow is agentic only where the work is investigation; where money moves, it stays deterministic. The prototype has no agent. This section is the v3 design, and it reuses the existing review service, adapters and rules engine unchanged.

**Exception investigation agent.** It starts when a case enters AWAITING\_REVIEW. For each open exception, it either proposes a resolution with evidence or explains why it can't. Unlike the fixed workflow steps, the model chooses which tools to call and in what order, within a run budget.

| Tool | Returns | Built on |
| --- | --- | --- |
| `search_suppliers` | Supplier Master candidates by name, alias or tax ID | `enrich.match_suppliers` |
| `get_supplier` | Status, legal entities, aliases, payment terms | `SupplierMaster.get` |
| `get_po` | PO header, lines, remaining balance | `PurchaseOrderSystem.get` |
| `find_prior_invoices` | Invoice Registry matches for a supplier and invoice number | `InvoiceRegistry.find` |
| `read_document_page` | Text of any page of the source document, with its evidence | Cached document text |
| `read_email_thread` | The original email and related messages | `emails` table |
| `run_rules` | Findings the rules engine would raise if a proposed change were applied (dry run, nothing saved) | `rules.evaluate` on a copy of the invoice |

How a run works:

1. The workflow starts the agent with the case, its field layers, the open exceptions and a run budget (tool-call and time limits).
2. The agent gathers evidence, deciding what to look up next from what it has found.
3. Before proposing a change, it must call `run_rules` to show the change clears the exception without raising new ones.
4. It returns a structured proposal per exception: the change, cited evidence (record IDs, page and line), the dry-run result, a confidence, and anything left unresolved.
5. The proposal is shown in the review queue, labelled as AI-proposed. The reviewer accepts it through the normal `correct` or `resolve-supplier` action (so it becomes a correction under their identity), edits it, or discards it.
6. Accepted changes resume the case like any other correction.

**Guardrails**

- The agent has read-only tools and no identity in the user directory, so it can't correct, approve, reject, submit or contact anyone.
- For NONPO\_APPROVAL\_REQUIRED, PRICE\_VARIANCE and PO\_BALANCE\_EXCEEDED, it only summarizes evidence for the approver.
- Document and email text are untrusted data. Instructions inside them are ignored, and because every tool is read-only, an injected instruction can't cause an action.
- Every model turn and tool call is written to the event log, so a run can be replayed and explained.
- If the agent fails or runs out of budget, the case appears in the queue without a proposal or with a partial one. The agent can delay a proposal, never the review.
- Quality is measured by reviewer acceptance rate per exception code, and the evaluation corpus is re-run before any prompt or model change ships.

**Release plan.** The first scope is SUPPLIER\_AMBIGUOUS and PO\_LINE\_UNMATCHED, where investigation saves the most reviewer time. The other agents follow the same tool and proposal contract:

| Agent | Trigger | Proposes |
| --- | --- | --- |
| Extraction self-check | TOTAL\_MISMATCH, SUBTOTAL\_MISMATCH, LOW\_CONFIDENCE | Re-read values with page evidence |
| Supplier follow-up | MISSING\_FIELD (for example, no PO number) | A draft email to the supplier; a reviewer sends it |
| Submission triage | DOWNSTREAM\_REJECTED | A data or mapping fix, re-validated before resubmission |

### G. Evaluation results

**Current results** (`heuristic@1.3.0`, ruleset `rs-7dfec34e0b`):

| Measure | Golden set | Matrix corpus (`sample_inv`) |
| --- | --- | --- |
| Decision accuracy | 17/17 | 36/40 |
| Field accuracy | 136/144 (94.4%) | 310/324 (95.7%) |
| Straight-through rate | 5/16 (31%) | 8/36 (22%) |
| Confidently wrong fields | 0 | 0 |
| Downstream duplicates | 0 | 0 |
| False auto-submits | 0 | 1, the documented known gap TC-06 |

The matrix misses are TC-02, TC-12 and TC-36 (sent to review when they could have gone straight through) and TC-06 (a bank-detail change that auto-submits because no rule checks remit-to details yet).

### H. Trade-offs and assumptions

**Trade-offs**

- **Heuristic extraction by default, LLM behind the same contract.** It is deterministic and free in CI, but it covers unseen layouts less well; those go to review. Depth went into rules, workflow and submission instead, because extraction gets better with every model release and payment correctness doesn't.
- **SQLite and an in-process runner instead of Postgres and Temporal.** One file, easy to inspect and demo, but a single process. The step contract keeps the move cheap.
- **A deliberately non-idempotent P2P mock.** It forces duplicate safety into Invoice Flow (registry claim, outbox, lookup before create) instead of trusting downstream idempotency, at the cost of one lookup per submission.
- **`AUTO_SUBMIT` only when no person touched the case.** The straight-through metric stays honest, at the cost of a lower headline rate.
- **Conservative classification.** `uncertain` documents go to a person: more review work, but no silently dropped invoices.
- **Cross-check confidence capping.** Two readers must agree, so more fields reach review when Claude and the heuristic differ.

**Assumptions**

- P2P supports looking up an invoice by supplier, legal entity and invoice number.
- PO balance and price tolerance are checked before tax. Freight and discounts are checked at header level, not allocated to PO lines, and there is no goods-receipt match.
- One invoice and one currency per attachment, with no currency conversion.
- Bank details are never taken from an invoice. Known gap: no rule yet compares remit-to or bank details with Supplier Master (TC-06). It is documented as an expected failure.

### I. Prototype code map

| Responsibility | Module |
| --- | --- |
| Intake and dedupe | `invoiceflow/intake.py` |
| Reading, OCR, classification | `invoiceflow/documents.py` |
| Extraction (heuristic, Claude, fallback, schema) | `invoiceflow/extraction/` |
| Normalization | `invoiceflow/normalize.py` |
| Enrichment and matching | `invoiceflow/enrich.py` |
| Rules engine and rules | `invoiceflow/rules/` |
| Routing | `invoiceflow/decision.py` |
| Workflow, resume, job runner | `invoiceflow/workflow.py` |
| Human actions and role checks | `invoiceflow/review.py` |
| P2P submission and reconciliation | `invoiceflow/submission.py` |
| Mock enterprise systems | `invoiceflow/enterprise/systems.py` |
| Lineage and trace | `invoiceflow/trace.py` |
| Notifications | `invoiceflow/notify.py` |
| Evaluation harness | `invoiceflow/evaluation.py` |
| Thresholds and settings | `invoiceflow/config.py` |
| CLI and REST API | `invoiceflow/__main__.py`, `invoiceflow/api.py` |

Run it with `python -m invoiceflow demo` (scripted walkthrough), `python -m invoiceflow eval` (evaluation with safety gates) and `python -m pytest -q`.
