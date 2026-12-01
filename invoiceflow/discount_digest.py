"""Scheduled Slack digests for early-payment discounts.

    DigestService.daily / weekly --> event `discount.digest.due` (payload = the finished digest)
        --> notify.py rules --> notifications outbox --> Slack (or file / console)

  * Daily, to the AP specialists' channel: the discounts still open on invoices awaiting review, expiring-today first,
    each with the full amount, the discounted amount and the saving, and buttons that open the prioritised queue in
    the web UI (the first invoice, then Prev/Next in priority order).
  * Weekly, to the AP manager's channel: discounts claimed and missed this week, the running totals since the start,
    the vendors that miss most, and the pattern insights (Grok, verified; rule-based when the model is unavailable).

Why an event and not a direct Slack call: the digest goes through the same outbox as every other alert, so it gets
exactly-once delivery, bounded retries and an audit record of what was sent, and a Slack outage cannot fail the
scheduler. `discount_digests` makes a (kind, period) fire once, however many times the scheduler or a cron calls us.

Slack only gets what a webhook can do: a channel post with link buttons. The buttons are plain links into the web UI,
where the user's role is checked as usual; nothing in Slack can approve, pay or change an invoice.
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from . import config
from .db import Store
from .discount_insights import InsightEngine
from .discounts import DiscountService, today
from .models import utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS discount_digests(
  kind TEXT, period_key TEXT, status TEXT, created_at TEXT, PRIMARY KEY(kind, period_key));
"""
SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£"}
MAX_LINES = 12                     # per group; the rest is "+N more" and a link


def fmt(amount, currency: Optional[str]) -> str:
    n = f"{Decimal(str(amount)):,.2f}"
    return f"{SYMBOL[currency]}{n}" if currency in SYMBOL else f"{currency or ''} {n}".strip()


def sums_text(amounts: dict) -> str:
    """{'USD': '12.00', 'EUR': '3.50'} -> '$12.00 + €3.50' (a sum per currency, never across currencies)."""
    parts = [fmt(v, c) for c, v in sorted(amounts.items()) if Decimal(str(v)) > 0]
    return " + ".join(parts) if parts else fmt(0, next(iter(amounts), "USD"))


def totals_text(by_currency: dict, key: str) -> str:
    return sums_text({c: v[key] for c, v in by_currency.items()})


def esc(s) -> str:
    """Slack mrkdwn control characters."""
    return str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def nice_date(d: str) -> str:
    return date.fromisoformat(d).strftime("%b %-d")


def link(url: str, text: str) -> str:
    return f"<{url}|{esc(text)}>"


def case_url(case_id: str, **q) -> str:
    qs = "&".join(f"{k}={v}" for k, v in q.items())
    return f"{config.UI_BASE_URL}/ui/#case-{case_id}" + (f"?{qs}" if qs else "")


def queue_url(**q) -> str:
    qs = "&".join(f"{k}={v}" for k, v in q.items())
    return f"{config.UI_BASE_URL}/ui/#early-payment" + (f"?{qs}" if qs else "")


def _button(text: str, url: str, primary: bool = False) -> dict:
    b = {"type": "button", "text": {"type": "plain_text", "text": text}, "url": url}
    if primary:
        b["style"] = "primary"
    return b


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}


def _item_line(r: dict) -> str:
    cur = r["currency"]
    when = "expires *today*" if r["days_left"] <= 0 else \
        f"pay by {nice_date(r['deadline'])} ({r['days_left']}d left)"
    return (f"• {link(case_url(r['case_id'], queue='early'), r['invoice_number'] or r['case_id'])} · "
            f"{esc(r['supplier_name'] or r['supplier_id'])} · {when} — full {fmt(r['full_amount'], cur)}, "
            f"pay {fmt(r['discounted_amount'], cur)}, save *{fmt(r['savings'], cur)}* ({r['discount_pct']}%)")


def _group(title: str, rows: list[dict]) -> str:
    lines = [_item_line(r) for r in rows[:MAX_LINES]]
    if len(rows) > MAX_LINES:
        lines.append(f"…and {len(rows) - MAX_LINES} more in the queue")
    return f"*{title} ({len(rows)})*\n" + "\n".join(lines)


