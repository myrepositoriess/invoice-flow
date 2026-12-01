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
    CL --> EX[Extract<br/>schema + grounding<br/>heuristic cross-check]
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
  VA -. read-only .-> REG & SM
  DE -->|AUTO_SUBMIT or SUBMIT_AFTER_REVIEW| SU[Submitter<br/>registry claim + outbox<br/>lookup-before-create]
  DE -->|exception| RQ --> RA -->|resume at earliest<br/>affected step| EN
  RA -->|resume| VA
  SU -->|only mutation path| P2P
  SU --> REG
  SU -->|timeout = UNKNOWN| RC[Reconciler<br/>lookup, then bounded retry]
  RC --> P2P
  AUD[(Append-only audit log<br/>+ step outputs + lineage)]
  IN & RD & EX & NO & EN & VA & DE & RA & SU & RC --> AUD
  AUD --> NT[Notification outbox<br/>identifiers only]
```

**Intake is idempotent before any expensive work.** A mailbox push is at-least-once. The message id, attachment hashes, new cases, audit events and queued jobs commit in one transaction, so a crash leaves nothing for a redelivery to trip over. The same message id is ignored. The same file bytes (sha256) link to the existing case. An email with no attachment is archived as correspondence. Types outside PDF and images, and files over 20 MB, are rejected. Two attachments become two cases. The same invoice in a different file is caught later by the registry key. Production adds webhook signature checks, SPF/DKIM/DMARC, malware scanning and a parser sandbox before OCR.

**Structured model output is checked before it can affect a case.** Grok must return the strict JSON schema, and that schema is re-validated locally, including on cached and replayed payloads. Every value must appear verbatim on the cited line or the line next to it; a repaired value is dropped and the heuristic's reading is kept. The heuristic always runs as a cross-check: agreement keeps the confidence of the read method (0.95 text layer, 0.75 OCR), disagreement caps it at 0.80 so `LOW_CONFIDENCE` sends the field to a person, and a missing model value keeps the heuristic's or stays missing. Lines addressed to automation are flagged and are not a source for values. No key, timeout, refusal or schema failure uses the heuristic for the whole document. Confidence is the read method plus that agreement, not the model's own score. The recorded Grok matrix run (40 documents, before TC-37..TC-39) is 36/40 decisions and 314/324 fields (96.9%), with no confidently wrong fields and no fallbacks. The current heuristic report on the expanded matrix set is 39/43 decisions and 331/351 fields (94.3%); labels now also include TC-40 (early-payment terms), which that report predates.

**Why these boundaries**

| Boundary | Why it is drawn there |
|---|---|
| Extraction is its own step and never normalises, looks up or decides | It's the only probabilistic part. Keeping it isolated makes it swappable (heuristic, LLM, managed doc-AI) and testable against the matrix corpus (and the smaller demo set), and a model change can't change a business decision except through extracted values that the rules check again. |
| Normalisation is separate from extraction | "12.000,00" → 12000.00 is a financial-meaning decision. It must be deterministic, explainable and identical whichever extractor ran. |
| Enrichment proposes ranked candidates; resolution is a rule | Matching names is fuzzy by nature. The system can rank, but it only resolves on unambiguous evidence (tax ID, a single strong match, or a match backed by the PO). |
| Rules are pure functions over invoice data plus read-only lookups | They can be versioned, unit-tested and replayed. They read the supplier master and the invoice registry. They do not call the model and they do not write to any enterprise system. |
| One module mutates the P2P platform | The idempotency, registry claim, outbox and reconciliation rules all live in one place that can be reviewed. Submit refuses to call P2P while any exception is still open. |
| Humans act through one service with RBAC | Approvals, overrides and corrections are recorded the same way whether they come from the CLI, API or the prototype web UI (`/ui`). There is no AI identity, so the AI can't approve anything. |
| Discount outcomes come from payment records, and digests are events | Claimed vs missed is a fact (a payment on file, or the deadline passing), not a model opinion. The morning and weekly Slack digests are events delivered through the same outbox as the alerts, so they are exactly-once and audited. |
| Notifications subscribe to the audit log | Workflow, rules and routing do not know Slack exists. Alerts carry case id, route and reason codes. A delivery failure stays in its own outbox. |

## 2. Invoice state machine

![Invoice case state machine](case-states.svg)

Each step's output is saved in `step_runs`, and the canonical invoice is saved after each step. The step's own work (OCR, the model, P2P) runs outside any database transaction; the step row, case state, resume pointer, audit event and follow-up job then commit together. `next_step` is the resume pointer. A correction to the total resumes at `validate`. A supplier or PO change resumes at `enrich`. Nothing ever resumes before `normalize`, so OCR and LLM work is never repeated or paid for twice.

Supplier status is read live at `validate`. PO open-state and remaining balance in the prototype come from the snapshot taken at `enrich`, so a validate-only resume can miss a PO closed or drained while the case sat in review. Production re-reads PO status and remaining balance at `validate` and again immediately before create. Those two reads are not cached.

**Two review paths are incomplete in the prototype** and are scheduled for v1.1 (section 7):

- **Non-invoices have no reviewer.** `NOT_INVOICE` is terminal: statements of account, credit notes, remittance advices and anything without invoice language are archived with their email, but no person looks at them, so a misclassified invoice would go unpaid. v1.1 adds a triage queue (or, at minimum, a sampled audit) with a *reclassify as invoice* action. A reclassified document has never been extracted, so it enters at `extract`; this is the one entry point before `normalize`, and it does not repeat any work.
- **Reviewers cannot key in line items.** An unfamiliar layout correctly goes to a person (`DOC_TYPE_UNCERTAIN`), and header fields can be corrected, but lines cannot be added, edited or removed. When the extractor reads no lines (`NO_LINE_ITEMS`, a `fail` that cannot be approved), the reviewer's only option is to reject. v1.1 adds line-item correction through the same `ReviewService` path (parsed values, reason required, audited), resuming at `enrich` so the new lines are matched to PO lines.

## 3. Validation, routing and human review

Rule outcomes are `pass`, `info`, `review`, `fail` and `overridden`. A `review` can be approved by a named minimum role: `ap_specialist` for a unit-price or quantity variance, `ap_manager` for a PO overage or a non-PO invoice. A `fail` cannot be approved; the data must change or the invoice is rejected. Low confidence is a `fail` (`CONF-001`). It reaches routing only as that rule result, so a confident extraction that breaks a financial rule still stops.

`decide` is a pure function of the rule results. It keeps every open reason code and picks one queue, most fundamental first: duplicate, needs correction, supplier resolution, supplier issue, PO discrepancy, non-PO approval. `AUTO_SUBMIT` is only for an invoice no person has touched. After a correction or approval, a clean re-validation is `SUBMIT_AFTER_REVIEW`: it may be submitted, and it is not counted as straight-through.

The evidence view shows, for each field, the final value, its source (`document`, `enterprise` or `human`), confidence and the verbatim line with page and offsets, then every rule result and the ranked supplier or PO-line candidates.

A correction is parsed with the same number, date and currency parsers as normalisation. An empty value is refused. `supplier_id` can only be set by choosing a Supplier Master record (`resolve_supplier`). The new value is a human layer; the extracted and enterprise layers stay. An approval stores a fingerprint (`approval_basis`) of the rule version, the exception details and every final header and line value. Any later change produces a different fingerprint, so the approval lapses and `validate` runs again. The correction or approval, the audit event and the re-queue commit in one transaction. Resume starts at `enrich` for identity and linking fields and at `validate` for everything else.

In the prototype a reviewer can also correct `payment_terms`, and the human layer then wins over the master. Production locks master-owned fields (payment terms, bank details): an invoice correction cannot replace them, and a bank-detail change on a document goes to vendor management.

## 4. Data model: five layers per field

The canonical invoice is one case: header fields (supplier, invoice number and date, PO reference, legal entity, currency, subtotal, discount, shipping, tax, total, payment terms, early-payment terms), line items (description, quantity, unit price, amount, PO-line match), source document reference, validation results and approvals. Each field keeps five layers.

```mermaid
flowchart LR
  D["1 · Document<br/>raw text + page/offset evidence"] --> X["2 · Extracted<br/>extractor@version, confidence"]
  X --> N["3 · Normalized<br/>typed value + how it was read"]
  N --> E["4 · Enterprise<br/>authoritative value + source record"]
  E --> H["5 · Human<br/>value, who, role, reason, when"]
  H --> F(("final = human ▸ enterprise ▸ normalized"))
