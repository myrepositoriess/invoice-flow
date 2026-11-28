"""Business-rule behaviour end to end, one scenario per test."""
from invoiceflow.models import Invoice


def route(app, case_id):
    return app.store.get_case(case_id)["route"], app.store.get_case(case_id)["state"]


def inv(app, case_id) -> Invoice:
    return Invoice(**app.store.get_case(case_id)["invoice"])


def test_clean_po_invoice_auto_submits_with_evidence(app, ingest):
    ingest("01.json")
    assert route(app, "C0001") == ("AUTO_SUBMIT", "SUBMITTED")
    i = inv(app, "C0001")
    assert i.val("total") == "4158.00" and i.fields["total"].evidence.snippet == "Total: 4,158.00"
    assert i.fields["supplier_id"].provenance == "enterprise"
    assert len(app.ent.p2p.all_invoices()) == 1


def test_price_variance_over_2_percent_needs_review(app, ingest):
    ingest("02.json")
    assert route(app, "C0001") == ("PO_DISCREPANCY", "AWAITING_REVIEW")
    pv = next(r for r in inv(app, "C0001").validation if r.code == "PRICE_VARIANCE")
    assert pv.details["lines"][0]["variance_pct"] == "3.00"


def test_eu_formats_and_balance(app, ingest):
    ingest("03.json")
    i = inv(app, "C0001")
    assert i.val("subtotal") == "12000.00" and i.val("invoice_date") == "2026-11-03"
    assert "PO_BALANCE_EXCEEDED" in i.route_reasons


def test_ambiguous_supplier_is_not_guessed(app, ingest):
    ingest("05.json")
    i = inv(app, "C0001")
    assert i.val("supplier_id") is None
    assert {c.supplier_id for c in i.supplier_candidates} == {"SUP-003", "SUP-004"}
    assert i.route == "SUPPLIER_RESOLUTION"


def test_rounding_within_tolerance_passes_but_is_visible(app, ingest):
    ingest("11.json")
    i = inv(app, "C0001")
    assert i.route == "AUTO_SUBMIT"
    assert any(r.code == "ROUNDING_DIFFERENCE" for r in i.validation)


def test_total_off_by_5_is_a_correction_not_an_approval(app, ingest):
    ingest("12.json")
    tm = next(r for r in inv(app, "C0001").validation if r.code == "TOTAL_MISMATCH")
    assert tm.outcome == "fail" and tm.overridable_by is None


def test_ocr_scan_never_auto_submits(app, ingest):
    ingest("13.json")
    i = inv(app, "C0001")
    assert i.source["text_method"] == "ocr"
    assert i.route == "NEEDS_CORRECTION" and "LOW_CONFIDENCE" in i.route_reasons


def test_unseen_layout_fails_safe(app, ingest):
    ingest("18.json")
    i = inv(app, "C0001")
    assert i.document_type == "uncertain"
    assert i.route == "NEEDS_CORRECTION" and app.ent.p2p.all_invoices() == []


def test_statement_is_not_an_invoice(app, ingest):
    ingest("10.json")
    assert route(app, "C0001") == ("NOT_INVOICE", "NOT_INVOICE")


def test_inactive_supplier_blocked(app, ingest):
    ingest("15.json")
    assert inv(app, "C0001").route == "SUPPLIER_ISSUE"


def test_legacy_registry_duplicate(app, ingest):
    ingest("16.json")
    assert route(app, "C0001") == ("DUPLICATE", "DUPLICATE")
    assert app.ent.p2p.all_invoices() == []
