"""Crash consistency: multi-write state changes commit together or not at all.

Each test injects a failure at the worst moment (after the first write of a unit, before its last)
and checks that the store is left as if the unit never started, so a retry picks up cleanly.
"""
import threading

import pytest

from tests.conftest import inbox


class Crash(Exception):
    """Stands in for the process dying mid-way."""


def _crash_on_event(store, monkeypatch, event_type):
    real = store.event

    def event(case_id, type_, *a, **kw):
        if type_ == event_type:
            raise Crash(type_)
        return real(case_id, type_, *a, **kw)
    monkeypatch.setattr(store, "event", event)


def test_transaction_rolls_back_every_write(app):
    with pytest.raises(Crash):
        with app.store.transaction():
            app.store.event(None, "test.written", {})
            app.store.enqueue("C9999", "process")
            raise Crash()
    assert not [e for e in app.store.events() if e["type"] == "test.written"]
    assert not app.store.due_jobs(ignore_schedule=True)


def test_nested_transaction_rolls_back_only_the_inner_unit(app):
    with app.store.transaction():
        app.store.event(None, "test.outer", {})
        with pytest.raises(Crash):
            with app.store.transaction():
                app.store.event(None, "test.inner", {})
                raise Crash()
    types = {e["type"] for e in app.store.events()}
    assert "test.outer" in types and "test.inner" not in types


def test_crash_while_recording_a_step_leaves_state_and_journal_consistent(app, monkeypatch):
    app.ingest(inbox("01.json"))
    _crash_on_event(app.store, monkeypatch, "step.extract.completed")
    with pytest.raises(Crash):
        app.workflow.process("C0001")

    case = app.store.get_case("C0001")
    extract_runs = [r for r in app.store.step_runs("C0001") if r["step"] == "extract"]
    # The step's "ok" and the case's advance were rolled back together: the journal does not claim
    # extract finished, and the resume pointer still says to run it.
    assert case["next_step"] == "extract"
    assert [r["status"] for r in extract_runs] == ["running"]

    monkeypatch.undo()
    assert app.workflow.process("C0001") == "SUBMITTED"
    assert [r["status"] for r in app.store.step_runs("C0001") if r["step"] == "extract"] == ["running", "ok"]


def test_crash_during_intake_leaves_nothing_behind_and_redelivery_works(app, monkeypatch):
    real_enqueue = app.store.enqueue
    monkeypatch.setattr(app.store, "enqueue", lambda *a, **k: (_ for _ in ()).throw(Crash()))
    with pytest.raises(Crash):
        app.ingest(inbox("01.json"))
    # Without the transaction, the Message-ID and the attachment hash were already recorded here, so the
    # redelivery below was ignored as a duplicate and the invoice was lost.
    assert app.store.list_cases() == []

    monkeypatch.setattr(app.store, "enqueue", real_enqueue)
    r = app.ingest(inbox("01.json"))
    assert r["status"] == "accepted" and r["cases"] == ["C0001"]
    app.run()
    assert app.store.get_case("C0001")["state"] == "SUBMITTED"


def test_failed_review_action_is_not_half_recorded(app, ingest, monkeypatch):
    ingest("02.json")                                         # price variance -> awaiting review
    before = app.store.get_case("C0001")
    _crash_on_event(app.store, monkeypatch, "workflow.resumed")
    with pytest.raises(Crash):
        app.review.approve("C0001", "PRICE_VARIANCE", "alice", "Contract amendment #7")

    after = app.store.get_case("C0001")
    assert after["generation"] == before["generation"]
    assert after["invoice"]["approvals"] == before["invoice"]["approvals"]
    assert not [e for e in app.store.events("C0001") if e["type"] == "review.exception_approved"]


def test_other_threads_cannot_write_inside_an_open_transaction(app):
    started, release = threading.Event(), threading.Event()

    def writer():
        started.wait()
        app.store.event(None, "test.other_thread", {})        # must wait for the transaction to end

    t = threading.Thread(target=writer)
    t.start()
    with pytest.raises(Crash):
        with app.store.transaction():
            app.store.event(None, "test.mine", {})
            started.set()
            t.join(timeout=0.5)
            assert t.is_alive()                               # blocked on the store lock
            raise Crash()
    t.join(timeout=5)
    types = {e["type"] for e in app.store.events()}
    assert "test.mine" not in types                           # rolled back
    assert "test.other_thread" in types                       # not swept into the rollback
