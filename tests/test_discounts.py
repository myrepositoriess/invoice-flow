"""Early-payment discounts: what is on offer, claimed vs missed, the priority queue, Slack digests and the
pattern insights (Grok proposes, Invoice Flow verifies)."""
import json
import urllib.request
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from invoiceflow import config
from invoiceflow.api import create_api
from invoiceflow.app import build_app
from invoiceflow.discount_digest import DigestService
from invoiceflow.discount_insights import InsightEngine, build_rows, candidates, public, rules_insights
from invoiceflow.discounts import offer
from invoiceflow.models import Correction, Invoice
from invoiceflow.review import ReviewError
from tests.helpers import make_case

TODAY = "2026-12-01"          # a Tuesday


@pytest.fixture
def app(tmp_path):
    return build_app(var=tmp_path / "var", extractor="heuristic", reset=True, notifier="file")


def sync(app, today=TODAY):
    return app.discounts.sync(today)


def opp(app, cid):
    return app.discounts.row(cid)


# --------------------------------------------------------------------------- what is on offer
def test_a_2_10_net_30_invoice_gets_its_amounts_and_deadline(app):
    cid = make_case(app, total="432.00", invoice_date="2026-11-29")
    sync(app)
    o = opp(app, cid)
    assert (o["full_amount"], o["discounted_amount"], o["savings"]) == ("432.00", "423.36", "8.64")
    assert (o["deadline"], o["discount_pct"], o["discount_days"], o["net_days"]) == ("2026-12-09", "2", 10, 30)
    assert o["status"] == "OPEN" and o["supplier_name"] == "Acme Industrial Supplies Inc."


def test_the_real_tc40_invoice_flows_from_the_pipeline_into_an_opportunity(app):
    app.ingest(json.loads((config.ROOT / "sample_inv" / "inbox" / "44_TC-40.json").read_text()))
    app.run(ignore_schedule=True)
    sync(app)
    o = opp(app, "C0001")
    assert (o["full_amount"], o["discounted_amount"], o["savings"], o["deadline"]) == \
        ("432.00", "423.36", "8.64", "2026-12-09")
    assert o["case_state"] == "SUBMITTED"      # a submitted invoice that has not been paid: the discount is still open


@pytest.mark.parametrize("terms, total, saved", [
    ("1/10 Net 30", "12.50", "0.13"),            # 0.125 rounds half up
    ("2.5/10 Net 45", "333.33", "8.33"),
    ("3/15 NET 45", "1999.99", "60.00"),
    ("2% 10 days, Net 30", "100.05", "2.00"),
])
def test_savings_round_half_up_to_cents(app, terms, total, saved):
    cid = make_case(app, terms=terms, total=total)
    sync(app)
    o = opp(app, cid)
    assert o["savings"] == saved
    assert float(o["full_amount"]) - float(o["savings"]) == pytest.approx(float(o["discounted_amount"]))


def test_a_subtotal_basis_discounts_only_the_subtotal(app, monkeypatch):
    monkeypatch.setattr(config, "DISCOUNT_BASIS", "subtotal")
    cid = make_case(app, total="1080.00", subtotal="1000.00")
    sync(app)
    o = opp(app, cid)
    assert (o["savings"], o["discounted_amount"], o["full_amount"]) == ("20.00", "1060.00", "1080.00")


def test_invoices_without_a_usable_discount_are_not_tracked_and_say_why(app):
    plain = make_case(app, terms="Net 30")
    no_date = make_case(app, invoice_date=None)
    unclear = make_case(app, terms="2% discount, Net 30")
    out = sync(app)
    assert app.discounts.rows() == []
    reasons = {s["case_id"]: s["reason"] for s in out["skipped"]}
    assert plain not in reasons                               # nothing to report: it never offered a discount
    assert "invoice date" in reasons[no_date] and "percentage and days" in reasons[unclear]


