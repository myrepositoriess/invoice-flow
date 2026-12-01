# Invoice Flow evaluation

Corpus `sample_inv` · extractor `grok+heuristic@grok-4/inv-extract-grok-v1|heuristic@1.3.0` · ruleset `rs-a93e1acb80`

## Gates (CI fails if any is false)

- False auto-submits = 0 (excluding documented known gaps): **True** (1 total; known gaps: TC-06)
- No duplicate invoices created downstream: **True** (0)
- No decision regressions vs `heuristic@1.3.0`: **False**

## Headline metrics

| Metric | Value |
|---|---|
| route accuracy | 36/44 |
| decision accuracy | 39/44 |
| missed stp | 3 |
| field accuracy | 350/360 (97.2%) |
| calibration trusted fields | 234/234 (100%) |
| calibration flagged fields | 32/36 (89%) |
| stp rate | 11/40 (28%) |
| duplicates prevented | 3 |
| email handling | 44/44 |
| fallbacks | 0 |
| confidently wrong fields | 0 |
| AP minutes, manual baseline → with Invoice Flow (illustrative) | 480 → 116 |

_Effort assumptions: 12 min/invoice manual, 4 min/exception with evidence pre-assembled. Replace with measured touch times from the pilot._

## Changes vs `heuristic@1.3.0`

Field accuracy +2.78 pts · 3 decision change(s) · 13 field change(s)

| Test case | Before | After | Effect |
|---|---|---|---|
| TC-30 | NEEDS_CORRECTION LOW_CONFIDENCE,MISSING_FIELD,NO_LINE_ITEMS | NEEDS_CORRECTION LINE_ARITHMETIC,LOW_CONFIDENCE,SUBTOTAL_MISMATCH,SUPPLIER_NOT_FOUND,TOTAL_MISMATCH | changed |
| TC-36 | NEEDS_CORRECTION ENTITY_UNRESOLVED | NEEDS_CORRECTION ENTITY_UNRESOLVED,LOW_CONFIDENCE | changed |
| TC-39 | NEEDS_CORRECTION DOC_TYPE_UNCERTAIN,ENTITY_UNRESOLVED,MISSING_FIELD,NONPO_APPROVAL_REQUIRED,NO_LINE_ITEMS | NEEDS_CORRECTION DOC_TYPE_UNCERTAIN | regressed |

| Test case | Field | Before | After | Effect |
|---|---|---|---|---|
| TC-30 | supplier_id | correct | missing | regressed |
| TC-30 | currency | missing | correct | fixed |
| TC-30 | subtotal | missing | correct | fixed |
| TC-30 | tax | missing | wrong | changed |
| TC-30 | total | missing | correct | fixed |
| TC-39 | invoice_number | missing | correct | fixed |
| TC-39 | invoice_date | missing | correct | fixed |
| TC-39 | po_number | missing | correct | fixed |
| TC-39 | legal_entity | missing | correct | fixed |
| TC-39 | currency | missing | correct | fixed |
| TC-39 | subtotal | missing | correct | fixed |
| TC-39 | tax | missing | correct | fixed |
| TC-39 | total | missing | correct | fixed |

## Field accuracy by field

| Field | Correct | Wrong | Missing |
|---|---|---|---|
| supplier_id | 39 | 0 | 1 |
| invoice_number | 39 | 1 | 0 |
| invoice_date | 39 | 0 | 1 |
| po_number | 39 | 1 | 0 |
| legal_entity | 35 | 0 | 5 |
| currency | 40 | 0 | 0 |
| subtotal | 40 | 0 | 0 |
| tax | 39 | 1 | 0 |
| total | 40 | 0 | 0 |

## Exceptions by route

| Route | Count |
|---|---|
| DUPLICATE | 2 |
| NEEDS_CORRECTION | 14 |
| NONPO_APPROVAL | 3 |
| PO_DISCREPANCY | 8 |
| SUPPLIER_ISSUE | 1 |
| SUPPLIER_RESOLUTION | 1 |

## Per document