```

A later layer never overwrites an earlier one. The document's payment terms stay visible even though the supplier master's terms are the ones used, and a reviewer's corrected total sits next to the misprinted one. `trace(case, field)` returns all five layers, the rules that read the field, and the P2P record it ended up in.

Early-payment terms ("2/10 Net 30": 2% off if paid within 10 days, otherwise net 30) are not an extractor field. Normalisation reads them from the printed payment terms, so every extractor gets them and the LLM schema is unchanged. The field holds `pct/days` (`2/10`) and keeps the printed text and line as its evidence; the net days are read from the rest of the terms. A percentage without days is never completed with a guess. Rule SUP-005 raises the info result `EARLY_PAYMENT_DISCOUNT` with the deadline (counted from the invoice date), or `EARLY_PAYMENT_UNCLEAR` when the terms mention a discount but no percentage and days can be read. Neither holds an invoice back, and nothing deducts the discount from the total. The terms travel to P2P as `early_payment` so the payment run can take the discount. A reviewer can set the field to `pct/days` or `none`.

## 5. Reliable submission (the "lost response" case)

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
  Note over W: case = P2P_ERROR, alert to AP managers, nothing scheduled
  Note over W: AP Manager presses Retry (reason audited), reconcile job queued
  W->>S: reconcile(case)
  S->>P: lookup(key)
  P-->>S: P2P-000005
  S->>O: SUBMITTED
  S->>R: SUBMITTED with P2P ref
```

