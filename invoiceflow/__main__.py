"""Command-line interface.

    python -m invoiceflow demo                 # scripted end-to-end walkthrough (start here)
    python -m invoiceflow reset                # wipe var/ (state + mock enterprise DBs)
    python -m invoiceflow ingest [files...]    # default: every email in data/inbox
    python -m invoiceflow run [--now]          # drain the job queue (--now ignores retry delays)
    python -m invoiceflow cases | queue
    python -m invoiceflow show C0002 | events C0002 | trace C0002 total | p2p
    python -m invoiceflow correct C0012 total 2500.00 --user alice --reason "..."
    python -m invoiceflow verify C0013 --user alice --reason "..."
    python -m invoiceflow resolve-supplier C0005 SUP-004 --user alice --reason "..."
    python -m invoiceflow approve C0002 PRICE_VARIANCE --user alice --reason "..."
    python -m invoiceflow reject C0004 --user bob --reason "..."
    python -m invoiceflow retry C0014 --user bob --reason "..."   # AP manager retry of a P2P error (lost reply)
    python -m invoiceflow notify [--status S] [--test]   # anomaly notifications (Slack / file / console)
    python -m invoiceflow discounts [--scope review|all] [--summary] [--today D]   # open early-payment discounts
    python -m invoiceflow pay C0001 --date 2026-12-03 [--amount 423.36] --user alice   # record the payment made
    python -m invoiceflow digest daily|weekly [--today D] [--force]   # Slack digest (specialists daily, manager weekly)
    python -m invoiceflow insights [--refresh] [--today D]            # patterns in missed discounts (Grok + rules)
    python -m invoiceflow discounts-seed       # load demo history of claimed / missed discounts
    python -m invoiceflow eval                 # evaluation on the matrix corpus (sample_inv)
    python -m invoiceflow serve [--scheduler]  # REST API on :8000 (OpenAPI docs at /docs); --scheduler sends the digests
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .app import App, build_app, inbox_files
from .models import Invoice
from .review import ReviewError


def table(rows: list[dict], cols: list[str]) -> str:
    widths = {c: max(len(c), *(len(str(r.get(c, "") or "")) for r in rows)) if rows else len(c) for c in cols}
    line = "  ".join(c.upper().ljust(widths[c]) for c in cols)
    out = [line, "-" * len(line)]
    for r in rows:
        out.append("  ".join(str(r.get(c, "") or "").ljust(widths[c]) for c in cols))
    return "\n".join(out)


def case_rows(app: App) -> list[dict]:
    rows = []
    for c in app.store.list_cases():
        inv = Invoice(**app.store.get_case(c["id"])["invoice"])
        rows.append({"case": c["id"], "file": c["filename"], "state": c["state"], "route": c["route"],
                     "supplier": inv.val("supplier_id"), "invoice": inv.val("invoice_number"),
                     "total": f"{inv.val('total') or ''} {inv.val('currency') or ''}".strip(),
                     "open_issues": ",".join(inv.route_reasons) if c["state"] == "AWAITING_REVIEW" else "",
                     "p2p": inv.source.get("p2p_ref")})
    return rows


def print_cases(app: App) -> None:
    print(table(case_rows(app), ["case", "file", "state", "route", "supplier", "invoice", "total", "open_issues",
                                 "p2p"]))


def show(app: App, case_id: str) -> None:
    case = app.store.get_case(case_id)
    inv = Invoice(**case["invoice"])
    print(f"{case_id}  {case['filename']}  state={case['state']}  route={case['route']}  "
          f"next_step={case['next_step']}  generation={case['generation']}")
    print(f"source: message {inv.source.get('message_id')}  sha256 {inv.source.get('sha256', '')[:12]}…  "
          f"text via {inv.source.get('text_method')}")
    print("\nFIELDS (final value, where it came from, confidence, document evidence)")
    rows = []
    for name, fv in inv.fields.items():
        rows.append({"field": name, "final": fv.final, "provenance": fv.provenance,
                     "raw_on_document": fv.raw, "conf": f"{fv.confidence:.2f}" if fv.raw else "",
                     "evidence": f"p{fv.evidence.page}: {fv.evidence.snippet[:45]}" if fv.evidence else
                     (fv.enterprise.source if fv.enterprise else "")})
    print(table(rows, ["field", "final", "provenance", "raw_on_document", "conf", "evidence"]))
    ext = next((r["output"] for r in reversed(app.store.step_runs(case_id))
                if r["step"] == "extract" and r["output"]), {})
    if ext.get("flags") or ext.get("warnings"):
        print(f"\nEXTRACTION NOTES  ({ext.get('extractor')})")
        for f in ext.get("flags", []):
            print(f"  FLAGGED (embedded instruction, ignored): {f[:100]}")
        for w in ext.get("warnings", []):
            print(f"  - {w[:140]}")
    print("\nLINES")
    print(table([{"#": li.index, "description": li.description.final, "qty": li.quantity.final,
                  "unit_price": li.unit_price.final, "amount": li.amount.final, "po_line": li.po_line,
                  "match": (li.po_match or {}).get("method")} for li in inv.lines],
                ["#", "description", "qty", "unit_price", "amount", "po_line", "match"]))
    if inv.supplier_candidates:
        print("\nSUPPLIER CANDIDATES")
        print(table([c.model_dump() | {"reasons": "; ".join(c.reasons)} for c in inv.supplier_candidates],
                    ["supplier_id", "legal_name", "status", "score", "method", "reasons"]))
    print(f"\nVALIDATION  (ruleset {inv.ruleset_version})")
    print(table([{"rule": f"{r.rule_id}@{r.rule_version}", "outcome": r.outcome, "code": r.code,
                  "who_can_approve": r.overridable_by if r.outcome == "review" else "",
                  "message": r.message[:80]} for r in inv.validation],
                ["rule", "outcome", "code", "who_can_approve", "message"]))
    if inv.approvals:
        print("\nAPPROVALS")
        print(table([a.model_dump() for a in inv.approvals], ["code", "by", "role", "reason", "at"]))


def events(app: App, case_id: str) -> None:
    print(table([{"seq": e["seq"], "ts": e["ts"][11:19], "actor": f"{e['actor']} ({e['actor_type']})",
                  "event": e["type"], "detail": json.dumps(e["payload"])[:110]} for e in app.store.events(case_id)],
                ["seq", "ts", "actor", "event", "detail"]))


def steps(app: App, case_id: str) -> None:
    print(table([{"gen": r["generation"], "step": r["step"], "status": r["status"], "component": r["component"]}
                 for r in app.store.step_runs(case_id)], ["gen", "step", "status", "component"]))


# ---------------------------------------------------------------- demo
def banner(t: str) -> None:
    print("\n" + "=" * 100 + f"\n{t}\n" + "=" * 100)


def attempt(label: str, fn) -> None:
    try:
        print(f"> {label}\n  {fn()}")
    except ReviewError as e:
        print(f"> {label}\n  REFUSED: {e}")


def print_notifications(app: App, status=None) -> None:
    rows = app.notifications.list(status) if app.notifications else []
    print(table([{"seq": r["event_seq"], "case": r["case_id"] or "-", "severity": r["severity"],
                  "channel": r["channel"], "status": r["status"], "title": r["title"][:60],
                  "reasons": ",".join(r["body"].get("reasons", []))} for r in rows],
                ["seq", "case", "severity", "channel", "status", "title", "reasons"]))


def notify_summary(app: App) -> None:
    s = app.last_notify
    if s and (s.get("created") or s.get("failed") or s.get("error")):
        extra = f", error={s['error']}" if s.get("error") else ""
        print(f"notifications via {s['notifier']}: {s['created']} new, {s['sent']} sent, {s['failed']} failed{extra}")


def print_discounts(app: App, scope: str, today_, summary: bool) -> None:
    if summary:
        s = app.discounts.summary(today_)
        print(f"as of {s['as_of']}")
        print(table([{"currency": c, **v} for c, v in s["by_currency"].items()],
                    ["currency", "claimed", "missed", "claimed_count", "missed_count", "capture_rate", "open_savings"]))
        print()
        print(table(s["by_supplier"], ["supplier_id", "supplier_name", "currency", "opportunities", "claimed_count",
                                       "missed_count", "claimed", "missed"]))
        return
    rows = app.discounts.queue(scope, today_)
    print(table([{"#": r["position"], "case": r["case_id"], "supplier": r["supplier_id"], "invoice": r["invoice_number"],
                  "terms": r["terms_raw"], "pay_by": r["deadline"], "left": f"{r['days_left']}d" if r["days_left"] else "TODAY",
                  "full": r["full_amount"], "pay": r["discounted_amount"], "save": r["savings"], "cur": r["currency"],
                  "stage": r["stage"]} for r in rows],
                ["#", "case", "supplier", "invoice", "terms", "pay_by", "left", "full", "pay", "save", "cur", "stage"]))


def demo(var=None) -> None:
    app = build_app(var=var, reset=True)
    app.ent.p2p.inject_fault("drop_response", "NW88400")   # P2P will accept NW-88400 then lose the response

    banner("1. INTAKE: 18 emails arrive at invoices@techglobal.example")
    for f in inbox_files():
        r = app.ingest_file(f)
        print(f"  {f.name}: {r['status']:<32} cases={r['cases']}")

    banner("2. PROCESS: workers drain the queue (extract -> normalize -> enrich -> validate -> decide -> submit)")
    app.run()
    print_cases(app)

    banner("3. EVIDENCE: why did C0002 stop? (fields with provenance + rule results)")
    show(app, "C0002")

    banner("4. HUMAN IN THE LOOP")
    rv = app.review
    attempt("carol (viewer) tries to approve C0002's price variance",
            lambda: rv.approve("C0002", "PRICE_VARIANCE", "carol", "looks fine"))
    attempt("alice (AP specialist) approves C0002's 3% price variance",
            lambda: rv.approve("C0002", "PRICE_VARIANCE", "alice",
                               "Contract amendment #7 raised compute rate to 12,360 from Nov; PO update pending"))
    attempt("alice tries to approve C0012's total mismatch (must be corrected, not approved)",
            lambda: rv.approve("C0012", "TOTAL_MISMATCH", "alice", "close enough"))
    attempt("alice corrects C0012's total after calling the supplier",
            lambda: rv.correct_field("C0012", "total", "2500.00", "alice",
                                     "Supplier confirmed by phone: total is 2,500.00, typo on invoice"))
    attempt("alice resolves C0005's ambiguous 'Globex' to SUP-004 (Logistics, matches UK entity + freight)",
            lambda: rv.resolve_supplier("C0005", "SUP-004", "alice",
                                        "Freight invoice billed to TechGlobal Ltd; Globex Logistics is our UK forwarder"))
    app.run()
    print(f"  C0005 is now {app.store.get_case('C0005')['state']} / {app.store.get_case('C0005')['route']}"
          " (supplier fixed; the non-PO approval is still required)")
    attempt("alice tries to approve C0005 as non-PO (needs AP manager)",
            lambda: rv.approve("C0005", "NONPO_APPROVAL_REQUIRED", "alice", "ok"))
    attempt("bob (AP manager) approves C0005 as a non-PO invoice",
            lambda: rv.approve("C0005", "NONPO_APPROVAL_REQUIRED", "bob",
                               "Ad-hoc freight for Q4 expedite; cost centre 4410"))
    attempt("bob approves C0006 (office supplies, non-PO)",
            lambda: rv.approve("C0006", "NONPO_APPROVAL_REQUIRED", "bob", "Within office supplies budget"))
    attempt("alice verifies C0013's OCR-read fields against the scan",
            lambda: rv.verify_fields("C0013", "alice", "checked every value against the image"))
    attempt("bob rejects C0004 (PO-1003 is closed)",
            lambda: rv.reject("C0004", "bob", "PO-1003 closed; asked supplier to re-invoice against new PO"))
    app.run()

    banner("5. RESUME WITHOUT REDOING WORK: C0012's step history (generation 2 restarted at validate)")
    steps(app, "C0012")

    def nw88400() -> int:
        return sum(1 for i in app.ent.p2p.all_invoices() if i["invoice_number_normalized"] == "NW88400")

    banner("6. LOST RESPONSE: C0014 was accepted by P2P but the response timed out -> P2P error, manager retry")
    app.run(ignore_schedule=True)   # nothing is scheduled: a lost reply waits for a person
    print(f"  state now: {app.store.get_case('C0014')['state']}   P2P records for NW88400: {nw88400()}")
    attempt("alice (AP specialist) tries to retry C0014's submission",
            lambda: rv.retry_submission("C0014", "alice", "try again"))
    attempt("carol (viewer) tries to retry C0014's submission",
            lambda: rv.retry_submission("C0014", "carol", "try again"))
    attempt("bob (AP manager) retries C0014: P2P is looked up first, nothing is created twice",
            lambda: rv.retry_submission("C0014", "bob", "Reply was lost; checking P2P before any re-create"))
    app.run()
    print(f"  after retry: {app.store.get_case('C0014')['state']}, P2P records for NW88400: {nw88400()}")
    events(app, "C0014")

    banner("7. TRACE: where did C0012's submitted total come from?")
    print(json.dumps(app.trace("C0012", "total"), indent=2, default=str))

    banner("8. ANOMALY NOTIFICATIONS: what the AP, ops and on-call channels were told (event-log subscriber)")
    print_notifications(app)
    print(f"  delivered via: {app.notifications.notifier.name}"
          " (set SLACK_WEBHOOK_URL to post to Slack; see invoiceflow/notify.py)")

    banner("9. FINAL STATE")
    print_cases(app)
    print("\nP2P platform:")
    print(table(app.ent.p2p.all_invoices(), ["p2p_id", "supplier_id", "legal_entity", "invoice_number_normalized",
                                             "status"]))
    print(f"\nState is in {app.var}. Try: python -m invoiceflow show C0005 | events C0005 | trace C0002 lines[1].unit_price")


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["eval"]:  # the evaluation harness owns its own options
        from .evaluation import main as eval_main
        return eval_main(argv[1:])
    p = argparse.ArgumentParser(prog="invoiceflow")
    p.add_argument("--extractor", choices=["heuristic", "grok", "replay", "grok-only", "replay-only"],
                   help="extraction engine (default: $INVOICEFLOW_EXTRACTOR or heuristic); grok needs XAI_API_KEY "
                        "and falls back to the heuristic on any failure")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    sub.add_parser("reset")
    s = sub.add_parser("ingest"); s.add_argument("files", nargs="*")
    s = sub.add_parser("run"); s.add_argument("--now", action="store_true")
    sub.add_parser("cases"); sub.add_parser("queue"); sub.add_parser("p2p")
    for name in ("show", "events", "steps"):
        s = sub.add_parser(name); s.add_argument("case")
    s = sub.add_parser("trace"); s.add_argument("case"); s.add_argument("field")
    s = sub.add_parser("fault"); s.add_argument("kind", choices=["drop_response", "unavailable"])
    s.add_argument("invoice_number_normalized"); s.add_argument("--times", type=int, default=1)
    for name in ("correct", "verify", "resolve-supplier", "approve", "reject", "retry"):
        s = sub.add_parser(name); s.add_argument("case")
        if name == "correct":
            s.add_argument("field"); s.add_argument("value"); s.add_argument("--line", type=int)
        if name == "resolve-supplier":
            s.add_argument("supplier_id")
        if name == "approve":
            s.add_argument("code")
        if name == "verify":
            s.add_argument("--fields", nargs="*")
        s.add_argument("--user", required=True); s.add_argument("--reason", required=True)
        s.add_argument("--no-run", action="store_true", help="queue the resume but don't run it")
    sub.add_parser("eval", help="evaluation: eval [--corpus sample_inv|demo] [--extractor ...] "
                                "[--against NAME] [--update-baseline]")
    s = sub.add_parser("notify", help="drain + list anomaly notifications")
    s.add_argument("--status", choices=["pending", "sent", "failed"])
    s.add_argument("--test", action="store_true", help="send a synthetic test notification")
    s = sub.add_parser("discounts", help="open early-payment discounts, most urgent first")
    s.add_argument("--scope", choices=["review", "all"], default="review")
    s.add_argument("--summary", action="store_true", help="running totals claimed / missed instead of the queue")
    s.add_argument("--today", help="YYYY-MM-DD (default: today / $INVOICEFLOW_TODAY)")
    s = sub.add_parser("pay", help="record the payment made for a submitted invoice")
    s.add_argument("case"); s.add_argument("--date", required=True); s.add_argument("--amount")
    s.add_argument("--user", required=True); s.add_argument("--today")
    s = sub.add_parser("digest", help="send the daily (AP specialists) or weekly (AP manager) discount digest")
    s.add_argument("kind", choices=["daily", "weekly"]); s.add_argument("--today")
    s.add_argument("--force", action="store_true", help="send again even if this period was already sent")
    s = sub.add_parser("insights", help="patterns in missed discounts")
    s.add_argument("--refresh", action="store_true"); s.add_argument("--today")
    sub.add_parser("discounts-seed", help="load demo history of claimed / missed discounts")
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=8000)
    s.add_argument("--scheduler", action="store_true", help="send the discount digests on schedule (daily 08:00, "
                   "weekly Monday), and drain notifications once a minute")
    a = p.parse_args(argv)

    if a.cmd == "demo":
        demo(); return 0
    if a.cmd == "serve":
        import uvicorn
        from .api import create_api
        served = build_app(extractor=a.extractor)
        if a.scheduler:
            from .discount_digest import Scheduler
            Scheduler(served).start()
        uvicorn.run(create_api(served), host="127.0.0.1", port=a.port); return 0

    app = build_app(reset=(a.cmd == "reset"), extractor=a.extractor)
    try:
        if a.cmd == "reset":
            print(f"reset {app.var}")
        elif a.cmd == "ingest":
            for f in (a.files or inbox_files()):
                print(Path(f).name, app.ingest_file(Path(f)))
        elif a.cmd == "run":
            print(f"ran {app.run(ignore_schedule=a.now)} job(s)"); print_cases(app); notify_summary(app)
        elif a.cmd == "cases":
            print_cases(app)
        elif a.cmd == "queue":
            print(table([r for r in case_rows(app) if r["state"] == "AWAITING_REVIEW"],
                        ["case", "file", "route", "open_issues", "supplier", "total"]))
        elif a.cmd == "p2p":
            print(table(app.ent.p2p.all_invoices(), ["p2p_id", "supplier_id", "legal_entity",
                                                     "invoice_number_normalized", "status"]))
        elif a.cmd == "show":
            show(app, a.case)
        elif a.cmd == "events":
            events(app, a.case)
        elif a.cmd == "steps":
            steps(app, a.case)
        elif a.cmd == "trace":
            print(json.dumps(app.trace(a.case, a.field), indent=2, default=str))
        elif a.cmd == "notify":
            if a.test:
                app.store.event(None, "notify.test", {"detail": "connectivity check from python -m invoiceflow notify --test"})
            print(app.notifications.drain())
            print_notifications(app, a.status)
        elif a.cmd == "fault":
            app.ent.p2p.inject_fault(a.kind, a.invoice_number_normalized, a.times); print("fault armed")
        elif a.cmd == "discounts":
            print_discounts(app, a.scope, a.today, a.summary)
        elif a.cmd == "discounts-seed":
            print(app.discounts.seed_history())
        elif a.cmd == "pay":
            r = app.discounts.record_payment(a.case, a.date, a.user, a.amount, today_=a.today)
            d = r["discount"]
            print(f"{a.case}: paid {r['amount_paid']} on {r['paid_date']}"
                  + (f" -> discount {d['status']}, saved {d['realized_savings']}, missed {d['missed_amount']}" if d else
                     " (no early-payment discount on this invoice)"))
        elif a.cmd == "digest":
            out = app.digests.daily(a.today, a.force) if a.kind == "daily" else app.digests.weekly(a.today, a.force)
            print(out); print(app.notifications.drain())
            for n in app.notifications.list():
                if n["kind"] in ("discount_daily_digest", "discount_weekly_report") and out["status"] == "emitted":
                    last = n
            if out["status"] == "emitted":
                print(f"\n[{last['channel']}]\n{last['body']['digest_text']}")
        elif a.cmd == "insights":
            rec = app.insights.generate(a.today, force=a.refresh)
            print(f"{rec['week_key']}  source={rec['source']}  rows considered={rec['rows_considered']}")
            for note in rec["notes"]:
                print(f"  note: {note}")
            for i in rec["insights"]:
                e = i["evidence"]
                print(f"\n[{i['severity']}] {i['title']}  ({i['source']}, {i['pattern_type']})\n  {i['narrative']}\n"
                      f"  evidence: {e['missed_count']} of {e['matched']} missed, lost {e['missed']}, streak "
                      f"{e['current_miss_streak']}\n  next step: {i['recommended_action']}")
        else:
            rv = app.review
            if a.cmd == "correct":
                r = rv.correct_field(a.case, a.field, a.value, a.user, a.reason, line=a.line)
            elif a.cmd == "verify":
                r = rv.verify_fields(a.case, a.user, a.reason, a.fields)
            elif a.cmd == "resolve-supplier":
                r = rv.resolve_supplier(a.case, a.supplier_id, a.user, a.reason)
            elif a.cmd == "approve":
                r = rv.approve(a.case, a.code, a.user, a.reason)
            elif a.cmd == "retry":
                r = rv.retry_submission(a.case, a.user, a.reason)
            else:
                r = rv.reject(a.case, a.user, a.reason)
            print(r)
            if not a.no_run:
                app.run(); c = app.store.get_case(a.case)
                print(f"{a.case} -> {c['state']} / {c['route']}"); notify_summary(app)
    except ReviewError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