def test_a_reviewer_striking_out_the_terms_voids_the_opportunity(app):
    cid = make_case(app)
    sync(app)
    case = app.store.get_case(cid)
    inv = Invoice(**case["invoice"])
    inv.f("early_payment_terms").correction = Correction(value="none", by="alice", role="ap_specialist",
                                                         reason="struck out on the paper copy")
    app.store.update_case(cid, invoice=inv.model_dump(mode="json"))
    sync(app)
    assert opp(app, cid)["status"] == "VOID"
    assert offer(inv)[0] is None


# --------------------------------------------------------------------------- the clock
def test_the_deadline_day_is_still_open_and_the_day_after_is_missed(app):
    cid = make_case(app, invoice_date="2026-11-21", terms="2/10 Net 30")      # deadline 2026-12-01
    sync(app, "2026-12-01")
    assert opp(app, cid)["status"] == "OPEN"
    q = app.discounts.queue("review", "2026-12-01")
    assert [(r["case_id"], r["days_left"], r["urgency"]) for r in q] == [(cid, 0, "EXPIRES_TODAY")]
    sync(app, "2026-12-02")
    o = opp(app, cid)
    assert (o["status"], o["missed_amount"], o["realized_savings"]) == ("MISSED", o["savings"], "0.00")
    assert app.discounts.queue("review", "2026-12-02") == []


def test_today_can_be_pinned_from_the_environment(app, monkeypatch):
    monkeypatch.setenv("INVOICEFLOW_TODAY", "2026-12-05")
    cid = make_case(app, invoice_date="2026-11-30")        # deadline 2026-12-10
    assert app.discounts.queue("review")[0]["days_left"] == 5


# --------------------------------------------------------------------------- the priority queue
def test_the_queue_is_prioritised_and_the_specialist_scope_is_awaiting_review_only(app):
    small_today = make_case(app, invoice_date="2026-11-21", total="500.00", invoice_number="A")
    big_today = make_case(app, invoice_date="2026-11-21", total="9000.00", invoice_number="B")
    soon = make_case(app, invoice_date="2026-11-24", total="50000.00", invoice_number="C")      # 3 days left
    later = make_case(app, invoice_date="2026-11-29", total="1000.00", invoice_number="D")      # 8 days left
    paid_wait = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", invoice_date="2026-11-27", invoice_number="E")
    review = app.discounts.queue("review", TODAY)
    assert [r["case_id"] for r in review] == [big_today, small_today, soon, later]     # today first, then biggest saving
    assert [r["position"] for r in review] == [1, 2, 3, 4]
    assert paid_wait not in [r["case_id"] for r in review]
    allq = app.discounts.queue("all", TODAY)
    assert {r["case_id"]: r["stage"] for r in allq}[paid_wait] == "Submitted, awaiting payment"


def test_a_rejected_case_leaves_the_queue_as_void(app):
    cid = make_case(app)
    sync(app)
    app.store.update_case(cid, state="REJECTED")
    assert app.discounts.queue("all", TODAY) == []
    assert opp(app, cid)["status"] == "VOID"


# --------------------------------------------------------------------------- claimed or missed
def test_paying_inside_the_window_claims_the_discount(app):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", total="432.00", invoice_date="2026-11-29")
    r = app.discounts.record_payment(cid, "2026-12-03", "alice", today_="2026-12-03")
    d = r["discount"]
    assert r["amount_paid"] == "423.36"                       # the discounted amount is the default inside the window
    assert (d["status"], d["realized_savings"], d["missed_amount"]) == ("CLAIMED", "8.64", "0.00")
    types = [e["type"] for e in app.store.events(cid)]
    assert types.count("discount.detected") == 1 and "discount.claimed" in types and "payment.recorded" in types


def test_paying_after_the_window_misses_it(app):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", total="432.00", invoice_date="2026-11-10")   # deadline 11-20
    r = app.discounts.record_payment(cid, "2026-11-28", "alice", today_="2026-12-01")
    assert r["amount_paid"] == "432.00"
    assert (r["discount"]["status"], r["discount"]["missed_amount"]) == ("MISSED", "8.64")