The P2P mock is **deliberately not idempotent**: two creates make two invoices, and a test proves this. So safety can't depend on the downstream system. It comes from (1) the business duplicate key, (2) an exclusive registry claim, (3) always looking up before creating, (4) treating a timeout as *unknown*, never as *failed*, so the case waits in `P2P_ERROR` for a manager's retry, which reconciles by lookup first, and (5) a limited number of retries, after which the case goes to `MANUAL_RECONCILIATION`.

`build_payload` sends only final values: supplier id, legal entity, invoice number and its normalised form, dates, currency, payment terms, early-payment terms (percentage, days, deadline), lines with their PO-line refs, amounts, the source-document hash, and the approval records. The five layers stay in Invoice Flow.

A P2P validation error releases the registry claim and returns the case to review (`DOWNSTREAM_REJECTED`). A timeout does not release the claim. If `decide` already finds the key in the registry, it records the downstream status and stops; it does not create. The prototype, on a lookup hit the registry did not already hold, marks the case submitted under that P2P id. Production compares amount, currency and PO on that hit before closing; a mismatch is a reconciliation exception, not a second create. The same comparison applies when the registry says submitted and P2P has no matching record.

## 6. Platform considerations

| Concern | Prototype | Production |
|---|---|---|
| Orchestration | SQLite job table + resumable state machine | Temporal (or Step Functions). Each step becomes an activity unchanged, and workflow history replaces `step_runs`. |
| State | SQLite (`invoiceflow.db`) | Postgres (cases, lineage JSONB, outbox), with an append-only audit table holding only insert grants. |
| Documents | Content-addressed files in `var/blobs` | Object store with object lock (WORM), KMS encryption, retention set by legal entity (e.g. 7–10 years). Retention has to coexist with erasure duties for personal data. |
| Enterprise access | In-process adapters over JSON/SQLite. Supplier master, PO, org and registry adapters have no write methods. | Read-only service accounts per system, mTLS or OAuth client credentials, circuit breakers. Supplier status and PO remaining balance are read at validate and again before create, and are not cached. Other reference data may be cached briefly. |
| AuthN/Z | `X-User` header → user directory → role ranks | OIDC with the corporate IdP and signed role claims. Roles are scoped to legal entity and amount. Segregation of duties: an approver can't be the one who corrected the case. |
| Rate limiting | Token-spacing in the P2P client | Per-integration limits, plus a submission-worker cap tuned to P2P quotas. |
| Error handling | OCR, the model and P2P run outside the database transaction; the step journal, case, audit event and follow-up job commit together. `P2PUnavailable` retries with backoff (max 3), then the job is dead-lettered and the case is `FAILED`. A timeout (lost reply) is `P2P_ERROR`: an AP Manager is alerted, and only an AP Manager can retry, with a reason. The retry looks the invoice up in P2P before any create. A P2P validation error releases the claim and returns to review. An unexpected error parks the case `FAILED` on the failed step, with earlier `step_runs` kept. An LLM failure uses the heuristic for that document. | The same split of transient, uncertain and business-rejection outcomes. Dead-letter alerts on-call, and aged `P2P_ERROR` cases escalate beyond the AP managers. |
| Observability | Event log, step runs with component versions, eval report. An event-log subscriber writes an identifier-only notification outbox and delivers to Slack, a file or the console. Alerts stay identifier-only. Bank details never leave the platform, and the discount digests are the one place amounts go to Slack. | OpenTelemetry trace per case (case ID as trace ID). Metrics for STP rate, exception mix, time in queue, P2P latency and errors, and extractor confidence drift. Alerts on dead-lettered jobs and on unknown submissions older than N minutes. |
| Sensitive data | Bank details are masked in master data. Heuristic mode sends no document text to a model. Grok mode sends the document text; the sample set is synthetic and there is no redaction yet. Known gap TC-06: no rule compares remit-to bank details with Supplier Master, so a bank-change invoice can auto-submit. That rule ships before any pilot. Embedded instructions are flagged and ignored. | PII and bank-detail redaction before any model call; a zero-retention endpoint; field-level encryption for bank data. Bank-detail changes on an invoice never update the master and never auto-submit; they route to vendor management. |
| Deployment and scaling | Single process. | Separate worker pools for intake, extraction and submission, so a mail spike cannot exhaust the P2P quota. Extraction is cached by document hash. Documents and case data stay in the region of the legal entity. |