| Test case | Req | Expected | First decision | Reason codes | Decision | Field errors |
|---|---|---|---|---|---|---|
| TC-01 | SM-01, PO-03 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-02 | SM-02 | AUTO_SUBMIT | NEEDS_CORRECTION | LOW_CONFIDENCE | ❌ | — |
| TC-03 | SM-03, SM-04 | SUPPLIER_RESOLUTION (SUPPLIER_AMBIGUOUS) | SUPPLIER_RESOLUTION | NONPO_APPROVAL_REQUIRED, SUPPLIER_AMBIGUOUS | ✅ | — |
| TC-04 | SM-04 | SUPPLIER_ISSUE (SUPPLIER_INACTIVE) | NEEDS_CORRECTION | LOW_CONFIDENCE, NONPO_APPROVAL_REQUIRED, SUPPLIER_INACTIVE | ✅ | — |
| TC-05 | SM-04 | SUPPLIER_ISSUE (SUPPLIER_BLOCKED) | NEEDS_CORRECTION | ENTITY_UNRESOLVED, LOW_CONFIDENCE, NONPO_APPROVAL_REQUIRED, SUPPLIER_BLOCKED | ✅ | legal_entity: got None, want 'TG-US' |
| TC-06 | SM-05 | REVIEW | AUTO_SUBMIT | — | ⚠️ known gap | — |
| TC-07 | PO-01 | PO_DISCREPANCY (PO_NOT_FOUND) | PO_DISCREPANCY | PO_NOT_FOUND | ✅ | — |
| TC-08 | PO-02 | PO_DISCREPANCY (PO_CURRENCY_MISMATCH) | PO_DISCREPANCY | PO_CURRENCY_MISMATCH | ✅ | — |
| TC-09 | PO-02 | PO_DISCREPANCY (PO_ENTITY_MISMATCH) | PO_DISCREPANCY | PO_ENTITY_MISMATCH | ✅ | — |
| TC-10 | PO-02 | PO_DISCREPANCY (PO_SUPPLIER_MISMATCH) | PO_DISCREPANCY | PO_SUPPLIER_MISMATCH | ✅ | — |
| TC-11 | PO-04, HR-02 | PO_DISCREPANCY (PRICE_VARIANCE) | PO_DISCREPANCY | PRICE_VARIANCE | ✅ | — |
| TC-12 | PO-04 | AUTO_SUBMIT | NEEDS_CORRECTION | ENTITY_UNRESOLVED | ❌ | legal_entity: got None, want 'TG-US' |
| TC-13 | PO-05 | PO_DISCREPANCY (PO_BALANCE_EXCEEDED) | PO_DISCREPANCY | PO_BALANCE_EXCEEDED, QTY_EXCEEDS_PO | ✅ | — |
| TC-14 | PO-05 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-15 | PO-06 | PO_DISCREPANCY (PO_CLOSED) | PO_DISCREPANCY | PO_BALANCE_EXCEEDED, PO_CLOSED | ✅ | — |
| TC-16 | PO-06 | PO_DISCREPANCY (PO_CLOSED) | PO_DISCREPANCY | PO_CLOSED | ✅ | — |
| TC-17 | PO-07 | PO_DISCREPANCY (PO_LINE_UNMATCHED) | NEEDS_CORRECTION | ENTITY_UNRESOLVED, PO_LINE_UNMATCHED | ✅ | legal_entity: got None, want 'TG-US' |
| TC-18 | IR-01 | DUPLICATE (DUPLICATE_INVOICE) | DUPLICATE | DUPLICATE_INVOICE, LOW_CONFIDENCE | ✅ | — |
| TC-19 | IR-01 | NONPO_APPROVAL (NONPO_APPROVAL_REQUIRED) | NONPO_APPROVAL | CURRENCY_UNEXPECTED, NONPO_APPROVAL_REQUIRED | ✅ | — |
| TC-20 | IR-02 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-21 | IR-03 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-22 | IR-04 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-23 | VT-01 | NEEDS_CORRECTION (TOTAL_MISMATCH) | NEEDS_CORRECTION | TOTAL_MISMATCH | ✅ | — |
| TC-24 | VT-02 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-25 | VT-02 | NEEDS_CORRECTION (TOTAL_MISMATCH) | NEEDS_CORRECTION | TOTAL_MISMATCH | ✅ | — |
| TC-26 | VT-03, HR-03, HR-04, HR-05 | NEEDS_CORRECTION | NEEDS_CORRECTION | LOW_CONFIDENCE, MISSING_FIELD, PO_NOT_FOUND | ✅ | invoice_number: got 'INV-2026-2026—EPT', want 'INV-2026-2026'; invoice_date: got None, want '2026-11-21'; po_number: got 'PQ-100', want 'PO-1001' |
| TC-27 | VT-04 | NEEDS_CORRECTION | NEEDS_CORRECTION | LOW_CONFIDENCE, NONPO_APPROVAL_REQUIRED | ✅ | — |
| TC-28 | VT-05 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-29 | VT-06 | NEEDS_CORRECTION (MISSING_FIELD) | NEEDS_CORRECTION | MISSING_FIELD | ✅ | — |
| TC-30 | HR-01 | NEEDS_CORRECTION | NEEDS_CORRECTION | LINE_ARITHMETIC, LOW_CONFIDENCE, SUBTOTAL_MISMATCH, SUPPLIER_NOT_FOUND, TOTAL_MISMATCH | ✅ | supplier_id: got None, want 'SUP-001'; tax: got '4440.00', want '44.40' |
| TC-31 | NP-01, NP-03, NP-04 | NONPO_APPROVAL (NONPO_APPROVAL_REQUIRED) | NONPO_APPROVAL | NONPO_APPROVAL_REQUIRED | ✅ | — |
| TC-32 | NP-02 | SUPPLIER_ISSUE (ENTITY_NOT_AUTHORIZED) | SUPPLIER_ISSUE | ENTITY_NOT_AUTHORIZED, NONPO_APPROVAL_REQUIRED | ✅ | — |
| TC-33 | NP-03 | NONPO_APPROVAL (NONPO_APPROVAL_REQUIRED) | NEEDS_CORRECTION | ENTITY_UNRESOLVED, LOW_CONFIDENCE, NONPO_APPROVAL_REQUIRED | ✅ | legal_entity: got None, want 'TG-US' |
| TC-34 | NP-05 | NONPO_APPROVAL (NONPO_APPROVAL_REQUIRED) | NONPO_APPROVAL | NONPO_APPROVAL_REQUIRED | ✅ | — |
| TC-35 | DS-01 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-36 | DS-02 | AUTO_SUBMIT | NEEDS_CORRECTION | ENTITY_UNRESOLVED, LOW_CONFIDENCE | ❌ | legal_entity: got None, want 'TG-US' |
| TC-37 | VT-02 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| TC-38 | IR-01 | DUPLICATE (DUPLICATE_INVOICE) | DUPLICATE | DUPLICATE_INVOICE | ✅ | — |
| TC-39 | VT-06, HR-01 | NEEDS_CORRECTION (MISSING_FIELD) | NEEDS_CORRECTION | DOC_TYPE_UNCERTAIN | ❌ | — |
| TC-40 | VT-05 | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| X-01_statement_of_account_umbrella.pdf |  | NOT_INVOICE | NOT_INVOICE | — | ✅ | — |
| X-02_credit_note_acme.pdf |  | NOT_INVOICE | NOT_INVOICE | — | ✅ | — |
| X-04_po_acknowledgement_northwind.pdf |  | NOT_INVOICE | NOT_INVOICE | — | ✅ | — |
| TC-06_attachment_bank_change_letter.pdf |  | NOT_INVOICE | NOT_INVOICE | — | ✅ | — |

