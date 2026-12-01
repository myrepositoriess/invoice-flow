"""Duplicates, retries, lost responses and resume semantics."""
import pytest

from invoiceflow.enterprise import P2PTimeout
from invoiceflow.submission import build_payload, idempotency_key
from invoiceflow.models import Invoice
from invoiceflow.review import ReviewError


def p2p_count(app, inv_no):
    return sum(1 for i in app.ent.p2p.all_invoices() if i["invoice_number_normalized"] == inv_no)


def test_duplicate_email_delivery_is_ignored(app, ingest):
    r = ingest("01.json", "07.json")
    assert r[1]["status"] == "duplicate_event_ignored"
    assert len(app.store.list_cases()) == 1


def test_same_file_in_new_email_links_to_existing_case(app):
    from tests.conftest import inbox
    e = inbox("01.json")
    app.ingest(e)
    e2 = dict(e, message_id="<forwarded@techglobal.example>")
    r = app.ingest(e2)
    assert r["cases"] == [] and len(app.store.list_cases()) == 1


def test_resent_invoice_different_bytes_is_business_duplicate(app, ingest):
    ingest("01.json", "08.json")
    assert app.store.get_case("C0002")["state"] == "DUPLICATE"
    assert p2p_count(app, "INV20261001") == 1


def lost_reply(app, ingest):
    app.ent.p2p.inject_fault("drop_response", "NW88400")
    ingest("14.json")


def test_lost_response_becomes_p2p_error_without_automatic_reconcile(app, ingest):
    lost_reply(app, ingest)
    assert app.store.get_case("C0001")["state"] == "P2P_ERROR"
    assert p2p_count(app, "NW88400") == 1                     # P2P did accept it
    assert app.run(ignore_schedule=True) == 0                  # nothing is scheduled: a person decides
    assert app.store.get_case("C0001")["state"] == "P2P_ERROR"
    assert p2p_count(app, "NW88400") == 1


def test_only_ap_manager_may_retry_a_p2p_error(app, ingest):
    lost_reply(app, ingest)
    for user in ("alice", "carol"):                            # specialist and viewer
        with pytest.raises(ReviewError, match="ap_manager"):
            app.review.retry_submission("C0001", user, "try again")
    with pytest.raises(ReviewError, match="reason"):
        app.review.retry_submission("C0001", "bob", "  ")
    assert app.store.get_case("C0001")["state"] == "P2P_ERROR"
    assert not any(e["type"] == "review.submission_retried" for e in app.store.events("C0001"))


def test_manager_retry_links_the_existing_p2p_record(app, ingest):
    lost_reply(app, ingest)
    app.review.retry_submission("C0001", "bob", "reply was lost; checking P2P")
    app.run()
    case = app.store.get_case("C0001")
    assert case["state"] == "SUBMITTED"
    assert p2p_count(app, "NW88400") == 1                     # linked, not created again
    assert case["invoice"]["source"]["p2p_ref"] == app.ent.p2p.all_invoices()[0]["p2p_id"]
    ev = next(e for e in app.store.events("C0001") if e["type"] == "review.submission_retried")
    assert (ev["actor"], ev["actor_type"], ev["payload"]["reason"]) == ("bob", "human", "reply was lost; checking P2P")


def test_second_lost_reply_returns_to_p2p_error(app, ingest):
    lost_reply(app, ingest)
    app.ent.p2p.conn.execute("DELETE FROM p2p_invoices")       # P2P discarded it: the retry's lookup finds nothing
    app.ent.p2p.inject_fault("drop_response", "NW88400")       # ... and the re-create loses its reply as well
    app.review.retry_submission("C0001", "bob", "first retry")
    app.run()
    assert app.store.get_case("C0001")["state"] == "P2P_ERROR"
    assert p2p_count(app, "NW88400") == 1
    app.review.retry_submission("C0001", "bob", "second retry")  # now the lookup finds the record
    app.run()
    assert app.store.get_case("C0001")["state"] == "SUBMITTED"
    assert p2p_count(app, "NW88400") == 1


def test_retry_is_refused_unless_case_is_in_p2p_error(app, ingest):
    ingest("01.json")
    assert app.store.get_case("C0001")["state"] == "SUBMITTED"
    with pytest.raises(ReviewError, match="not in P2P error"):
        app.review.retry_submission("C0001", "bob", "no need")


def test_blind_retry_would_have_duplicated(app, ingest):
    """Counterfactual: the mock P2P is not idempotent, so safety must come from Invoice Flow."""
    app.ent.p2p.inject_fault("drop_response", "NW88400")
    ingest("14.json")
    payload = build_payload(Invoice(**app.store.get_case("C0001")["invoice"]))
    app.ent.p2p.create_invoice(payload, idempotency_key="blind-retry")
    assert p2p_count(app, "NW88400") == 2


def test_unavailable_p2p_is_retried_with_backoff(app, ingest):
    app.ent.p2p.inject_fault("unavailable", "NW88400")
    ingest("14.json")
    case = app.store.get_case("C0001")
    assert case["next_step"] == "submit"                     # earlier steps done and kept
    assert any(e["type"] == "job.retry_scheduled" for e in app.store.events("C0001"))
    app.run(ignore_schedule=True)
    assert app.store.get_case("C0001")["state"] == "SUBMITTED"
    assert p2p_count(app, "NW88400") == 1
    extracts = [r for r in app.store.step_runs("C0001") if r["step"] == "extract"]
    assert len(extracts) == 1                                  # retry did not redo extraction


def test_correction_resumes_at_validate_and_reuses_extraction(app, ingest):
    ingest("12.json")
    app.review.correct_field("C0001", "total", "2500.00", "alice", "supplier confirmed")
    app.run()
    runs = app.store.step_runs("C0001")
    assert [r["step"] for r in runs if r["generation"] == 2] == ["validate", "decide", "submit"]
    assert app.store.get_case("C0001")["state"] == "SUBMITTED"
    assert app.store.get_case("C0001")["route"] == "SUBMIT_AFTER_REVIEW"   # never counted as STP


def test_supplier_resolution_resumes_at_enrich(app, ingest):
    ingest("05.json")
    app.review.resolve_supplier("C0001", "SUP-004", "alice", "UK freight forwarder")
    app.run()
    gen2 = [r["step"] for r in app.store.step_runs("C0001") if r["generation"] == 2]
    assert gen2[0] == "enrich" and "extract" not in gen2
    assert app.store.get_case("C0001")["route"] == "NONPO_APPROVAL"


def test_registry_claim_is_exclusive(app):
    ok1 = app.ent.registry.claim("SUP-001", "TG-US", "X1", "C0001", "2026-01-01", "1.00")
    ok2 = app.ent.registry.claim("SUP-001", "TG-US", "X1", "C0002", "2026-01-01", "1.00")
    again = app.ent.registry.claim("SUP-001", "TG-US", "X1", "C0001", "2026-01-01", "1.00")
    assert ok1.ok and not ok2.ok and again.ok