### Early-payment discounts

`discounts.py` turns each invoice's normalised terms into an opportunity (deadline, discounted amount, savings)
in a rebuildable read model (`discount_opportunities`), and emits `discount.detected / claimed / missed / voided`
events as outcomes change. The queue is read-time: days left depend on the clock, which is injectable
(`INVOICEFLOW_TODAY`). Outcomes depend on the `payments` table in the mock enterprise systems. It stands in for the
payments feed from the ERP or bank, which would land the same rows (case, paid date, amount).

`discount_digest.py` builds the daily (AP Specialist) and weekly (AP Manager) digests, once per period
(`discount_digests`), and emits them as `discount.digest.due` events whose payload is the finished message. `notify.py` maps them
to channels and the Slack sender renders blocks with URL buttons that deep-link into the web UI. A scheduler
(`serve --scheduler`, or cron calling `digest`) is the only new moving part. In production this is a
Temporal/cron schedule and Slack interactivity would replace the URL buttons.

`discount_insights.py` is the one LLM use here, and it follows the extraction rules: the model proposes, deterministic
code verifies. Input is aggregated and de-identified (no vendor names, invoice numbers or amounts). The model
returns a filter plus wording through a strict schema. Every number shown is recomputed from the filter over
our data, and unverifiable proposals are dropped. Failure or no key falls back to rule-based candidates.
The model can't send anything or change a case.

