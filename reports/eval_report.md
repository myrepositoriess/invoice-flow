# Invoice Flow evaluation

Corpus `golden` · extractor `heuristic@1.3.0` · ruleset `rs-7dfec34e0b`

## Gates (CI fails if any is false)

- False auto-submits = 0 (excluding documented known gaps): **True** (0 total; known gaps: none)
- No duplicate invoices created downstream: **True** (0)

## Headline metrics

| Metric | Value |
|---|---|
| route accuracy | 17/17 |
| decision accuracy | 17/17 |
| missed stp | 0 |
| field accuracy | 136/144 (94.4%) |
| calibration trusted fields | 95/95 (100%) |
| calibration flagged fields | 7/7 (100%) |
| stp rate | 5/16 (31%) |
| duplicates prevented | 3 |
| email handling | 2/2 |
| fallbacks | 0 |
| confidently wrong fields | 0 |
| AP minutes, manual baseline → with Invoice Flow (illustrative) | 192 → 44 |

_Effort assumptions: 12 min/invoice manual, 4 min/exception with evidence pre-assembled. Replace with measured touch times from the pilot._

## Field accuracy by field

| Field | Correct | Wrong | Missing |
|---|---|---|---|
| supplier_id | 16 | 0 | 0 |
| invoice_number | 15 | 0 | 1 |
| invoice_date | 15 | 0 | 1 |
| po_number | 15 | 0 | 1 |
| legal_entity | 15 | 0 | 1 |
| currency | 15 | 0 | 1 |
| subtotal | 15 | 0 | 1 |
| tax | 15 | 0 | 1 |
| total | 15 | 0 | 1 |

## Exceptions by route

| Route | Count |
|---|---|
| DUPLICATE | 2 |
| NEEDS_CORRECTION | 3 |
| NONPO_APPROVAL | 1 |
| PO_DISCREPANCY | 3 |
| SUPPLIER_ISSUE | 1 |
| SUPPLIER_RESOLUTION | 1 |

## Per document

| Test case | Req | Expected | First decision | Reason codes | Decision | Field errors |
|---|---|---|---|---|---|---|
| 01_clean_po.pdf |  | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| 02_price_variance.pdf |  | PO_DISCREPANCY | PO_DISCREPANCY | PRICE_VARIANCE | ✅ | — |
| 03_eu_over_balance.pdf |  | PO_DISCREPANCY | PO_DISCREPANCY | PO_BALANCE_EXCEEDED | ✅ | — |
| 04_closed_po.pdf |  | PO_DISCREPANCY | PO_DISCREPANCY | PO_BALANCE_EXCEEDED, PO_CLOSED | ✅ | — |
| 05_ambiguous_supplier.pdf |  | SUPPLIER_RESOLUTION | SUPPLIER_RESOLUTION | NONPO_APPROVAL_REQUIRED, SUPPLIER_AMBIGUOUS | ✅ | — |
| 06_non_po.pdf |  | NONPO_APPROVAL | NONPO_APPROVAL | NONPO_APPROVAL_REQUIRED | ✅ | — |
| 08_resent_invoice.pdf |  | DUPLICATE | DUPLICATE | DUPLICATE_INVOICE | ✅ | — |
| 09a_two_invoices_northwind.pdf |  | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| 09b_two_invoices_acme.pdf |  | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| 11_rounding_within_tolerance.pdf |  | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| 12_total_mismatch.pdf |  | NEEDS_CORRECTION | NEEDS_CORRECTION | TOTAL_MISMATCH | ✅ | — |
| 13_scanned_invoice.png |  | NEEDS_CORRECTION | NEEDS_CORRECTION | LOW_CONFIDENCE | ✅ | — |
| 14_downstream_timeout.pdf |  | AUTO_SUBMIT | AUTO_SUBMIT | — | ✅ | — |
| 15_inactive_supplier.pdf |  | SUPPLIER_ISSUE | SUPPLIER_ISSUE | NONPO_APPROVAL_REQUIRED, SUPPLIER_INACTIVE | ✅ | — |
| 16_legacy_duplicate.pdf |  | DUPLICATE | DUPLICATE | DUPLICATE_INVOICE | ✅ | — |
| 18_unseen_layout.pdf |  | NEEDS_CORRECTION | NEEDS_CORRECTION | DOC_TYPE_UNCERTAIN, ENTITY_UNRESOLVED, MISSING_FIELD, NONPO_APPROVAL_REQUIRED, NO_LINE_ITEMS | ✅ | invoice_number: got None, want 'AC-55120'; invoice_date: got None, want '2026-11-23'; po_number: got None, want 'PO-1001'; legal_entity: got None, want 'TG-US'; currency: got None, want 'USD'; subtotal: got None, want '400.00'; tax: got None, want '32.00'; total: got None, want '432.00'; line_count: got 0, want 1 |
| 10_statement_of_account.pdf |  | NOT_INVOICE | NOT_INVOICE | — | ✅ | — |

## Email-level handling

| Email | Expected | Actual |
|---|---|---|
| 07.json | duplicate_event_ignored | duplicate_event_ignored |
| 17.json | no_attachments_correspondence | no_attachments_correspondence |
