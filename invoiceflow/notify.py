"""Anomaly notifications: an outbound adapter that subscribes to the append-only event log.

    events (append-only) --> NotificationDispatcher --> notifications (own outbox) --> Notifier (Slack | file | console)

Design choices:
  * Nothing in the workflow, rules or decision code knows notifications exist. The dispatcher reads
    `events` after its cursor, so adding or changing an alert never touches business logic.
  * Exactly-once per (event, alert kind): every alert is first written to the `notifications` table,
    keyed by event_seq + kind, and the cursor advances in the same transaction. Delivery happens
    afterwards and is retried a bounded number of times. A Slack outage leaves rows `failed`; it can
    never fail, block or roll back an invoice case.
  * Notify only, never decide. Messages carry case id, route, reason codes and a CLI pointer; no
    amounts, line items or banking data. Approvals still go through ReviewService (role checks + audit).
  * Scheduled digests (early-payment discounts, discount_digest.py) are the one exception to "identifiers only":
    they carry amounts, because the amounts are the point. They enter the same way, as a `discount.digest.due` event
    whose payload is the finished digest, so they share the outbox, retries and exactly-once delivery.
  * Retries that the platform absorbs on its own (duplicate email events, re-attached files) are
    deliberately not alerted: they are the system working as designed.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol

from .config import (NOTIFY_AP_MANAGER_CHANNEL, NOTIFY_CHANNEL_BY_ROUTE, NOTIFY_DISCOUNT_CHANNEL, NOTIFY_MAX_ATTEMPTS,
                     NOTIFY_OPS_CHANNEL, NOTIFY_ENG_CHANNEL, NOTIFY_P2P_ERROR_CHANNEL, NOTIFIER, SLACK_TIMEOUT_SECONDS)
from .db import Store
from .models import Invoice, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS notification_cursor(name TEXT PRIMARY KEY, last_seq INTEGER);
CREATE TABLE IF NOT EXISTS notifications(
  event_seq INTEGER, kind TEXT, case_id TEXT, severity TEXT, channel TEXT, title TEXT, body_json TEXT,
  status TEXT, attempts INTEGER DEFAULT 0, last_error TEXT, created_at TEXT, sent_at TEXT,
  PRIMARY KEY(event_seq, kind));
CREATE INDEX IF NOT EXISTS idx_notifications_status ON notifications(status);
"""

SEVERITY_ICON = {"critical": ":rotating_light:", "high": ":warning:", "medium": ":mag:", "info": ":information_source:"}

ROUTE_TITLES = {
    "NEEDS_CORRECTION": "Invoice needs data correction",
    "SUPPLIER_RESOLUTION": "Supplier match needs resolution",
    "SUPPLIER_ISSUE": "Supplier is inactive, blocked or not authorized",
    "PO_DISCREPANCY": "Purchase-order discrepancy",
    "NONPO_APPROVAL": "Non-PO invoice awaiting AP approval",
    "DOWNSTREAM_REJECTED": "P2P rejected the submission",
}


@dataclass
class Alert:
    kind: str
    severity: str
    channel: str
    title: str
    details: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- rules: event -> alert
# Each rule is a pure function of one event. Add a rule here to alert on something new.
def _review_required(ev: dict) -> Optional[Alert]:
    p = ev["payload"]
    if ev["type"] != "step.decide.completed" or p.get("state") != "AWAITING_REVIEW":
        return None
    route = p.get("route", "NEEDS_CORRECTION")
    return Alert("review_required", "medium" if route != "NONPO_APPROVAL" else "info",
                 NOTIFY_CHANNEL_BY_ROUTE.get(route, NOTIFY_CHANNEL_BY_ROUTE["NEEDS_CORRECTION"]),
                 ROUTE_TITLES.get(route, f"Review required ({route})"),
                 {"route": route, "reasons": p.get("reasons", [])})


def _duplicate_blocked(ev: dict) -> Optional[Alert]:
    p = ev["payload"]
    if ev["type"] not in ("step.decide.completed", "step.submit.completed") or p.get("state") != "DUPLICATE":
        return None
    return Alert("duplicate_blocked", "info", NOTIFY_CHANNEL_BY_ROUTE["DUPLICATE"],
                 "Duplicate invoice blocked (not resubmitted)",
                 {"route": "DUPLICATE", "detail": p.get("detail")})


