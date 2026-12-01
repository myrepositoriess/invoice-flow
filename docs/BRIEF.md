# Invoice Flow: Technical Implementation Brief

*Architecture: [`ARCHITECTURE.md`](ARCHITECTURE.md). Evidence: [`eval_report.md`](../reports/eval_report.md) (demo set), [`eval_sample_inv_heuristic.md`](../reports/eval_sample_inv_heuristic.md) (matrix set). Matches the code as of 30 Nov 2026.*

## Purpose, assumptions and trade-offs

AI widens what we can read, but never what we will pay: every outcome that moves money is decided by versioned, tested code or an authorized person. Prototype claims are checked against the code and its 30 Nov eval; anything not built is marked production or planned.

Depth went into rules, routing, resume and safe submission rather than extraction, because no model makes payments safe. At launch we trade a lower straight-through processing (STP) rate for zero false passes. Business owners still decide retention, tolerances, the approver matrix, P2P lookup support and LLM terms.

## A. Document understanding and extraction

Reading the document is the only probabilistic step, and no extracted value is trusted until code has checked it.

- **Technique by job.** We use the text layer first and Tesseract OCR only when there isn't one (`documents.py`). One extraction contract has two implementations: a deterministic heuristic (default) and Grok (xAI) with a strict JSON schema, falling back to the heuristic (`extraction/`). Templates come later, for high-volume suppliers. An unfamiliar layout is classified uncertain and goes to a person. Gaps for v1.1: reviewers can't key in line items, so an invoice with no readable lines can only be rejected; and not-invoices (statements, credit notes) are archived unreviewed, so a triage queue with a reclassify action is added.
- **Validation.** Grok's output is schema-checked locally; any failure (no key, network, schema) falls back to the heuristic. Rules recompute the arithmetic; a total off by more than $1.00 raises `TOTAL_MISMATCH`.
- **Evidence.** Each value keeps its verbatim source line, page, character offsets and read method; files are stored by SHA-256. Every model value must appear verbatim on or next to the line it cites; if not, it is rejected and the heuristic's value is used.
- **Confidence and gaps.** Confidence comes from how the text was read (0.95 text layer, 0.75 OCR), never the model's own estimate: grounding plus agreement with the heuristic decide it. Below 0.85 raises `LOW_CONFIDENCE`, so OCR values always go to a person; Grok–heuristic disagreement caps confidence at 0.80. A missing field raises `MISSING_FIELD` and is never filled in.

## B. Enrichment and business logic

Code resolves suppliers and POs against authoritative records; a person decides anything code can't.

- **Applicable records.** The PO is fetched first, since it can back up a name match. Candidates score 1.0 for a tax ID, 0.92 for an exact name or alias, at most 0.85 for a fuzzy match. A supplier resolves only on a unique tax ID, one strong name match, or a name match that agrees with the PO; status, entity and PO checks follow.
- **Ambiguity.** Otherwise `SUPPLIER_AMBIGUOUS` lists ranked candidates with reasons, and the reviewer can only pick a Supplier Master record. An ambiguous PO line raises `PO_LINE_UNMATCHED` and is never assigned automatically.
- **Rules.** 18 rules, each a pure function registered with `@rule(id, semver, description)` (`rules/builtin.py`); a rule-set hash stamped on every validation makes any decision replayable. A `review` can be approved by a named minimum role; a `fail` means the data must change.
- **No silent substitution.** The final value is the human correction if there is one, then the enterprise value, then the normalized document value. Payment terms always come from Supplier Master (TC-28), and the enterprise adapters have no write methods.

**Deterministic vs AI.** Anything that decides money or eligibility is deterministic: normalization, supplier and PO resolution, arithmetic, tolerances, duplicate checks and routing. Routing is a pure function of the rule results (`decision.py`) that picks one queue by fixed priority and keeps every reason code; `AUTO_SUBMIT` is only for invoices no person touched, so the STP rate can't be inflated. AI helps where the task is interpretation and a wrong answer gets caught downstream: today, reading documents and flagging embedded instructions. Planned (v3): ranking supplier candidates by trading name or address when there's no tax ID, proposing PO-line mappings when descriptions differ, explaining exceptions in plain language and drafting supplier queries. Each is a proposal shown with its evidence; a deterministic rule or a named reviewer still resolves it, and the AI never gets an approval role.

## C. Orchestration and extensibility

Each invoice is a persisted state machine that resumes at the first unfinished step after a crash, retry or review.

- **Steps.** read → classify → extract → normalize → enrich → validate → decide → submit (`workflow.py`). Each step's output is saved per run; steps never call each other.
- **State and resume.** SQLite (WAL) and an in-process job runner stand in for Postgres and Temporal (`db.py`). A `next_step` pointer marks the resume point: identity-field corrections resume at enrich, others at validate, so OCR and LLM extraction never re-run or get billed twice.
- **Failure.** Jobs retry up to three times with backoff, then go to a dead-letter queue with an on-call alert. A P2P timeout is treated as `UNKNOWN`, not failed, and triggers a lookup.
- **Duplicates.** Four layers: message ID and file hash at intake, the business-key rule, an atomic Invoice Registry claim, and an outbox that always looks up before it creates (`submission.py`). The mock P2P is deliberately not idempotent; in the eval a dropped response and a redelivered email produced zero duplicates.
- **Evolution.** A new rule is a function, a test and a gold case; a new system is an adapter. Slack alerts subscribe to the event log (`notify.py`) without touching the workflow.

## D. Governance, traceability and evaluation

Every submitted value traces to its source, and CI blocks changes that let a bad invoice through.

- **Trace.** `python -m invoiceflow trace <case> <field>` shows five layers: document text with evidence, extracted, normalized, enterprise value with its source record, and any correction. The P2P payload uses only final values.
- **AI vs authoritative.** Each field records its source (document, enterprise or human) with extractor and confidence. AI has no user identity, so it cannot approve anything; instructions injected into a document are flagged, not followed (TC-34).
- **Corrections and approvals.** A correction is a new layer, checked by the pipeline's own parsers. An approval needs a reason and a minimum role (`ap_specialist` for price and quantity variances, `ap_manager` for PO overages and non-PO invoices); a `fail` can never be approved. Each approval stores a fingerprint of the exception and every invoice value it covered, so any later change makes it lapse. Every action is an append-only event with before and after values.
- **Regression.** Demo set: 17/17 decisions right. Matrix set: 36/40, 95.7% field accuracy, no confidently wrong fields; three misses are needless reviews, the fourth is TC-06. CI fails on any false auto-submit outside documented gaps, any downstream duplicate, or any decision worse than the saved baseline (`tests/test_eval_corpus.py`). Grok's live run is pending.
- **Observability.** Each case keeps its step runs, events and versions (extractor and rule-set hash). Each review route alerts its own Slack channel.
- **Sensitive data.** Alerts carry IDs only, never amounts or bank details. Known gap: no rule yet checks invoice bank details against Supplier Master, so TC-06 auto-submits (pinned by a strict `xfail` test); it is fixed before any pilot. Production adds OIDC sign-in (stubbed with an `X-User` header), field-level encryption and zero-retention LLM calls.