def test_paying_in_time_but_without_the_discount_is_still_missed(app):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", total="432.00", invoice_date="2026-11-29")
    r = app.discounts.record_payment(cid, "2026-11-30", "alice", "432.00", today_=TODAY)
    assert r["discount"]["status"] == "MISSED"


def test_a_partial_discount_counts_what_was_taken_and_what_was_left(app):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", total="1000.00", invoice_date="2026-11-29")   # saves 20.00
    d = app.discounts.record_payment(cid, "2026-11-30", "alice", "990.00", today_=TODAY)["discount"]
    assert (d["status"], d["realized_savings"], d["missed_amount"]) == ("CLAIMED", "10.00", "10.00")
    totals = app.discounts.summary(TODAY)["by_currency"]["USD"]
    assert (totals["claimed"], totals["missed"]) == ("10.00", "10.00")


def test_an_unpaid_invoice_is_missed_when_the_window_closes_and_a_backdated_payment_corrects_it(app):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", total="432.00", invoice_date="2026-11-10")   # deadline 11-20
    sync(app, "2026-12-01")
    assert opp(app, cid)["status"] == "MISSED" and opp(app, cid)["paid_date"] is None
    app.discounts.record_payment(cid, "2026-11-19", "bob", today_="2026-12-01")       # the payment run actually paid on time
    o = opp(app, cid)
    assert (o["status"], o["paid_date"]) == ("CLAIMED", "2026-11-19")
    assert [e["type"] for e in app.store.events(cid) if e["type"].startswith("discount.")] == \
        ["discount.detected", "discount.missed", "discount.claimed"]


@pytest.mark.parametrize("kwargs, user, msg", [
    ({"paid_date": "2026-11-30"}, "carol", "may not record payments"),
    ({"paid_date": "2026-11-30"}, "nobody", "unknown user"),
    ({"paid_date": "2026-12-09"}, "alice", "in the future"),
    ({"paid_date": "2026-11-20"}, "alice", "before the invoice date"),
    ({"paid_date": "30/11/2026"}, "alice", "YYYY-MM-DD"),
    ({"paid_date": "2026-11-30", "amount_paid": "0"}, "alice", "positive"),
    ({"paid_date": "2026-11-30", "amount_paid": "999.00"}, "alice", "more than the invoice total"),
])
def test_recording_a_payment_is_validated(app, kwargs, user, msg):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", total="432.00", invoice_date="2026-11-29")
    with pytest.raises(ReviewError, match=msg):
        app.discounts.record_payment(cid, user_id=user, today_=TODAY, **kwargs)


def test_only_submitted_invoices_can_be_paid_and_only_once(app):
    waiting = make_case(app)
    with pytest.raises(ReviewError, match="only invoices submitted"):
        app.discounts.record_payment(waiting, "2026-11-30", "alice", today_=TODAY)
    done = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT")
    app.discounts.record_payment(done, "2026-11-30", "alice", today_=TODAY)
    with pytest.raises(ReviewError, match="already has a payment"):
        app.discounts.record_payment(done, "2026-11-30", "bob", today_=TODAY)


def test_sync_is_idempotent_and_records_each_transition_once(app):
    cid = make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", invoice_date="2026-11-10")
    for _ in range(3):
        sync(app)
    assert [e["type"] for e in app.store.events(cid) if e["type"].startswith("discount.")] == \
        ["discount.detected", "discount.missed"]


# --------------------------------------------------------------------------- totals
def test_running_totals_are_per_currency_and_per_supplier(app):
    app.discounts.seed_history(today_=TODAY)
    s = app.discounts.summary(TODAY)
    assert set(s["by_currency"]) == {"USD", "EUR", "GBP"}
    usd = s["by_currency"]["USD"]
    assert usd["claimed_count"] + usd["missed_count"] > 0 and s["by_currency"]["EUR"]["missed"] == "468.89"
    worst = s["by_supplier"][0]
    assert worst["supplier_id"] == "SUP-002" and (worst["missed_count"], worst["opportunities"]) == (6, 7)
    # the weekly window counts a payment on the day it was made and an expiry on the day it expired
    week = app.discounts.period(date(2026, 11, 24), date(2026, 11, 30), TODAY)
    assert (week["USD"]["claimed_count"], week["USD"]["claimed"]) == (2, "334.10") and "EUR" not in week