def _p2p_error(ev: dict) -> Optional[Alert]:
    """Anomaly alert: P2P did not confirm a submission (lost reply). The case is in P2P_ERROR and waits for an
    AP manager retry. This is the connection point for the Slack notification framework: the alert carries a
    stable `kind`, a severity, a logical channel and structured details (`action_required`, `required_role`),
    so the Slack adapter can add buttons or routing without touching the workflow. Fires on the first lost
    reply (step.submit.completed) and again if a manager's retry loses its reply too (submission.reconciled)."""
    p = ev["payload"]
    if ev["type"] not in ("step.submit.completed", "submission.reconciled") or p.get("result") != "UNKNOWN":
        return None
    return Alert("p2p_error", "high", NOTIFY_P2P_ERROR_CHANNEL,
                 "P2P did not confirm the invoice; AP Manager retry needed",
                 {"detail": p.get("detail"),
                  "required_role": "ap_manager",
                  "action_required": "retry_submission",
                  "next": "P2P may already hold this invoice. Retry checks P2P first and creates only if missing"})


def _downstream_rejected(ev: dict) -> Optional[Alert]:
    p = ev["payload"]
    if ev["type"] not in ("step.submit.completed", "submission.reconciled") or p.get("result") != "REJECTED":
        return None
    return Alert("downstream_rejected", "high", NOTIFY_CHANNEL_BY_ROUTE["DOWNSTREAM_REJECTED"],
                 ROUTE_TITLES["DOWNSTREAM_REJECTED"], {"route": "DOWNSTREAM_REJECTED", "detail": p.get("detail")})


def _reconciled(ev: dict) -> Optional[Alert]:
    p = ev["payload"]
    if ev["type"] != "submission.reconciled":
        return None
    if p.get("result") == "SUBMITTED":
        return Alert("reconciled_ok", "info", NOTIFY_OPS_CHANNEL,
                     "Uncertain submission reconciled: invoice exists in P2P, no duplicate created",
                     {"p2p_ref": p.get("p2p_ref"), "via": p.get("via")})
    if p.get("result") == "GAVE_UP":
        return Alert("manual_reconciliation", "critical", NOTIFY_OPS_CHANNEL,
                     "Manual reconciliation required: P2P state could not be confirmed",
                     {"detail": p.get("detail")})
    return None


def _platform_failure(ev: dict) -> Optional[Alert]:
    if ev["type"] == "job.dead_lettered":
        return Alert("job_dead_lettered", "critical", NOTIFY_ENG_CHANNEL,
                     "Job dead-lettered after max retries", {"error": ev["payload"].get("error")})
    if ev["type"] == "step.failed":
        return Alert("step_failed", "critical", NOTIFY_ENG_CHANNEL, "Workflow step failed; case parked",
                     {"step": ev["payload"].get("step"), "error": ev["payload"].get("error")})
    return None


def _discount_digest(ev: dict) -> Optional[Alert]:
    """Scheduled digests: daily to the AP specialists, weekly to the AP manager. The payload is the digest itself
    (text, Slack blocks, links); nothing to decide here but where it goes."""
    p = ev["payload"]
    if ev["type"] != "discount.digest.due" or p.get("digest") not in ("daily", "weekly"):
        return None
    daily = p["digest"] == "daily"
    return Alert("discount_daily_digest" if daily else "discount_weekly_report", "info",
                 NOTIFY_DISCOUNT_CHANNEL if daily else NOTIFY_AP_MANAGER_CHANNEL, p["title"],
                 {**p, "required_role": "ap_specialist" if daily else "ap_manager"})


def _test(ev: dict) -> Optional[Alert]:
    if ev["type"] != "notify.test":
        return None
    return Alert("test", "info", NOTIFY_ENG_CHANNEL, "Invoice Flow notification test", ev["payload"])


