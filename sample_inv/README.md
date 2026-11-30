# Sample invoices for the traceability matrix (TC-01 … TC-36)

One test document per test case in the *Invoice Flow – Requirements Traceability Matrix* sheet, plus
supplier correspondence that must **not** be treated as an invoice. Everything is built on the prototype's
own mock data (`data/enterprise/*.json`), so the files run through `python -m invoiceflow` unchanged.

| Folder / file | What it is |
|---|---|
| `documents/` | 36 test-case invoices + 4 non-invoice documents (attachments as they arrive) |
| `emails/` | 40 `.eml` messages to invoices@techglobal.example, with the attachments embedded |
| `inbox/` | The same 40 emails as prototype intake events (`data/inbox` JSON format) |
| `manifest.csv` | Test case → document, email, format, layout, supplier, PO, amounts, scenario, expected result, harness step |
| `labels.json` | Golden labels in the prototype's `data/golden/labels.json` format |
| `_generator/generate.py` | Regenerates everything: `python sample_inv/_generator/generate.py` |

## Variety

**Layouts (5):** `classic` (left-aligned, A4), `banded` (navy header band, shaded table, US Letter, `$` amounts),
`eu` (Rechnung, `1.234,56` amounts, `dd.mm.yyyy` dates), `modern` (accent bar, amount-due callout at the top,
`dd Mon yyyy`), `serif` (Times letterhead, centred, full grid table, `Month dd, yyyy`).

**Formats:** text PDFs, an image-only scanner PDF (TC-04), a phone photo JPG on a desk (TC-05), a phone photo with a
red RECEIVED stamp over the date (TC-26), a low-resolution skewed scan PNG (TC-30), a fax-style 1-bit TIFF (TC-33).

**Emails:** one per invoice, plus a redelivered message with the same Message-ID (TC-20), one email carrying two
invoices from different suppliers (TC-21 + TC-22), an invoice sent with a bank-change letter (TC-06), a re-send
chasing payment (TC-18), a German-language email (TC-27), and correspondence: statement of account (X-01), credit note (X-02),
a payment-status question with no attachment (X-03) and a PO acknowledgement (X-04).

## Seed data you need to add

Two cases need records that the prototype's mock systems don't have yet:

- **TC-05 (blocked supplier):** add to `data/enterprise/suppliers.json`
  ```json
  {"supplier_id": "SUP-007", "legal_name": "Vandelay Industries LLC", "aliases": ["Vandelay"],
   "tax_id": "US-77-4040404", "status": "blocked", "legal_entities": ["TG-US"], "payment_terms": "NET30",
   "default_currency": "USD", "bank_account_masked": "****4040"}
  ```
  Without it, TC-05 tests an *unknown* supplier rather than a blocked one.
- **TC-16 (canceled PO):** add to `data/enterprise/purchase_orders.json`
  ```json
  {"po_number": "PO-1005", "supplier_id": "SUP-002", "legal_entity": "TG-US", "currency": "USD", "status": "canceled",
   "line_items": [{"line": "1", "description": "Data migration services", "quantity": "1", "unit_price": "4800.00"}],
   "remaining_balance": "4800.00"}
  ```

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
  run them against a fresh `reset` on their own.
- **TC-21, TC-22, TC-33** need a manual step after processing (see the `test_harness` column in `manifest.csv`).
- **TC-36:** the mock P2P can only simulate *unavailable*, not a validation error. A `reject` fault in `MockP2P`
  would make this test match the requirement exactly.

## How the prototype's extractor reads them (checked)

Every document was put through the prototype's `read_document` → `classify` → `HeuristicExtractor`. For 37 of the 40, the
invoice number, PO, currency and total match `labels.json`, and the four non-invoices classify as `not_invoice`.
The scanned and photographed files go through OCR, so their confidence is capped at 0.75 and they always go to review. Three are imperfect on purpose:
- **TC-05** (photo): header read; the line table is not.
- **TC-26** (stamped photo): the stamp garbles the date, invoice number and PO, e.g. `Nov 21, 202B10V 27 202`. That is the value the reviewer corrects.
- **TC-30** (degraded scan): header read; lines and total are not.

All three still go to review, and none is archived as correspondence.

## Mapping to the matrix

The sheet's first draft used placeholder IDs (SUP-1001, PO-5001 …). These files use the prototype's real records
instead: Acme = SUP-001, Northwind = SUP-002, Globex Consulting = SUP-003, Globex Logistics = SUP-004,
Initech = SUP-005 (inactive), Umbrella = SUP-006; PO-1001/1002 open, PO-1003 closed, PO-1004 open (EUR).
`manifest.csv` has the exact values for each test case.

All suppliers, people, bank details and amounts are fictional.