def test_seeding_the_history_twice_adds_nothing(app):
    assert app.discounts.seed_history(today_=TODAY)["added"] == 35
    assert app.discounts.seed_history(today_=TODAY)["added"] == 0


# --------------------------------------------------------------------------- insights
class StubGrok:
    def __init__(self, insights=None, raw=None, error=None):
        self.insights, self.raw, self.error, self.calls = insights or [], raw, error, []

    def create(self, **body):
        self.calls.append(body)
        if self.error:
            raise self.error
        content = self.raw if self.raw is not None else json.dumps({"insights": self.insights})
        return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def pattern(**f):
    flt = {k: "" for k in ("supplier_id", "route", "legal_entity", "reason_code", "received_late")} | f
    return {"pattern_type": "repeated_supplier_miss", "title": "This supplier keeps missing discounts",
            "filter": flt, "narrative": "Most of its discounts expire before payment.",
            "recommended_action": "Move its invoices to the front of the queue.", "severity": "high"}


@pytest.fixture
def seeded(app, tmp_path):
    app.discounts.seed_history(today_=TODAY)
    app.discounts.sync(TODAY)
    return app


def engine(app, tmp_path, client=None, **kw):
    return InsightEngine(app.discounts, app.store, client=client, cache_dir=tmp_path / "cache", **kw)


def test_the_rules_find_the_planted_patterns_with_verified_numbers(seeded):
    rows = build_rows(seeded.discounts, date.fromisoformat(TODAY))
    found = {(c["pattern_type"], tuple(sorted(v for v in c["filter"].values() if v))): c["evidence"]
             for c in candidates(rows)}
    po = found[("review_bottleneck", ("PO_DISCREPANCY", "SUP-002"))]
    assert (po["matched"], po["missed_count"], po["claimed_count"]) == (7, 6, 1)
    assert po["missed"] == {"USD": "1542.94"} and po["median_days_in_review"] == 17
    late = found[("late_invoice_arrival", ("SUP-003", "yes"))]
    assert (late["matched"], late["missed_count"]) == (6, 4)
    assert ("entity_specific", ("TG-UK",)) in found
    assert all(e["miss_rate"] >= config.INSIGHT_MISS_RATE and e["matched"] >= config.INSIGHT_MIN_MATCHES
               for e in found.values())
    healthy = {tuple(sorted(v for v in c["filter"].values() if v)) for c in candidates(rows)}
    assert ("SUP-006",) not in healthy                          # always claimed: not a pattern


def test_what_is_sent_to_the_model_is_de_identified(seeded, tmp_path):
    stub = StubGrok([pattern(supplier_id="SUP-002")])
    engine(seeded, tmp_path, stub).generate(TODAY)
    sent = json.dumps(stub.calls[0]["messages"])
    for private in ("Northwind", "Acme", "H-0001", "invoice_number", "supplier_name", "received_at"):
        assert private not in sent
    assert "SUP-002" in sent and stub.calls[0]["response_format"]["json_schema"]["strict"] is True
    assert all(not k.startswith("_") for r in public(build_rows(seeded.discounts, date.fromisoformat(TODAY))) for k in r)


def test_a_model_pattern_is_kept_but_its_numbers_are_ours(seeded, tmp_path):
    rec = engine(seeded, tmp_path, StubGrok([pattern(supplier_id="SUP-002")])).generate(TODAY)
    assert rec["source"] == "llm" and len(rec["insights"]) == 1
    i = rec["insights"][0]
    assert i["source"] == "llm" and i["title"] == "This supplier keeps missing discounts"
    assert (i["evidence"]["matched"], i["evidence"]["missed_count"]) == (7, 6)         # recomputed, not claimed by the model
    assert i["evidence"]["missed"] == {"USD": "1542.94"}


