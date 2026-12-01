"""Anomaly notifications: event-log subscriber -> notifications outbox -> notifier."""
from invoiceflow.notify import NotificationDispatcher


class Recorder:
    name = "recorder"

    def __init__(self, fail_times: int = 0):
        self.sent, self.fail_times = [], fail_times

    def send(self, n):
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("Slack HTTP 503")
        self.sent.append(n)


def use(app, notifier):
    app.notifications = NotificationDispatcher(app.store, notifier)
    return notifier


def test_price_variance_alerts_purchasing_without_amounts(app, ingest):
    rec = use(app, Recorder())
    ingest("02.json")
    alerts = [n for n in rec.sent if n["kind"] == "review_required"]
    assert len(alerts) == 1
    n = alerts[0]
    assert n["channel"] == "#ap-purchasing"
    assert n["body"]["route"] == "PO_DISCREPANCY"
    assert "PRICE_VARIANCE" in n["body"]["reasons"]
    assert n["body"]["supplier_id"] and n["body"]["legal_entity"]   # identifiers, from enrichment
    assert not {"total", "subtotal", "lines", "bank_account"} & set(n["body"])


def test_clean_invoice_and_duplicate_email_are_silent(app, ingest):
    rec = use(app, Recorder())
    ingest("01.json")
    ingest("01.json")          # same message id again: absorbed by intake dedupe, not an anomaly
    assert rec.sent == []


def test_each_event_notifies_exactly_once(app, ingest):
    rec = use(app, Recorder())
    ingest("02.json", "05.json")
    first = len(rec.sent)
    assert first >= 2
    app.run(); app.notifications.drain()
    assert len(rec.sent) == first


def test_lost_response_alerts_managers_then_reports_the_manager_retry(app, ingest):
    rec = use(app, Recorder())
    app.ent.p2p.inject_fault("drop_response", "NW88400")
    ingest("14.json")
    assert [n["kind"] for n in rec.sent] == ["p2p_error"]
    n = rec.sent[0]
    assert (n["severity"], n["channel"]) == ("high", "#ap-approvers")
    assert n["title"] == "P2P did not confirm the invoice; AP Manager retry needed"
    assert n["body"]["required_role"] == "ap_manager" and n["body"]["state"] == "P2P_ERROR"
    assert not {"total", "subtotal", "lines", "bank_account"} & set(n["body"])
    app.run(ignore_schedule=True)
    assert [n["kind"] for n in rec.sent] == ["p2p_error"]       # nothing automatic follows
    app.review.retry_submission("C0001", "bob", "reply was lost")
    app.run(); app.notifications.drain()
    assert [n["kind"] for n in rec.sent] == ["p2p_error", "reconciled_ok"]


def test_slack_outage_never_breaks_processing_and_is_retried(app, ingest):
    use(app, Recorder(fail_times=1))
    ingest("02.json")
    assert app.store.get_case("C0001")["state"] == "AWAITING_REVIEW"   # workflow unaffected
    assert [r["status"] for r in app.notifications.list()] == ["failed"]
    assert app.notifications.drain()["sent"] == 1
    assert [r["status"] for r in app.notifications.list()] == ["sent"]


def test_review_resume_that_stays_blocked_alerts_again(app, ingest):
    rec = use(app, Recorder())
    ingest("05.json")          # ambiguous supplier
    assert rec.sent[-1]["body"]["route"] == "SUPPLIER_RESOLUTION"
    app.review.resolve_supplier("C0001", "SUP-004", "alice", "UK forwarder")
    app.run()
    assert rec.sent[-1]["body"]["route"] == "NONPO_APPROVAL"
    assert rec.sent[-1]["channel"] == "#ap-approvers"
