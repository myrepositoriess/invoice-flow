# Invoice Flow: System Architecture Blueprint

**AI proposes, deterministic rules decide, humans authorize.**
The model only turns documents into candidate values, each with the document text it came from. Supplier and PO matching, every financial check and the routing decision are plain code. Approving a non-PO invoice, accepting an exception or choosing between ambiguous matches needs a named, authorised person.

## 1. End-to-end view (target production design)

```mermaid
flowchart LR
  subgraph Intake
    MB[Shared mailbox<br/>invoices@] -->|Graph/Gmail push<br/>at-least-once| IN[Intake service<br/>Message-ID + sha256 dedupe]
    IN --> OBJ[(Object store<br/>immutable originals,<br/>content-addressed)]
    IN --> Q[[Durable queue / workflow engine]]
  end
  subgraph Interpretation["AI-assisted interpretation (proposes)"]
    RD[Read document<br/>text layer → OCR] --> CL[Classify<br/>invoice / not / uncertain]
    CL --> EX[Extract<br/>heuristic ‖ LLM ‖ doc-AI<br/>values + verbatim evidence]
  end
  subgraph Deterministic["Deterministic core (decides)"]
    NO[Normalize<br/>formats, no guessing] --> EN[Enrich<br/>ranked candidates]
    EN --> VA[Validate<br/>versioned rules]
    VA --> DE[Decide<br/>route]
  end
  subgraph Enterprise["Enterprise systems (source of truth)"]
    SM[(Supplier Master)]
    PO[(PO system)]
    ORG[(Org / entities)]
    REG[(Invoice Registry)]
    P2P[(P2P platform)]
  end
  subgraph Human["Human in the loop (authorizes)"]
    RQ[Review queue + evidence view]
    RA[Correct · verify · resolve · approve · reject<br/>RBAC, reason required]
  end
  Q --> RD
  EX --> NO
  EN -. read-only adapters .-> SM & PO & ORG
  VA -. read .-> REG
  DE -->|AUTO_SUBMIT| SU[Submitter<br/>registry claim + outbox<br/>lookup-before-create]
  DE -->|exception| RQ --> RA -->|resume at earliest<br/>affected step| EN
  RA -->|resume| VA
  SU -->|only mutation path| P2P
  SU --> REG
  SU -->|timeout = UNKNOWN| RC[Reconciler<br/>lookup, then bounded retry]
  RC --> P2P
  AUD[(Append-only audit log<br/>+ step outputs + lineage)]
  IN & RD & EX & NO & EN & VA & DE & RA & SU & RC --> AUD
```

**Why these boundaries**

| Boundary | Why it is drawn there |
|---|---|
| Extraction is its own step and never normalises, looks up or decides | It's the only probabilistic part. Keeping it isolated makes it swappable (heuristic, LLM, managed doc-AI) and testable against a golden set, and a model change can't change a business decision except through extracted values that the rules check again. |
| Normalisation is separate from extraction | "12.000,00" → 12000.00 is a financial-meaning decision. It must be deterministic, explainable and identical whichever extractor ran. |
| Enrichment proposes ranked candidates; resolution is a rule | Matching names is fuzzy by nature. The system can rank, but it only resolves on unambiguous evidence (tax ID, a single strong match, or a match backed by the PO). |
| Rules are pure functions over data | They can be versioned, unit-tested and replayed. They have no I/O except read-only registry lookups. |
| One module mutates the P2P platform | The idempotency, registry claim, outbox and reconciliation rules all live in one place that can be reviewed. |
| Humans act through one service with RBAC | Approvals, overrides and corrections are recorded the same way whether they come from the CLI, API or a future UI. There is no AI identity, so the AI can't approve anything. |

## 2. Invoice state machine