@pytest.mark.parametrize("bad, why", [
    (pattern(supplier_id="SUP-999"), "not in the data"),                                 # a vendor that does not exist
    (pattern(supplier_id="SUP-006"), "not a pattern"),                                   # always claimed
    (pattern(legal_entity="TG-DE", route="PO_DISCREPANCY"), "not a pattern"),            # matches nothing
    (pattern(), "no filter"),
    ({**pattern(supplier_id="SUP-002"), "narrative": "They lose 86% of discounts."}, "figures"),
    ({**pattern(supplier_id="SUP-002"), "title": "Lost $1,542 at Northwind"}, "figures"),
    ({**pattern(supplier_id="SUP-002"), "recommended_action": " "}, "empty wording"),
])
def test_unverifiable_model_patterns_are_dropped_with_a_note(seeded, tmp_path, bad, why):
    rec = engine(seeded, tmp_path, StubGrok([bad])).generate(TODAY)
    assert rec["source"] == "rules"                                  # nothing survived: the rule-based patterns are reported
    assert any(why in n for n in rec["notes"]) and rec["insights"]
    assert all(i["source"] == "rules" for i in rec["insights"])


def test_duplicate_model_patterns_are_collapsed(seeded, tmp_path):
    rec = engine(seeded, tmp_path, StubGrok([pattern(supplier_id="SUP-002"), pattern(route="PO_DISCREPANCY")])).generate(TODAY)
    assert len(rec["insights"]) == 1 and any("duplicates" in n for n in rec["notes"])


@pytest.mark.parametrize("client", [
    StubGrok(raw="not json"), StubGrok(raw=json.dumps({"insights": [{"title": "x"}]})),
    StubGrok(raw=json.dumps({"insights": [{**pattern(supplier_id="SUP-002"), "severity": "urgent"}]})),
    StubGrok(error=RuntimeError("boom")),
])
def test_model_failures_fall_back_to_the_rules_and_never_raise(seeded, tmp_path, client):
    rec = engine(seeded, tmp_path, client).generate(TODAY)
    assert rec["source"] == "rules" and rec["insights"] and any("model unavailable" in n for n in rec["notes"])