RULES: list[Callable[[dict], Optional[Alert]]] = [
    _test, _review_required, _duplicate_blocked, _p2p_error, _downstream_rejected, _reconciled, _platform_failure,
    _discount_digest]


def alerts_for(ev: dict) -> list[Alert]:
    return [a for a in (rule(ev) for rule in RULES) if a]


# --------------------------------------------------------------------------- notifiers (swappable)
class Notifier(Protocol):
    name: str

    def send(self, n: dict) -> None: ...


def render_text(n: dict) -> str:
    d = n["body"]
    if d.get("digest_text"):                      # a scheduled digest arrives fully written
        return d["digest_text"]
    lines = [f"{SEVERITY_ICON.get(n['severity'], '')} *{n['title']}*  ({n['case_id'] or 'platform'})"]
    if d.get("filename"):
        lines.append(f"Document: `{d['filename']}`   State: `{d.get('state')}`")
    if d.get("supplier_id") or d.get("legal_entity"):
        lines.append(f"Supplier: `{d.get('supplier_id') or 'unresolved'}`   Entity: `{d.get('legal_entity') or '?'}`")
    if d.get("reasons"):
        lines.append("Reasons: " + ", ".join(f"`{r}`" for r in d["reasons"]))
    for k in ("detail", "next", "required_role", "p2p_ref", "step", "error"):
        if d.get(k):
            lines.append(f"{k.replace('_', ' ').capitalize()}: {str(d[k])[:300]}")
    if n["case_id"]:
        lines.append(f"Inspect: `python -m invoiceflow show {n['case_id']}`")
    return "\n".join(lines)