```mermaid
stateDiagram-v2
  [*] --> RECEIVED: intake (deduped)
  RECEIVED --> PROCESSING
  PROCESSING --> NOT_INVOICE: classify
  PROCESSING --> AWAITING_REVIEW: decide = exception
  PROCESSING --> DUPLICATE: decide = duplicate (reconciled with registry/P2P)
  PROCESSING --> READY_TO_SUBMIT: decide = AUTO_SUBMIT
  AWAITING_REVIEW --> QUEUED: correction / approval (resume)
  AWAITING_REVIEW --> REJECTED: reviewer rejects
  QUEUED --> PROCESSING: from enrich or validate (never re-extract)
  READY_TO_SUBMIT --> SUBMITTED
  READY_TO_SUBMIT --> SUBMISSION_UNKNOWN: timeout after send
  SUBMISSION_UNKNOWN --> SUBMITTED: reconcile (lookup finds it)
  SUBMISSION_UNKNOWN --> READY_TO_SUBMIT: lookup finds nothing → bounded retry
  READY_TO_SUBMIT --> AWAITING_REVIEW: P2P validation error
  PROCESSING --> FAILED: unexpected error / retries exhausted (dead-letter)
  NOT_INVOICE --> TRIAGE: v1.1 (planned)
  TRIAGE --> QUEUED: reclassify as invoice (runs extract for the first time)
  note right of NOT_INVOICE
    Prototype: terminal, archived with its email, no reviewer.
  end note
```

Each step's output is saved in `step_runs`, and the canonical invoice is saved after each step. `next_step` is the resume pointer. A correction to the total resumes at `validate`. A supplier or PO change resumes at `enrich`. Nothing ever resumes before `normalize`, so OCR and LLM work is never repeated or paid for twice.

**Two review paths are incomplete in the prototype** and are scheduled for v1.1 (section 6):

- **Non-invoices have no reviewer.** `NOT_INVOICE` is terminal: statements of account, credit notes, remittance advices and anything without invoice language are archived with their email, but no person looks at them, so a misclassified invoice would go unpaid. v1.1 adds a triage queue (or, at minimum, a sampled audit) with a *reclassify as invoice* action. A reclassified document has never been extracted, so it enters at `extract`; this is the one entry point before `normalize`, and it does not repeat any work.
- **Reviewers cannot key in line items.** An unfamiliar layout correctly goes to a person (`DOC_TYPE_UNCERTAIN`), and header fields can be corrected, but lines cannot be added, edited or removed. When the extractor reads no lines (`NO_LINE_ITEMS`, a `fail` that cannot be approved), the reviewer's only option is to reject. v1.1 adds line-item correction through the same `ReviewService` path (parsed values, reason required, audited), resuming at `enrich` so the new lines are matched to PO lines.

## 3. Data model: five layers per field

```mermaid
flowchart LR
  D["1 · Document<br/>raw text + page/offset evidence"] --> X["2 · Extracted<br/>extractor@version, confidence"]
  X --> N["3 · Normalized<br/>typed value + how it was read"]
  N --> E["4 · Enterprise<br/>authoritative value + source record"]
  E --> H["5 · Human<br/>value, who, role, reason, when"]
  H --> F(("final = human ▸ enterprise ▸ normalized"))
```

A later layer never overwrites an earlier one. The document's payment terms stay visible even though the supplier master's terms are the ones used, and a reviewer's corrected total sits next to the misprinted one. `trace(case, field)` returns all five layers, the rules that read the field, and the P2P record it ended up in.

## 4. Reliable submission (the "lost response" case)

```mermaid
sequenceDiagram
  participant W as Workflow
  participant S as Submitter
  participant R as Invoice Registry
  participant O as Outbox
  participant P as P2P
  W->>S: submit(case)
  S->>R: atomic claim of supplier, entity and invoice number for this case
  S->>O: PENDING (payload, key)
  S->>P: lookup(key)
  P-->>S: not found
  S->>O: SENDING (attempt 1)
  S->>P: create_invoice
  P--xS: timeout (invoice WAS created)
  S->>O: UNKNOWN
  Note over W: case = SUBMISSION_UNKNOWN, reconcile job scheduled (+30s)
  W->>S: reconcile(case)
  S->>P: lookup(key)
  P-->>S: P2P-000005
  S->>O: SUBMITTED
  S->>R: SUBMITTED with P2P ref
```