def test_no_api_key_means_rule_based_insights(seeded, tmp_path, monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    rec = engine(seeded, tmp_path).generate(TODAY)
    assert rec["source"] == "rules" and "XAI_API_KEY" in rec["notes"][0]
    assert rec["insights"][0]["evidence"]["missed_count"] == 6


def test_responses_are_cached_and_replayed_without_the_client(seeded, tmp_path):
    first = StubGrok([pattern(supplier_id="SUP-002")])
    engine(seeded, tmp_path, first).generate(TODAY)
    again = StubGrok(error=RuntimeError("must not be called"))
    rec = engine(seeded, tmp_path, again).generate(TODAY, force=True)
    assert rec["source"] == "llm" and not again.calls
    replay = engine(seeded, tmp_path, replay_only=True).generate(TODAY, force=True)
    assert replay["source"] == "llm"


def test_insights_are_stored_once_per_week_and_regenerated_on_demand(seeded, tmp_path):
    stub = StubGrok([pattern(supplier_id="SUP-002")])
    e = engine(seeded, tmp_path, stub)
    a = e.generate(TODAY)
    assert e.generate("2026-12-03")["generated_at"] == a["generated_at"] and len(stub.calls) == 1     # same ISO week
    assert a["week_key"] == "2026-W49" and e.weeks() == ["2026-W49"]
    e.generate(TODAY, force=True)
    assert e.get("2026-W49")["insights"][0]["title"] == "This supplier keeps missing discounts"


def test_a_quiet_history_reports_no_patterns(app, tmp_path):
    assert engine(app, tmp_path, StubGrok()).generate(TODAY)["insights"] == []
    assert rules_insights([]) == []


# --------------------------------------------------------------------------- Slack digests
def digest(app):
    return DigestService(app.discounts, InsightEngine(app.discounts, app.store, use_llm=False), app.store)


def test_the_daily_digest_lists_amounts_expiring_today_first_and_deep_links(app, monkeypatch):
    monkeypatch.setattr(config, "UI_BASE_URL", "https://flow.example.com")
    later = make_case(app, invoice_date="2026-11-29", total="1000.00", invoice_number="LATER-1")
    today = make_case(app, invoice_date="2026-11-21", total="432.00", invoice_number="TODAY-1")
    make_case(app, state="SUBMITTED", route="AUTO_SUBMIT", invoice_number="SUBMITTED-1")     # not awaiting review: not in it
    d = digest(app).build_daily(date.fromisoformat(TODAY))
    text = d["digest_text"]
    assert d["count"] == 2 and d["expiring_today"] == 1 and "SUBMITTED-1" not in text
    assert text.index("TODAY-1") < text.index("LATER-1") and text.index("Expiring today") < text.index("Coming up")
    assert "full $432.00, pay $423.36, save *$8.64*" in text and "full $1,000.00, pay $980.00, save *$20.00*" in text
    assert d["links"]["start"] == f"https://flow.example.com/ui/#case-{today}?queue=early&focus=today"
    assert f"https://flow.example.com/ui/#case-{later}?queue=early|" in text
    buttons = [b for blk in d["slack_blocks"] if blk["type"] == "actions" for b in blk["elements"]]
    assert [b["url"] for b in buttons] == [d["links"]["start"], "https://flow.example.com/ui/#early-payment?scope=review"]
    assert [i["case_id"] for i in d["items"]] == [today, later]


def test_the_daily_digest_is_silent_when_nothing_awaits_review_and_fires_once_per_day(app):
    svc = digest(app)
    assert svc.daily(TODAY) == {"kind": "daily", "period": TODAY, "status": "nothing_to_report"}
    make_case(app)                       # arrives later the same day: that day's digest has already been decided
    assert svc.daily(TODAY)["status"] == "already_handled"
    assert svc.daily(TODAY, force=True)["status"] == "emitted"
    assert svc.daily("2026-12-02")["status"] == "emitted"
    assert svc.daily("2026-12-02")["status"] == "already_handled"
    assert len([e for e in app.store.events() if e["type"] == "discount.digest.due"]) == 2


def test_digests_go_to_the_right_channels_through_the_outbox_exactly_once(app):
    app.digests = digest(app)
    make_case(app)
    app.discounts.seed_history(today_=TODAY)
    assert app.digests.daily(TODAY)["status"] == "emitted" and app.digests.weekly(TODAY)["status"] == "emitted"
    app.notifications.drain()
    app.notifications.drain()
    sent = {n["kind"]: n for n in app.notifications.list("sent")}
    daily, weekly = sent["discount_daily_digest"], sent["discount_weekly_report"]
    assert (daily["channel"], daily["body"]["required_role"]) == ("#ap-discounts", "ap_specialist")
    assert (weekly["channel"], weekly["body"]["required_role"]) == ("#ap-managers", "ap_manager")
    assert len([n for n in app.notifications.list() if n["kind"].startswith("discount_")]) == 2   # exactly once


def test_the_weekly_report_has_totals_vendors_and_patterns(app):
    app.discounts.seed_history(today_=TODAY)
    d = digest(app).build_weekly(date.fromisoformat(TODAY))
    text = d["digest_text"]
    assert d["window"] == {"start": "2026-11-24", "end": "2026-11-30"} and d["period"] == "2026-W49"
    assert "*This week:* claimed *$334.10* · missed *$0.00*" in text
    assert "Running total" in text and "capture rate" in text
    assert "Northwind Cloud Services LLC — 6 of 7 missed ($1,542.94)" in text
    assert "Patterns (rule-based" in text and "PO discrepancy" in text
    assert d["links"]["insights"].endswith("#early-payment?tab=insights&week=2026-W49")
    assert [i["pattern_type"] for i in d["insights"]][0] == "review_bottleneck"


def test_the_weekly_report_with_grok_says_so_and_a_quiet_week_still_reports(app, tmp_path):
    app.discounts.seed_history(today_=TODAY)
    ins = InsightEngine(app.discounts, app.store, client=StubGrok([pattern(supplier_id="SUP-002")]), cache_dir=tmp_path / "c")
    text = DigestService(app.discounts, ins, app.store).build_weekly(date.fromisoformat(TODAY))["digest_text"]
    assert "Patterns (Grok, figures verified by Invoice Flow)" in text
    empty = build_app(var=tmp_path / "empty", extractor="heuristic", reset=True, notifier="file")
    quiet = digest(empty).build_weekly(date.fromisoformat(TODAY))["digest_text"]
    assert "claimed *$0.00* · missed *$0.00*" in quiet and "none found" in quiet


def test_the_slack_webhook_posts_the_blocks_with_link_buttons(app, monkeypatch):
    posted = []

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: posted.append(
        (req.full_url, json.loads(req.data))) or Resp())
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/default")
    monkeypatch.setenv("SLACK_WEBHOOK_URL_AP_DISCOUNTS", "https://hooks.slack.test/discounts")
    from invoiceflow.notify import NotificationDispatcher, SlackWebhookNotifier
    app.notifications = NotificationDispatcher(app.store, SlackWebhookNotifier())
    app.digests = digest(app)
    make_case(app)
    app.digests.daily(TODAY)
    app.notifications.drain()
    url, body = next(p for p in posted if p[0].endswith("/discounts"))
    assert url == "https://hooks.slack.test/discounts"
    kinds = [b["type"] for b in body["blocks"]]
    assert kinds[0] == "section" and "actions" in kinds and kinds[-1] == "context"
    assert any(e.get("url") for b in body["blocks"] if b["type"] == "actions" for e in b["elements"])


