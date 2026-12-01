# AI-assisted development disclosure

As the assignment allows, this prototype was built with an AI coding assistant (Claude and Cursor). This note records what that covered and what the author is responsible for defending.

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

## Measured against the live API

- The **Grok extractor** (`invoiceflow/extraction/grok.py`) uses xAI structured outputs (strict `json_schema`) with a local schema check, requires every value to appear verbatim on or near the line it cites (otherwise the heuristic value is used), sets confidence from the document method and agreement with the heuristic (via `FallbackExtractor`), flags embedded instructions with a local scan (`invoiceflow/extraction/injection.py`), and is selected through `get_extractor` modes `grok` / `replay` (with `*-only` variants). Offline tests cover a fake client, a mocked HTTP transport, TC-26 and TC-34 end to end, and the fallback path. A recorded live corpus run is in `reports/eval_sample_inv_grok.md` (grok-4 / `inv-extract-grok-v1`: route 36/44, decision 39/44, fields 350/360, 0 confidently wrong, 0 fallbacks), with responses cached in `data/llm_cache/` for replay — including TC-14 and TC-37..TC-40.
- A second Grok path, **discount pattern insights** (`invoiceflow/discount_insights.py`, prompt `discount-insights-v1`), reuses the same client and strict `json_schema`, verifies filters and numbers locally, falls back to rules when the model is unavailable or ungrounded, and caches under `data/llm_cache/insights-*.json`.

## Not verified in this environment

- The **evaluation harness extension** (corpus support, reason-code checks, baselines and change detection), `sample_inv/eval_plan.json` and `tests/test_eval_corpus.py` were drafted with Claude; the expected reason codes per test case were mapped from the traceability matrix and should be reviewed by the author. The same applies to TC-37..TC-39 (moved from the demo set) and their requirement IDs, which are not in the sheet yet.

Every line in the repository has been read, run and can be explained by the author.
