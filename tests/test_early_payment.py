"""Early-payment discount terms ("2/10 Net 30"): captured as their own field, flagged, passed to P2P, never
applied to the total, and never completed with a guess."""
import json
from pathlib import Path

import pytest

from invoiceflow.models import Correction, Invoice, RuleResult
from invoiceflow.normalize import early_payment, find_early_payment, normalize, normalize_terms, parse_early_value
from invoiceflow.review import ReviewError, ReviewService
from invoiceflow.rules.builtin import early_payment_terms
from invoiceflow.rules.engine import Ctx, approval_basis

ROOT = Path(__file__).resolve().parent.parent


def terms_invoice(raw: str, invoice_date: str | None = "2026-11-29") -> Invoice:
    inv = Invoice(case_id="T")
    inv.f("payment_terms").raw = raw
    inv.f("payment_terms").confidence = 0.95
    if invoice_date:
        inv.f("invoice_date").raw = invoice_date
    normalize(inv)
    return inv


def rule_results(inv: Invoice) -> list[RuleResult]:
    return early_payment_terms(Ctx(inv, None, "T"))


READABLE = [
    ("2/10 Net 30", "2/10", "NET30"),
    ("2/10, n/30", "2/10", "NET30"),
    ("2 / 10 Net 30 days", "2/10", "NET30"),
    ("2%/10 net 30", "2/10", "NET30"),
    ("2% 10 days, Net 30", "2/10", "NET30"),       # used to read as NET10: "10 days" matched before "Net 30"
    ("2% 10 Net 30", "2/10", "NET30"),
    ("2.5/10 Net 45", "2.5/10", "NET45"),
    ("1,5% 10 days net 30", "1.5/10", "NET30"),
    ("2% discount if paid within 10 days, otherwise Net 30", "2/10", "NET30"),
    ("3/15 NET 45", "3/15", "NET45"),
]


@pytest.mark.parametrize("raw, early, net", READABLE)
def test_percentage_and_days_are_read_and_net_terms_survive(raw, early, net):
    inv = terms_invoice(raw)
    assert inv.fields["early_payment_terms"].normalized == early
    assert inv.fields["payment_terms"].normalized == net
    assert inv.fields["payment_terms"].raw == raw                      # the printed text is never replaced


def test_early_terms_keep_the_printed_text_and_line_as_evidence():
    inv = Invoice(case_id="T")
    terms = inv.f("payment_terms")
    terms.raw, terms.confidence, terms.extractor = "2/10 Net 30", 0.95, "heuristic@1.3.0"
    normalize(inv)
    ep = inv.fields["early_payment_terms"]
    assert ep.raw == ep.extracted == "2/10" and ep.extractor == "heuristic@1.3.0"
    assert ep.confidence == 0.95 and "2% off if paid within 10 days" in ep.normalization_note


@pytest.mark.parametrize("raw", ["Net 30", "Net 30/60", "Net 30, 1.5% late fee", "Net 30, 1.5% per month interest"])
def test_look_alikes_are_not_discounts(raw):
    inv = terms_invoice(raw)
    assert "early_payment_terms" not in inv.fields
    assert early_payment(inv) is None and rule_results(inv) == []
    assert inv.fields["payment_terms"].normalized == "NET30"


@pytest.mark.parametrize("raw", ["2% Net 30", "Net 30, 2% discount", "Net 30 - 2%"])
def test_a_discount_without_days_is_flagged_not_completed(raw):
    inv = terms_invoice(raw)
    ep = inv.fields["early_payment_terms"]
    assert ep.raw == raw and ep.normalized is None and ep.confidence <= 0.3
    assert early_payment(inv) is None
    (res,) = rule_results(inv)
    assert res.code == "EARLY_PAYMENT_UNCLEAR" and res.outcome == "info"


def test_n_slash_30_and_values_outside_a_sane_range():
    assert normalize_terms("n/30")[0] == "NET30"
    assert find_early_payment("2/400 Net 30") is None and find_early_payment("0/10 Net 30") is None
    assert find_early_payment("100/10 Net 30") is None
    assert find_early_payment("03/04/2026") is None                    # a date is not a discount


def test_facts_for_the_rule_and_the_payload():
    inv = terms_invoice("2/10 Net 30")
    assert early_payment(inv) == {"discount_pct": "2", "discount_days": 10, "net_days": 30,
                                  "discount_deadline": "2026-12-09", "counted_from": "invoice_date"}
    assert early_payment(terms_invoice("2.5/10 Net 30", invoice_date=None))["discount_deadline"] is None
    (res,) = rule_results(inv)
    assert res.code == "EARLY_PAYMENT_DISCOUNT" and res.outcome == "info"
    assert res.details["discount_deadline"] == "2026-12-09" and "full amount" in res.message