class DigestService:
    def __init__(self, disc: DiscountService, insights: InsightEngine, store: Store):
        self.disc, self.insights, self.store = disc, insights, store
        self.store.conn.executescript(SCHEMA)

    # ------------------------------------------------------------------ builders (pure given the data)
    def build_daily(self, t: date) -> Optional[dict]:
        """The specialist's morning message, or None when no invoice awaiting review has a discount open."""
        q = self.disc.queue("review", t)
        if not q:
            return None
        today_rows = [r for r in q if r["days_left"] <= 0]
        later = [r for r in q if r["days_left"] > 0]
        by_cur: dict[str, dict] = {}
        for r in q:
            c = by_cur.setdefault(r["currency"] or "?", {"count": 0, "savings": Decimal(0), "today_count": 0,
                                                         "today_savings": Decimal(0)})
            c["count"] += 1
            c["savings"] += Decimal(r["savings"])
            if r["days_left"] <= 0:
                c["today_count"] += 1
                c["today_savings"] += Decimal(r["savings"])
        totals = {c: {**v, "savings": str(v["savings"]), "today_savings": str(v["today_savings"])}
                  for c, v in sorted(by_cur.items())}
        start, table = case_url(q[0]["case_id"], queue="early", focus="today"), queue_url(scope="review")
        head = (f":moneybag: *Early-payment discounts on invoices awaiting review* — {t.strftime('%a %b %-d')}\n"
                f"{len(q)} invoice{'s' if len(q) != 1 else ''} with a discount still open, "
                f"worth up to *{totals_text(totals, 'savings')}*."
                + (f" *{len(today_rows)} expire{'s' if len(today_rows) == 1 else ''} today.*" if today_rows else ""))
        blocks = [_section(head)]
        text = [head]
        for title, rows in (("Expiring today", today_rows), ("Coming up", later)):
            if rows:
                g = _group(title, rows)
                blocks.append(_section(g)); text.append(g)
        blocks.append({"type": "actions", "elements": [
            _button("Start priority queue", start, primary=True), _button("Open discount table", table)]})
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text":
            "Full amount vs. discounted amount if paid inside the discount window. Review each invoice first: "
            "a discount never changes what is approved."}]})
        text.append(f"Start priority queue: {start}")
        return {"digest": "daily", "period": t.isoformat(), "title": "Early-payment discounts awaiting review",
                "count": len(q), "expiring_today": len(today_rows), "totals": totals,
                "items": [{k: r[k] for k in ("case_id", "supplier_id", "invoice_number", "deadline", "days_left",
                                             "full_amount", "discounted_amount", "savings", "currency")} for r in q],
                "links": {"start": start, "table": table}, "digest_text": "\n\n".join(text), "slack_blocks": blocks}

    def build_weekly(self, t: date) -> dict:
        """The manager's weekly report. Always built: a quiet week is also information."""
        start, end = t - timedelta(days=7), t - timedelta(days=1)
        self.disc.sync(t)
        week = self.disc.period(start, end, t)
        summary = self.disc.summary(t, sync=False)
        running = summary["by_currency"]
        worst = [s for s in summary["by_supplier"] if s["missed_count"]][:3]
        upcoming = [r for r in self.disc.queue("all", t, sync=False) if r["days_left"] <= 7]
        up: dict[str, Decimal] = {}
        for r in upcoming:
            up[r["currency"] or "?"] = up.get(r["currency"] or "?", Decimal(0)) + Decimal(r["savings"])
        ins = self.insights.generate(t)
        top = ins["insights"][:3]
        results, tabs = queue_url(tab="results"), queue_url(tab="insights", week=ins["week_key"])
        lines = [f":bar_chart: *Early-payment discounts: weekly report* — {nice_date(start.isoformat())} to "
                 f"{nice_date(end.isoformat())}"]
        wk_claimed, wk_missed = totals_text(week, "claimed"), totals_text(week, "missed")
        lines.append(f"*This week:* claimed *{wk_claimed}* · missed *{wk_missed}*")
        lines.append(f"*Running total:* claimed *{totals_text(running, 'claimed')}* · missed "
                     f"*{totals_text(running, 'missed')}*" + self._rates(running))
        if worst:
            lines.append("*Most missed:* " + "; ".join(
                f"{esc(s['supplier_name'] or s['supplier_id'])} — {s['missed_count']} of {s['opportunities']} missed "
                f"({fmt(s['missed'], s['currency'])})" for s in worst))
        if upcoming:
            lines.append(f"*Still open, expiring within 7 days:* {len(upcoming)} invoice"
                         f"{'s' if len(upcoming) != 1 else ''}, up to {sums_text(up)}")
        blocks = [_section("\n".join(lines))]
        text = ["\n".join(lines)]
        if top:
            label = "Patterns (Grok, figures verified by Invoice Flow)" if ins["source"] == "llm" else \
                "Patterns (rule-based; the language model was not used)"
            body = [f"*{label}*"]
            for i in top:
                e = i["evidence"]
                lost = " + ".join(fmt(v, c) for c, v in e["missed"].items())
                body.append(f"• *{esc(i['title'])}* — {e['missed_count']} of {e['matched']} missed ({lost}). "
                            f"{esc(i['narrative'])} _Next step:_ {esc(i['recommended_action'])}")
            blocks.append(_section("\n".join(body))); text.append("\n".join(body))
        else:
            quiet = "*Patterns:* none found: no supplier, route or entity is consistently missing its discounts."
            blocks.append(_section(quiet)); text.append(quiet)
        blocks.append({"type": "actions", "elements": [_button("Open insights", tabs, primary=True),
                                                      _button("Results by vendor", results)]})
        text.append(f"Open insights: {tabs}")
        return {"digest": "weekly", "period": ins["week_key"], "title": "Early-payment discounts: weekly report",
                "window": {"start": start.isoformat(), "end": end.isoformat()}, "this_week": week, "running": running,
                "worst_suppliers": worst, "open_next_7_days": len(upcoming),
                "insights": [{k: i[k] for k in ("id", "title", "narrative", "recommended_action", "severity",
                                                "pattern_type", "source")} for i in top],
                "insights_source": ins["source"], "links": {"insights": tabs, "results": results},
                "digest_text": "\n\n".join(text), "slack_blocks": blocks}

    @staticmethod
    def _rates(running: dict) -> str:
        rates = [(c, v["capture_rate"]) for c, v in running.items() if v["capture_rate"] is not None]
        return " · capture rate " + ", ".join(f"{r:.0%} ({c})" for c, r in rates) if rates else ""

    # ------------------------------------------------------------------ emitting (once per period)
    def _emit(self, kind: str, period: str, digest: Optional[dict], force: bool) -> dict:
        with self.store.transaction():
            seen = self.store.conn.execute("SELECT status FROM discount_digests WHERE kind=? AND period_key=?",
                                           (kind, period)).fetchone()
            if seen and not force:
                return {"kind": kind, "period": period, "status": "already_handled", "earlier": seen["status"]}
            status = "sent" if digest else "empty"
            self.store.conn.execute("INSERT OR REPLACE INTO discount_digests VALUES(?,?,?,?)",
                                    (kind, period, status, utcnow()))
            if digest:
                self.store.event(None, "discount.digest.due", digest, actor="scheduler")
        return {"kind": kind, "period": period, "status": "emitted" if digest else "nothing_to_report"}

    def daily(self, today_=None, force: bool = False) -> dict:
        t = today(today_)
        if not force and self.store.conn.execute("SELECT 1 FROM discount_digests WHERE kind='daily' AND period_key=?",
                                                 (t.isoformat(),)).fetchone():
            return {"kind": "daily", "period": t.isoformat(), "status": "already_handled"}
        return self._emit("daily", t.isoformat(), self.build_daily(t), force)

    def weekly(self, today_=None, force: bool = False) -> dict:
        t = today(today_)
        key = self.insights.week_key(t)
        if not force and self.store.conn.execute("SELECT 1 FROM discount_digests WHERE kind='weekly' AND period_key=?",
                                                 (key,)).fetchone():
            return {"kind": "weekly", "period": key, "status": "already_handled"}
        return self._emit("weekly", key, self.build_weekly(t), force)

    def run_due(self, now: Optional[datetime] = None) -> list[dict]:
        """What a scheduler tick does: send whatever is due and not yet sent. Cheap and idempotent."""
        given = now is not None
        if now is None:
            from zoneinfo import ZoneInfo
            now = datetime.now(ZoneInfo(config.DISCOUNT_TZ)) if config.DISCOUNT_TZ else datetime.now()
        t = today(now.date()) if given else today()
        out = []
        if now.hour >= config.DISCOUNT_DAILY_HOUR:
            out.append(self.daily(t))
            if t.weekday() == config.DISCOUNT_WEEKLY_WEEKDAY:
                out.append(self.weekly(t))
        return out


class Scheduler(threading.Thread):
    """Optional in-process ticker for `serve --scheduler`: once a minute, send due digests and drain the outbox.

    Production would use the platform scheduler (cron, EventBridge, Temporal) calling `digest daily|weekly`."""

    def __init__(self, app, interval: float = 60.0):
        super().__init__(daemon=True, name="discount-digest-scheduler")
        self.app, self.interval, self._stop_evt = app, interval, threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self.app.digests.run_due()
                self.app.notifications.drain()
            except Exception as e:  # noqa: BLE001 - a bad tick must not kill the scheduler
                print(f"[discount scheduler] {type(e).__name__}: {e}")
            self._stop_evt.wait(self.interval)