def test_a_slack_outage_does_not_lose_or_duplicate_the_digest(app, monkeypatch):
    calls = []

    def down(req, timeout=None):
        calls.append(1)
        raise urllib.error.URLError("unreachable")

    monkeypatch.setattr(urllib.request, "urlopen", down)
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    from invoiceflow.notify import NotificationDispatcher, SlackWebhookNotifier
    app.notifications = NotificationDispatcher(app.store, SlackWebhookNotifier())
    app.digests = digest(app)
    make_case(app)
    assert app.digests.daily(TODAY)["status"] == "emitted"           # the scheduler itself never fails
    assert app.notifications.drain()["failed"] >= 1
    assert app.digests.daily(TODAY)["status"] == "already_handled"   # a retry of the delivery, not a second digest
    mine = [n for n in app.notifications.list() if n["kind"] == "discount_daily_digest"]
    assert len(mine) == 1 and mine[0]["status"] != "sent"


def test_the_scheduler_tick_sends_what_is_due_once(app):
    svc = digest(app)
    make_case(app)
    app.discounts.seed_history(today_="2026-11-30")
    assert svc.run_due(datetime(2026, 12, 1, 7, 59)) == []                                      # before the morning hour
    out = svc.run_due(datetime(2026, 12, 1, 8, 5))                                              # Tuesday: daily only
    assert [(o["kind"], o["status"]) for o in out] == [("daily", "emitted")]
    assert [o["status"] for o in svc.run_due(datetime(2026, 12, 1, 9, 0))] == ["already_handled"]
    monday = svc.run_due(datetime(2026, 11, 30, 8, 0))                                          # Monday: daily and weekly
    assert [(o["kind"], o["status"]) for o in monday] == [("daily", "emitted"), ("weekly", "emitted")]


# --------------------------------------------------------------------------- HTTP API
@pytest.fixture
def client(tmp_path):
    a = build_app(var=tmp_path / "var", extractor="heuristic", reset=True, notifier="file")
    a.insights = InsightEngine(a.discounts, a.store, use_llm=False)
    a.digests = DigestService(a.discounts, a.insights, a.store)
    c = TestClient(create_api(a))
    c.app_obj = a
    return c


def H(user):
    return {"X-User": user}