def test_a_reviewers_none_means_no_early_payment_terms():
    inv = terms_invoice("2/10 Net 30")
    inv.f("early_payment_terms").correction = Correction(value="none", by="alice", role="ap_specialist",
                                                         reason="discount was struck out on the paper copy")
    assert early_payment(inv) is None and rule_results(inv) == []
    assert parse_early_value("none") is None and parse_early_value("") is None and parse_early_value(None) is None


def test_corrections_are_validated_like_every_other_field():
    check = ReviewService._validate_value
    assert check("early_payment_terms", "2/10") == "2/10"
    assert check("early_payment_terms", "2% 10 days") == "2/10"
    assert check("early_payment_terms", "None") == "none"
    for bad in ("banana", "2%", "2/400"):
        with pytest.raises(ReviewError, match="percentage and days"):
            check("early_payment_terms", bad)
    with pytest.raises(ReviewError, match="empty"):
        check("early_payment_terms", "")


def test_approval_fingerprint_only_changes_when_early_terms_are_present():
    res = RuleResult(rule_id="R", rule_version="1", outcome="review", code="X", message="m")
    plain = terms_invoice("Net 30")                                  # no early-payment field at all
    unreadable = terms_invoice("2% Net 30")                          # field exists but has no value
    assert "early_payment_terms" not in plain.fields and unreadable.fields["early_payment_terms"].final is None
    assert approval_basis(plain, res) == approval_basis(unreadable, res)   # old approvals keep their fingerprint
    with_terms = terms_invoice("2/10 Net 30")
    other_terms = terms_invoice("2/15 Net 30")
    assert len({approval_basis(plain, res), approval_basis(with_terms, res), approval_basis(other_terms, res)}) == 3


def test_tc40_is_flagged_passed_to_p2p_and_total_is_not_discounted(app):
    app.ingest(json.loads((ROOT / "sample_inv" / "inbox" / "44_TC-40.json").read_text()))
    app.run()
    case = app.store.get_case("C0001")
    inv = Invoice(**case["invoice"])
    assert case["state"] == "SUBMITTED" and inv.route == "AUTO_SUBMIT"      # a flag, not a hold
    ep = inv.fields["early_payment_terms"]
    assert ep.normalized == "2/10" and ep.evidence.snippet == "Terms: 2/10 Net 30"
    assert inv.fields["payment_terms"].raw == "2/10 Net 30" and inv.val("payment_terms") == "NET30"
    flag = next(r for r in inv.validation if r.code == "EARLY_PAYMENT_DISCOUNT")
    assert flag.outcome == "info" and flag.rule_id == "SUP-005"
    assert flag.details["discount_deadline"] == "2026-12-09"
    assert inv.val("total") == "432.00" and not any(r.code == "TOTAL_MISMATCH" for r in inv.validation)
    row = app.ent.conn.execute("SELECT payload_json FROM p2p_invoices").fetchone()
    payload = json.loads(row["payload_json"])
    assert payload["early_payment"] == {"discount_pct": "2", "discount_days": 10, "net_days": 30,
                                        "discount_deadline": "2026-12-09", "counted_from": "invoice_date"}
    assert payload["total"] == "432.00" and payload["discount"] is None


def test_reviewer_can_set_and_clear_early_terms_with_full_lineage(app, ingest):
    ingest("02.json")                                                 # awaiting review (price variance)
    app.review.correct_field("C0001", "early_payment_terms", "2% 10 days", "alice", "terms confirmed with supplier")
    app.run()
    inv = Invoice(**app.store.get_case("C0001")["invoice"])
    assert any(r.code == "EARLY_PAYMENT_DISCOUNT" for r in inv.validation)
    t = app.trace("C0001", "early_payment_terms")
    assert t["final_value"] == "2/10" and t["5_human"]["by"] == "alice" and t["3_normalized"]["value"] is None
    assert "SUP-005@1.0.0" in {r["rule"] for r in t["related_rule_results"]}

    app.review.correct_field("C0001", "early_payment_terms", "none", "alice", "struck out on the paper copy")
    app.run()
    inv = Invoice(**app.store.get_case("C0001")["invoice"])
    assert not any(r.code == "EARLY_PAYMENT_DISCOUNT" for r in inv.validation)
    assert inv.val("early_payment_terms") == "none"
