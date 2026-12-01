# Sample invoices for the traceability matrix (TC-01 … TC-40)

The evaluation corpus: `python -m invoiceflow eval` runs on it by default. One test document per test case in the
*Invoice Flow – Requirements Traceability Matrix* sheet, plus supplier correspondence that must **not** be treated as an
invoice. Everything is built on the prototype's own mock data (`data/enterprise/*.json`), so the files run through
`python -m invoiceflow` unchanged.

TC-37..TC-39 came from the demo set (`data/demo`) and still need rows in the sheet: a stated total *under* the computed
total within tolerance (TC-24 covers *over*), a re-send of a 2024 invoice already in the Invoice Registry from the
legacy process, and a layout the extractor was never built for.

| Folder / file | What it is |
|---|---|
| `documents/` | 40 test-case invoices + 4 non-invoice documents (attachments as they arrive) |
| `emails/` | 44 `.eml` messages to invoices@techglobal.example, with the attachments embedded |
| `inbox/` | The same 44 emails as prototype intake events (`data/inbox` JSON format) |
| `manifest.csv` | Test case → document, email, format, layout, supplier, PO, amounts, scenario, expected result, harness step |
| `labels.json` | Expected fields and route per document, in the same format as `data/demo/labels.json` |
| `eval_plan.json` | Reason codes each case must (not) raise, requirement IDs, known gaps, cases run in isolation |
| `_generator/generate.py` | Regenerates everything: `python sample_inv/_generator/generate.py` |

## Variety

**Layouts (6):** `classic` (left-aligned, A4), `banded` (navy header band, shaded table, US Letter, `$` amounts),
`eu` (Rechnung, `1.234,56` amounts, `dd.mm.yyyy` dates), `modern` (accent bar, amount-due callout at the top,
`dd Mon yyyy`), `serif` (Times letterhead, centred, full grid table, `Month dd, yyyy`), `unseen` (TC-39: "Bill No",
"Issued", "Your order", "Balance due", wording the extractor has no patterns for).

**Formats:** text PDFs, an image-only scanner PDF (TC-04), a phone photo JPG on a desk (TC-05), a phone photo with a
red RECEIVED stamp over the date (TC-26), a low-resolution skewed scan PNG (TC-30), a fax-style 1-bit TIFF (TC-33).

**Payment terms:** TC-40 carries `2/10 Net 30` with the full total on the invoice (no early-payment discount deducted). The
terms normalise to NET30 and match the Supplier Master. The 2% / 10 days is captured as `early_payment_terms` (`2/10`),
flagged with the info result `EARLY_PAYMENT_DISCOUNT` (rule SUP-005, deadline counted from the invoice date) and sent to
P2P as `early_payment`. It is a flag, not a hold: the invoice still auto-submits. The eval harness only sees open
exceptions, so the flag itself is asserted in `tests/test_early_payment.py`.

**Emails:** one per invoice, plus a redelivered message with the same Message-ID (TC-20), one email carrying two
invoices from different suppliers (TC-21 + TC-22), an invoice sent with a bank-change letter (TC-06), a re-send
chasing payment (TC-18), a German-language email (TC-27), and correspondence: statement of account (X-01), credit note (X-02),
a payment-status question with no attachment (X-03) and a PO acknowledgement (X-04).

## Seed data these cases rely on

`data/enterprise/` already holds the records some cases need beyond the original mock data: SUP-007 Vandelay (blocked,
TC-05), PO-1005 (canceled, TC-16), and the 2024 registry entry INV20240077 (`registry_seed.json`, TC-38).

## Regenerating

Text PDFs regenerate byte-for-byte. The image documents (TC-04, TC-05, TC-26, TC-30, TC-33) do not: their pixels depend
on the installed pdfium / Pillow versions, and new pixels mean new OCR text, which invalidates both the heuristic
baseline and the recorded Grok responses in `data/llm_cache/`. To change one case, generate into a scratch folder with
`SAMPLE_INV_OUT=/tmp/sinv python sample_inv/_generator/generate.py` and copy over only the files that should change
(plus `labels.json`, `manifest.csv` and `inbox/`).

## Running them

```bash
python -m invoiceflow reset
python -m invoiceflow fault drop_response NW89135          # TC-35: P2P accepts, response lost
python -m invoiceflow fault unavailable INV20262036 --times 5   # TC-36: P2P errors on create
python -m invoiceflow ingest sample_inv/inbox/*.json
python -m invoiceflow run && python -m invoiceflow queue
```

Order and state matter for a few cases:
- **TC-18** is a duplicate of TC-01, so TC-01 must be submitted first (the inbox files are numbered so it is).
- **TC-13 / TC-14** test PO-1001's 7,700.00 remaining balance. If earlier Acme invoices have consumed that balance,
  run them against a fresh `reset` on their own (the eval harness does this via `isolate` in `eval_plan.json`).
- **TC-21, TC-22, TC-33** need a manual step after processing (see the `test_harness` column in `manifest.csv`).
- **TC-36:** the mock P2P can only simulate *unavailable*, not a validation error. A `reject` fault in `MockP2P`
  would make this test match the requirement exactly.

## How the prototype's extractor reads them (checked)

Every document was put through the prototype's `read_document` → `classify` → `HeuristicExtractor`. For 39 of the 43, the
invoice number, PO, currency and total match `labels.json`, and the four non-invoices classify as `not_invoice`.
The scanned and photographed files go through OCR, so their confidence is capped at 0.75 and they always go to review. Four are imperfect on purpose:
- **TC-05** (photo): header read; the line table is not.
- **TC-26** (stamped photo): the stamp garbles the date, invoice number and PO, e.g. `Nov 21, 202B10V 27 202`. That is the value the reviewer corrects.
- **TC-30** (degraded scan): header read; lines and total are not.
- **TC-39** (unseen layout): only the supplier is read; every other field is left missing rather than guessed.

All four still go to review, and none is archived as correspondence.

## Mapping to the matrix

The sheet's first draft used placeholder IDs (SUP-1001, PO-5001 …). These files use the prototype's real records
instead: Acme = SUP-001, Northwind = SUP-002, Globex Consulting = SUP-003, Globex Logistics = SUP-004,
Initech = SUP-005 (inactive), Umbrella = SUP-006; PO-1001/1002 open, PO-1003 closed, PO-1004 open (EUR).
`manifest.csv` has the exact values for each test case.

All suppliers, people, bank details and amounts are fictional.
