# AI-assisted development disclosure

As the assignment allows, this prototype was built with an AI coding assistant (Claude). This note records what that covered and what the author is responsible for defending.

## What the assistant did

- Wrote first drafts of most modules and the tests, working from an architecture and a set of design rules decided up front ("AI proposes, rules decide, humans authorize", five lineage layers per field, lookup-before-create, resume at the earliest affected step).
- Wrote the synthetic data generator, the README, and drafts of the architecture and brief documents.

## What came from design decisions, not generated defaults

- **System boundaries:** extraction kept separate from normalisation; a single module allowed to change P2P; read-only enterprise adapters; no AI identity in the user directory.
- **Deep area:** chosen deliberately as the rules, routing and resumable-workflow core plus reliable submission, rather than extraction quality.
- **Risk posture:** a timeout means *unknown*, not *failed*; ambiguous formats are never guessed; OCR always goes to a human; unseen layouts are sent to a person instead of being filed as non-invoices; `AUTO_SUBMIT` is reserved for invoices no human touched, so the STP metric can't be inflated.
- **Scenario set:** every row of the brief's exception table has a labelled case, plus one deliberately unseen layout that tests generalisation honestly.

## Bugs caught by running the system (not by the first draft)

| Found by | Bug | Fix |
|---|---|---|
| Smoke run | Supplier-style suffix stripping made "TechGlobal Inc.", "Ltd" and "GmbH" identical, so no invoice resolved a legal entity. | Entity matching keeps legal suffixes (`enrich.match_entity`). |
| Smoke run | The line item "Freight forwarding …" matched the totals label "freight", which dropped the line and broke the totals. | A full table row takes precedence over a totals label. |
| Unit test | An impossible date ("31/31/2026") crashed normalisation instead of going to review. | `parse_date` returns *invalid* and the field goes to a human. |
| Eval design | An unfamiliar layout was classified "not an invoice", which would drop it silently. | Added the `uncertain` class and the `DOC_TYPE_UNCERTAIN` rule. |

## Not verified in this environment

- The **Claude extractor** (`invoiceflow/extraction/claude.py`) is implemented and unit-tested with a fake client (quote verification, confidence capping, cache/replay). It was **not run against the live API**, because the build sandbox had no outbound access. Run it with `INVOICEFLOW_EXTRACTOR=claude` and `ANTHROPIC_API_KEY` set, then `python -m invoiceflow eval --extractor claude`.

Every line in the repository has been read, run and can be explained by the author.