## 7. Release scoping

| Release | Scope |
|---|---|
| **v1 (this design; prototype covers the core path)** | Mailbox intake, PDF and image invoices, one invoice per attachment, PO and non-PO flows, the rule set in the brief, review via API/CLI/minimal web UI (`/ui`, text-page evidence), early-payment capture and digests, safe P2P submission, audit, lineage and identifier-only alerts (discount digests are the amount exception). Extraction is the heuristic by default, and Grok behind the same contract: strict schema, verbatim grounding, heuristic cross-check and safe fallback. Matrix-corpus eval, including replay of the recorded Grok run, wired into CI (today it runs under `pytest` only). **Ask Invoice Flow** in the web UI is browser-only: `web/app.js` `interpret()` maps a phrase to list filters via regex; the chat pane is cosmetic (no server session, no Grok, no multi-turn context). **Shadow mode first:** run on live mail without submitting, and compare against what AP did. |
| v1.1 | Page-image evidence with highlighted regions on the existing reviewer UI. **Line-item correction** (add, edit or remove lines) so an invoice the extractor could not read can be completed rather than only rejected. **Non-invoice triage queue** (or sampled audit) with a reclassify action, so a misclassified invoice cannot be silently archived. Corrections fed back into the matrix / demo sets. Live PO re-read on a validate-only resume, and the bank-detail rule (TC-06), before any pilot. True conversational **Ask Invoice Flow**: server-backed session/history, multi-turn refine of filters (and optional case-scoped Q&A with citations), Grok proposing structured filters/replies with deterministic verification; the model still decides nothing and cannot approve or submit. |
| v2 | Multi-invoice PDF splitting, credit notes, freight/discount allocation across lines, partial receipts (3-way match with goods receipts), supplier-portal intake. STP turned on per supplier as each one's measured precision earns it. |
| v3 | Agentic exception work: gathering evidence, drafting supplier queries, proposing PO-line mappings. **Agents still only propose.** Decision and submission stay deterministic. |

## 8. Prototype ↔ code map

| Responsibility | Module |
|---|---|
| Intake + dedupe | `invoiceflow/intake.py` |
| Document reading / OCR / classification | `invoiceflow/documents.py` |
| Extraction (heuristic, Grok, grounding, fallback) | `invoiceflow/extraction/` |
| Canonical invoice (five layers) | `invoiceflow/models.py` |
| Normalisation | `invoiceflow/normalize.py` |
| Enrichment + matching | `invoiceflow/enrich.py` |
| Rules (versioned) | `invoiceflow/rules/` |
| Routing | `invoiceflow/decision.py` |
| Workflow, resume, job runner | `invoiceflow/workflow.py` |
| State store, jobs, outbox, audit | `invoiceflow/db.py` |
| Human actions + RBAC | `invoiceflow/review.py` |
| P2P submission + reconciliation | `invoiceflow/submission.py` |
| Mock enterprise systems | `invoiceflow/enterprise/systems.py` |
| Lineage / trace | `invoiceflow/trace.py` |
| Anomaly notifications (and digest routing) | `invoiceflow/notify.py` |
| Composition root (store, enterprise, discounts, digests) | `invoiceflow/app.py` |
| Early-payment opportunities, queue, claimed/missed | `invoiceflow/discounts.py` |
| Discount patterns (Grok + verification) | `invoiceflow/discount_insights.py` |
| Daily / weekly Slack digests, scheduler | `invoiceflow/discount_digest.py` |
| Discount API | `invoiceflow/discount_routes.py` |
| Reviewer UI routes + static `/ui` | `invoiceflow/ui_routes.py`, `web/` |
| Evaluation harness | `invoiceflow/evaluation.py` |
| API / CLI (`discounts`, `pay`, `digest`, `insights`, `discounts-seed`, `serve --scheduler`) | `invoiceflow/api.py`, `invoiceflow/__main__.py` |
