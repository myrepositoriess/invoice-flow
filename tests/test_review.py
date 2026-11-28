"""Authorisation and audit for human actions."""
import pytest

from invoiceflow.review import ReviewError


def test_viewer_and_unknown_identities_cannot_act(app, ingest):
    ingest("02.json")
    with pytest.raises(ReviewError):
        app.review.approve("C0001", "PRICE_VARIANCE", "carol", "x")
    with pytest.raises(ReviewError, match="unknown user"):
        app.review.approve("C0001", "PRICE_VARIANCE", "invoice-flow-ai", "model is confident")


def test_non_po_needs_manager(app, ingest):
    ingest("06.json")
    with pytest.raises(ReviewError, match="requires role ap_manager"):
        app.review.approve("C0001", "NONPO_APPROVAL_REQUIRED", "alice", "ok")
    app.review.approve("C0001", "NONPO_APPROVAL_REQUIRED", "bob", "office supplies budget")
    app.run()
    case = app.store.get_case("C0001")
    assert case["state"] == "SUBMITTED"
    appr = [e for e in app.store.events("C0001") if e["type"] == "review.exception_approved"][0]
    assert appr["actor"] == "bob" and appr["actor_type"] == "human" and appr["payload"]["reason"]


def test_corrections_are_validated(app, ingest):
    ingest("12.json")
    with pytest.raises(ReviewError):
        app.review.correct_field("C0001", "invoice_date", "31/31/2026", "alice", "typo")
    with pytest.raises(ReviewError):
        app.review.correct_field("C0001", "total", "", "alice", "blank it")
    with pytest.raises(ReviewError, match="reason"):
        app.review.correct_field("C0001", "total", "2500.00", "alice", "")


def test_correction_keeps_every_layer(app, ingest):
    ingest("12.json")
    app.review.correct_field("C0001", "total", "2500.00", "alice", "supplier confirmed")
    app.run()
    t = app.trace("C0001", "total")
    assert t["1_document"]["raw_text"] == "$2,505.00"
    assert t["3_normalized"]["value"] == "2505.00"
    assert t["5_human"]["by"] == "alice" and t["final_value"] == "2500.00"
    assert t["submitted_as"].startswith("P2P-")


def test_cannot_act_on_case_not_awaiting_review(app, ingest):
    ingest("01.json")
    with pytest.raises(ReviewError, match="not awaiting review"):
        app.review.approve("C0001", "PRICE_VARIANCE", "bob", "x")