The P2P mock is **deliberately not idempotent**: two creates make two invoices, and a test proves this. So safety can't depend on the downstream system. It comes from (1) the business duplicate key, (2) an exclusive registry claim, (3) always looking up before creating, (4) treating a timeout as *unknown*, never as *failed*, and (5) a limited number of retries, after which the case goes to manual reconciliation.

## 5. Platform considerations

| Concern | Prototype | Production |
|---|---|---|
| Orchestration | SQLite job table + resumable state machine | Temporal (or Step Functions). Each step becomes an activity unchanged, and workflow history replaces `step_runs`. |
| State | SQLite (`invoiceflow.db`) | Postgres (cases, lineage JSONB, outbox), with an append-only audit table holding only insert grants. |
| Documents | Content-addressed files in `var/blobs` | Object store with object lock (WORM), KMS encryption, retention set by legal entity (e.g. 7–10 years). |
| Enterprise access | In-process adapters over JSON/SQLite | Read-only service accounts per system, behind an integration layer, with response caching and circuit breakers. |
| AuthN/Z | `X-User` header → user directory → role ranks | OIDC with the corporate IdP and signed role claims. Segregation of duties (an approver can't be the one who corrected the case). |
| Rate limiting | Token-spacing in the P2P client | Per-integration limits, plus a queue concurrency cap tuned to P2P quotas. |
| Observability | Event log, step runs with component versions, eval report | OpenTelemetry trace per case (with the case ID as trace ID); metrics for STP rate, exception mix, time in queue, P2P latency and errors, and extractor field confidence drift. Alerts on dead-lettered jobs and on unknown submissions older than N minutes. |
| Sensitive data | Bank details only masked in master data. Nothing sensitive is sent to the LLM in heuristic mode. | PII and bank-detail redaction before LLM calls; a zero-retention model endpoint; field-level encryption for bank data; bank-detail changes never accepted from invoices (a classic fraud vector) and routed to vendor management instead. |
| Scaling | Single process | Stateless workers scale out on queue depth. Extraction is the cost and latency hotspot, so it is cached by document hash. |

## 6. Release scoping

| Release | Scope |
|---|---|
| **v1 (this design; prototype covers the core path)** | Mailbox intake, PDF and image invoices, one invoice per attachment, PO and non-PO flows, the rule set in the brief, review queue (API/CLI), safe P2P submission, audit and lineage, golden-set eval in CI. **Shadow mode first:** run on live mail without submitting, and compare against what AP did. |
| v1.1 | LLM extractor alongside heuristics, with disagreement between them used as a signal. Reviewer UI with page images and highlighted evidence. **Line-item correction** (add, edit or remove lines) so an invoice the extractor could not read can be completed rather than only rejected. **Non-invoice triage queue** (or sampled audit) with a reclassify action, so a misclassified invoice cannot be silently archived. Corrections fed back into the golden set. |
| v2 | Multi-invoice PDF splitting, credit notes, freight/discount allocation across lines, partial receipts (3-way match with goods receipts), supplier-portal intake. STP turned on per supplier as each one's measured precision earns it. |
| v3 | Agentic exception work: gathering evidence, drafting supplier queries, proposing PO-line mappings. **Agents still only propose.** Decision and submission stay deterministic. |

## 7. Prototype ↔ code map

| Responsibility | Module |
|---|---|
| Intake + dedupe | `invoiceflow/intake.py` |
| Document reading / OCR / classification | `invoiceflow/documents.py` |
| Extraction (heuristic, Grok) | `invoiceflow/extraction/` |
| Normalisation | `invoiceflow/normalize.py` |
| Enrichment + matching | `invoiceflow/enrich.py` |
| Rules (versioned) | `invoiceflow/rules/` |
| Routing | `invoiceflow/decision.py` |
| Workflow, resume, job runner | `invoiceflow/workflow.py` |
| Human actions + RBAC | `invoiceflow/review.py` |
| P2P submission + reconciliation | `invoiceflow/submission.py` |
| Mock enterprise systems | `invoiceflow/enterprise/systems.py` |
| Lineage / trace | `invoiceflow/trace.py` |
| Evaluation harness | `invoiceflow/evaluation.py` |
| API / CLI | `invoiceflow/api.py`, `invoiceflow/__main__.py` |
