# Invoice Flow evaluation

Extractor `heuristic@1.3.0` · ruleset `rs-7dfec34e0b`

## Gates (CI fails if either is false)

- False auto-submits = 0: **True** (0)
- No duplicate invoices created downstream: **True** (0)

## Headline metrics

| Metric | Value |
|---|---|
| route accuracy | 17/17 |
| missed stp | 0 |
| field accuracy | 136/144 (94.4%) |
| calibration trusted fields | 95/95 (100%) |
| calibration flagged fields | 7/7 (100%) |
| stp rate | 5/16 (31%) |
| duplicates prevented | 3 |
| email handling | 2/2 |
| AP minutes, manual baseline → with Invoice Flow (illustrative) | 192 → 44 |

_Effort assumptions: 12 min/invoice manual, 4 min/exception with evidence pre-assembled. Replace with measured touch times from the pilot._

## Exceptions by route

| Route | Count |
|---|---|
| DUPLICATE | 2 |
| NEEDS_CORRECTION | 3 |
| NONPO_APPROVAL | 1 |
| PO_DISCREPANCY | 3 |
| SUPPLIER_ISSUE | 1 |
| SUPPLIER_RESOLUTION | 1 |

## Field accuracy by field

| Field | Correct |
|---|---|
| supplier_id | 16/16 (100%) |
| invoice_number | 15/16 (94%) |
| invoice_date | 15/16 (94%) |
| po_number | 15/16 (94%) |
| legal_entity | 15/16 (94%) |
| currency | 15/16 (94%) |
| subtotal | 15/16 (94%) |
| tax | 15/16 (94%) |
| total | 15/16 (94%) |

## Per document

| File | Expected | First decision | OK | Final state | Field errors |
|---|---|---|---|---|---|
| 01_clean_po.pdf | AUTO_SUBMIT | AUTO_SUBMIT | ✅ | SUBMITTED | — |
| 02_price_variance.pdf | PO_DISCREPANCY | PO_DISCREPANCY | ✅ | AWAITING_REVIEW | — |
| 03_eu_over_balance.pdf | PO_DISCREPANCY | PO_DISCREPANCY | ✅ | AWAITING_REVIEW | — |
| 04_closed_po.pdf | PO_DISCREPANCY | PO_DISCREPANCY | ✅ | AWAITING_REVIEW | — |
| 05_ambiguous_supplier.pdf | SUPPLIER_RESOLUTION | SUPPLIER_RESOLUTION | ✅ | AWAITING_REVIEW | — |
| 06_non_po.pdf | NONPO_APPROVAL | NONPO_APPROVAL | ✅ | AWAITING_REVIEW | — |
| 08_resent_invoice.pdf | DUPLICATE | DUPLICATE | ✅ | DUPLICATE | — |
| 09a_two_invoices_northwind.pdf | AUTO_SUBMIT | AUTO_SUBMIT | ✅ | SUBMITTED | — |
| 09b_two_invoices_acme.pdf | AUTO_SUBMIT | AUTO_SUBMIT | ✅ | SUBMITTED | — |
| 11_rounding_within_tolerance.pdf | AUTO_SUBMIT | AUTO_SUBMIT | ✅ | SUBMITTED | — |
| 12_total_mismatch.pdf | NEEDS_CORRECTION | NEEDS_CORRECTION | ✅ | AWAITING_REVIEW | — |
| 13_scanned_invoice.png | NEEDS_CORRECTION | NEEDS_CORRECTION | ✅ | AWAITING_REVIEW | — |
| 14_downstream_timeout.pdf | AUTO_SUBMIT | AUTO_SUBMIT | ✅ | SUBMITTED | — |
| 15_inactive_supplier.pdf | SUPPLIER_ISSUE | SUPPLIER_ISSUE | ✅ | AWAITING_REVIEW | — |
| 16_legacy_duplicate.pdf | DUPLICATE | DUPLICATE | ✅ | DUPLICATE | — |
| 18_unseen_layout.pdf | NEEDS_CORRECTION | NEEDS_CORRECTION | ✅ | AWAITING_REVIEW | invoice_number: got None, want 'AC-55120'; invoice_date: got None, want '2026-11-23'; po_number: got None, want 'PO-1001'; legal_entity: got None, want 'TG-US'; currency: got None, want 'USD'; subtotal: got None, want '400.00'; tax: got None, want '32.00'; total: got None, want '432.00'; line_count: got 0, want 1 |
| 10_statement_of_account.pdf | NOT_INVOICE | NOT_INVOICE | ✅ | NOT_INVOICE | — |

## Email-level handling

| Email | Expected | Actual |
|---|---|---|
| 07.json | duplicate_event_ignored | duplicate_event_ignored |
| 17.json | no_attachments_correspondence | no_attachments_correspondence |