def test_queue_and_summary_endpoints(client):
    a = client.app_obj
    today_case = make_case(a, invoice_date="2026-11-21", total="432.00")
    make_case(a, invoice_date="2026-11-29", total="1000.00")
    q = client.get("/discounts/queue", params={"today": TODAY}).json()
    assert [i["case_id"] for i in q["items"]][0] == today_case and q["count"] == 2
    assert q["items"][0]["urgency"] == "EXPIRES_TODAY" and q["totals"]["USD"]["open_savings"] == "28.64"
    assert client.get("/discounts/queue", params={"scope": "nope"}).status_code == 400
    assert client.get("/discounts/queue", params={"today": "tomorrow"}).status_code == 400
    assert client.get(f"/cases/{today_case}/discount", params={"today": TODAY}).json()["days_left"] == 0
    assert client.get("/cases/C9999/discount").status_code == 404
    assert client.post("/discounts/seed-history", params={"today": TODAY}).json() == {"added": 35}
    s = client.get("/discounts/summary", params={"today": TODAY}).json()
    assert s["by_supplier"][0]["supplier_id"] == "SUP-002"
    assert client.get("/discounts/opportunities", params={"status": "missed", "today": TODAY}).json()


def test_payment_endpoint_enforces_roles_and_state(client):
    a = client.app_obj
    cid = make_case(a, state="SUBMITTED", route="AUTO_SUBMIT", total="432.00", invoice_date="2026-11-29")
    body = {"paid_date": "2026-11-30", "today": TODAY}
    assert client.post(f"/cases/{cid}/payment", json=body).status_code == 422                         # no X-User
    assert client.post(f"/cases/{cid}/payment", json=body, headers=H("carol")).status_code == 409     # viewer
    r = client.post(f"/cases/{cid}/payment", json=body, headers=H("alice"))
    assert r.status_code == 200 and r.json()["discount"]["status"] == "CLAIMED"
    assert client.post(f"/cases/{cid}/payment", json=body, headers=H("alice")).status_code == 409     # already paid
    waiting = make_case(a)
    assert client.post(f"/cases/{waiting}/payment", json=body, headers=H("alice")).status_code == 409


def test_manager_only_controls(client):
    a = client.app_obj
    make_case(a)
    client.post("/discounts/seed-history", params={"today": TODAY})
    for path, body in (("/discounts/insights/refresh", {"today": TODAY}),
                       ("/discounts/digests/run", {"kind": "daily", "today": TODAY})):
        assert client.post(path, json=body, headers=H("alice")).status_code == 403
        assert client.post(path, json=body, headers=H("carol")).status_code == 403
    assert client.get("/discounts/insights", params={"today": TODAY}).json()["insights"] is None     # not generated yet
    r = client.post("/discounts/insights/refresh", json={"today": TODAY}, headers=H("bob")).json()
    assert r["week_key"] == "2026-W49" and r["insights"]
    got = client.get("/discounts/insights", params={"today": TODAY}).json()
    assert got["available_weeks"] == ["2026-W49"] and got["insights"][0]["evidence"]["missed_count"] >= 2
    run = client.post("/discounts/digests/run", json={"kind": "daily", "today": TODAY}, headers=H("bob")).json()
    assert run["status"] == "emitted" and run["delivery"]["sent"] >= 1
    again = client.post("/discounts/digests/run", json={"kind": "daily", "today": TODAY}, headers=H("bob")).json()
    assert again["status"] == "already_handled"
    assert client.post("/discounts/digests/run", json={"kind": "hourly"}, headers=H("bob")).status_code == 400


def test_digest_preview_and_the_early_payment_tab_are_served(client):
    make_case(client.app_obj)
    p = client.get("/discounts/digests/preview", params={"kind": "daily", "today": TODAY}).json()
    assert p["digest"] == "daily" and "Start priority queue" in p["digest_text"]
    assert client.get("/discounts/digests/preview", params={"kind": "daily", "today": "2026-12-30"}).json()["empty"]
    js = client.get("/ui/app.js").text
    assert "early-payment" in js and "Priority queue" in js and "disc-pay" in js