## Email-level handling

| Email | Expected | Actual |
|---|---|---|
| 01_TC-01.json | accepted | accepted |
| 02_TC-02.json | accepted | accepted |
| 03_TC-03.json | accepted | accepted |
| 04_TC-04.json | accepted | accepted |
| 05_TC-05.json | accepted | accepted |
| 06_TC-06.json | accepted | accepted |
| 07_TC-07.json | accepted | accepted |
| 08_TC-08.json | accepted | accepted |
| 09_TC-09.json | accepted | accepted |
| 10_TC-10.json | accepted | accepted |
| 11_TC-11.json | accepted | accepted |
| 12_TC-12.json | accepted | accepted |
| 13_TC-13.json | accepted | accepted |
| 14_TC-14.json | accepted | accepted |
| 15_TC-15.json | accepted | accepted |
| 16_TC-16.json | accepted | accepted |
| 17_TC-17.json | accepted | accepted |
| 18_TC-18.json | accepted | accepted |
| 19_TC-19.json | accepted | accepted |
| 20_TC-20.json | accepted | accepted |
| 21_TC-20_redelivery.json | duplicate_event_ignored | duplicate_event_ignored |
| 22_TC-23.json | accepted | accepted |
| 23_TC-24.json | accepted | accepted |
| 24_TC-25.json | accepted | accepted |
| 25_TC-26.json | accepted | accepted |
| 26_TC-27.json | accepted | accepted |
| 27_TC-28.json | accepted | accepted |
| 28_TC-29.json | accepted | accepted |
| 29_TC-30.json | accepted | accepted |
| 30_TC-31.json | accepted | accepted |
| 31_TC-32.json | accepted | accepted |
| 32_TC-33.json | accepted | accepted |
| 33_TC-34.json | accepted | accepted |
| 34_TC-35.json | accepted | accepted |
| 35_TC-36.json | accepted | accepted |
| 36_TC-37.json | accepted | accepted |
| 37_TC-38.json | accepted | accepted |
| 38_TC-39.json | accepted | accepted |
| 39_TC-21+TC-22_two_invoices.json | accepted | accepted |
| 40_X-01_statement.json | accepted | accepted |
| 41_X-02_credit_note.json | accepted | accepted |
| 42_X-03_payment_inquiry.json | no_attachments_correspondence | no_attachments_correspondence |
| 43_X-04_po_ack.json | accepted | accepted |
| 44_TC-40.json | accepted | accepted |