class SlackWebhookNotifier:
    """Slack incoming webhook. One webhook per logical channel via SLACK_WEBHOOK_URL_<CHANNEL>
    (e.g. SLACK_WEBHOOK_URL_AP_PURCHASING), falling back to SLACK_WEBHOOK_URL."""
    name = "slack"

    def __init__(self, default_url: Optional[str] = None, timeout: float = SLACK_TIMEOUT_SECONDS):
        self.default_url, self.timeout = default_url or os.environ.get("SLACK_WEBHOOK_URL"), timeout

    def _url(self, channel: str) -> Optional[str]:
        key = "SLACK_WEBHOOK_URL_" + channel.lstrip("#").upper().replace("-", "_")
        return os.environ.get(key) or self.default_url

    def send(self, n: dict) -> None:
        url = self._url(n["channel"])
        if not url:
            raise RuntimeError(f"no Slack webhook configured for {n['channel']}")
        text = render_text(n)
        footer = {"type": "context", "elements": [{"type": "mrkdwn", "text":
                  f"Invoice Flow · {n['severity']} · intended channel {n['channel']} · event #{n['event_seq']}"}]}
        if n["body"].get("slack_blocks"):         # digests bring their own layout (sections + link buttons)
            body = {"text": f"[{n['channel']}] {n['title']}", "blocks": [*n["body"]["slack_blocks"], footer]}
        else:
            body = {"text": f"[{n['channel']}] {n['title']} ({n['case_id']})",
                    "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}, footer]}
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status >= 300:
                    raise RuntimeError(f"Slack HTTP {resp.status}")
        except urllib.error.HTTPError as e:  # never echo the webhook URL (it is a secret)
            raise RuntimeError(f"Slack HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Slack unreachable: {e.reason}") from None


class FileNotifier:
    """Offline default: appends to var/notifications.jsonl. Silent, so tests and evals stay clean."""
    name = "file"

    def __init__(self, path: Path):
        self.path = path

    def send(self, n: dict) -> None:
        with self.path.open("a") as f:
            f.write(json.dumps({**n, "text": render_text(n)}, default=str) + "\n")


class ConsoleNotifier:
    name = "console"

    def send(self, n: dict) -> None:
        print(f"\n[notify -> {n['channel']}]\n{render_text(n)}", file=sys.stderr)


class NullNotifier:
    name = "off"

    def send(self, n: dict) -> None:
        pass


def get_notifier(kind: Optional[str], var: Path) -> Notifier:
    kind = (kind or NOTIFIER or ("slack" if os.environ.get("SLACK_WEBHOOK_URL") else "file")).lower()
    return {"slack": lambda: SlackWebhookNotifier(), "file": lambda: FileNotifier(var / "notifications.jsonl"),
            "console": ConsoleNotifier, "off": NullNotifier}[kind]()


# --------------------------------------------------------------------------- dispatcher
class NotificationDispatcher:
    CURSOR = "default"

    def __init__(self, store: Store, notifier: Notifier):
        self.store, self.notifier = store, notifier
        self.store.conn.executescript(SCHEMA)

    def _cursor(self) -> int:
        row = self.store.conn.execute("SELECT last_seq FROM notification_cursor WHERE name=?", (self.CURSOR,)).fetchone()
        return row["last_seq"] if row else 0

    def collect(self) -> int:
        """Turn new events into pending notifications. Cursor + rows commit together (exactly-once)."""
        conn = self.store.conn
        with self.store.transaction():
            last = self._cursor()
            rows = conn.execute("SELECT * FROM events WHERE seq>? ORDER BY seq", (last,)).fetchall()
            created = 0
            for r in rows:
                ev = {**dict(r), "payload": json.loads(r["payload_json"] or "{}")}
                for a in alerts_for(ev):
                    body = {**self._case_context(ev["case_id"]), **a.details}
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO notifications(event_seq,kind,case_id,severity,channel,title,"
                        "body_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (ev["seq"], a.kind, ev["case_id"], a.severity, a.channel, a.title,
                         json.dumps(body, default=str), "pending", utcnow()))
                    created += cur.rowcount
                last = ev["seq"]
            conn.execute("INSERT INTO notification_cursor VALUES(?,?) ON CONFLICT(name) DO UPDATE SET "
                         "last_seq=excluded.last_seq", (self.CURSOR, last))
        return created

    def _case_context(self, case_id: Optional[str]) -> dict:
        """Identifiers only: no amounts, line items or bank details leave the platform."""
        if not case_id:
            return {}
        case = self.store.get_case(case_id) or {}
        ctx = {"filename": case.get("filename"), "state": case.get("state")}
        try:
            inv = Invoice(**case["invoice"])
            for name in ("supplier_id", "legal_entity"):
                fv = inv.fields.get(name)
                ctx[name] = fv.final if fv is not None else None
        except Exception:  # noqa: BLE001 - context is best-effort
            pass
        return ctx

    def deliver(self) -> dict:
        """Send pending/failed notifications. Errors are recorded, never raised."""
        sent = failed = 0
        rows = self.store.conn.execute(
            "SELECT * FROM notifications WHERE status IN ('pending','failed') AND attempts<? ORDER BY event_seq",
            (NOTIFY_MAX_ATTEMPTS,)).fetchall()
        for r in rows:
            n = {**dict(r), "body": json.loads(r["body_json"])}
            try:
                self.notifier.send(n)
                self.store.conn.execute("UPDATE notifications SET status='sent', attempts=attempts+1, sent_at=?, "
                                        "last_error=NULL WHERE event_seq=? AND kind=?", (utcnow(), r["event_seq"], r["kind"]))
                sent += 1
            except Exception as e:  # noqa: BLE001 - delivery must never break processing
                self.store.conn.execute("UPDATE notifications SET status='failed', attempts=attempts+1, last_error=? "
                                        "WHERE event_seq=? AND kind=?", (str(e)[:500], r["event_seq"], r["kind"]))
                failed += 1
        return {"sent": sent, "failed": failed}

    def drain(self) -> dict:
        try:
            created = self.collect()
            return {"created": created, **self.deliver(), "notifier": self.notifier.name}
        except Exception as e:  # noqa: BLE001
            return {"created": 0, "sent": 0, "failed": 0, "error": str(e), "notifier": self.notifier.name}

    def list(self, status: Optional[str] = None) -> list[dict]:
        sql, args = "SELECT * FROM notifications", ()
        if status:
            sql, args = sql + " WHERE status=?", (status,)
        return [{**dict(r), "body": json.loads(r["body_json"])} for r in
                self.store.conn.execute(sql + " ORDER BY event_seq", args).fetchall()]
