"""Early-payment discounts: what is on offer, what it is worth, and whether it was taken.

    cases (invoice_json) --sync--> discount_opportunities --queue / summary--> UI, Slack digests, insights
    payments (enterprise ledger) -/

Design choices:
  * Nothing here reads the document again. The terms come from the `early_payment_terms` field that
    normalisation already derived (`normalize.early_payment`), so a reviewer's correction (`2/10` or `none`) is
    honoured and the deadline is counted from the invoice date exactly as the rules and the P2P payload count it.
  * Money is Decimal, rounded half-up to cents. discounted = total - pct x basis (config.DISCOUNT_BASIS: the
    total, or the subtotal when tax and shipping are not discountable). Nothing here changes an invoice total.
  * An opportunity is OPEN while its deadline has not passed and nobody has paid. Then exactly one of:
      CLAIMED  paid on or before the deadline and the amount paid took (some of) the discount
      MISSED   paid after the deadline, paid in time but without the discount, or never paid and the deadline passed
      VOID     the case ended without a payable invoice (rejected, not an invoice, duplicate)
    A payment on file always decides the outcome. Without one, the clock does.
  * "Today" is injectable (`today=` or INVOICEFLOW_TODAY) so deadlines, digests and tests are deterministic.
  * Opportunities are a derived read model: `sync()` can be re-run any time and rebuilds the same answer from the
    cases and the payment ledger. Only the audit events (discount.detected / claimed / missed / voided) are appended.
  * Nothing here decides anything about an invoice. It never approves, routes or pays; recording a payment writes the
    ledger (the prototype's stand-in for the payment run) and the audit log, nothing else.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Optional, Union

from . import config
from .db import Store
from .enterprise import EnterpriseSystems
from .models import Invoice, utcnow
from .normalize import early_payment
from .review import EDIT_ROLES, ReviewError

SCHEMA = """
CREATE TABLE IF NOT EXISTS discount_opportunities(
  case_id TEXT PRIMARY KEY, source TEXT, supplier_id TEXT, supplier_name TEXT, legal_entity TEXT,
  invoice_number TEXT, invoice_date TEXT, currency TEXT, terms_raw TEXT, discount_pct TEXT, discount_days INTEGER,
  net_days INTEGER, deadline TEXT, full_amount TEXT, discounted_amount TEXT, savings TEXT,
  case_state TEXT, route TEXT, reasons_json TEXT, received_at TEXT, review_entered_at TEXT, submitted_at TEXT,
  status TEXT, paid_date TEXT, amount_paid TEXT, realized_savings TEXT, missed_amount TEXT, resolved_at TEXT,
  first_seen TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_discount_status ON discount_opportunities(status, deadline);
"""

CENTS = Decimal("0.01")
OPEN, CLAIMED, MISSED, VOID = "OPEN", "CLAIMED", "MISSED", "VOID"
VOID_STATES = {"REJECTED", "NOT_INVOICE", "DUPLICATE"}
STAGE = {"AWAITING_REVIEW": "Awaiting review", "SUBMITTED": "Submitted, awaiting payment",
         "P2P_ERROR": "P2P error", "MANUAL_RECONCILIATION": "Manual reconciliation", "FAILED": "Failed"}
HISTORY_SEED = config.ENTERPRISE_DATA / "discount_history_seed.json"
NO_TERMS = "no early-payment terms"
_COLS = ["case_id", "source", "supplier_id", "supplier_name", "legal_entity", "invoice_number", "invoice_date",
         "currency", "terms_raw", "discount_pct", "discount_days", "net_days", "deadline", "full_amount",
         "discounted_amount", "savings", "case_state", "route", "reasons_json", "received_at", "review_entered_at",
         "submitted_at", "status", "paid_date", "amount_paid", "realized_savings", "missed_amount", "resolved_at",
         "first_seen", "updated_at"]


# --------------------------------------------------------------------------- small helpers
def today(override: Union[None, str, date] = None) -> date:
    """The date deadlines are measured against: an explicit value, INVOICEFLOW_TODAY, else the (zoned) clock."""
    if override:
        return override if isinstance(override, date) else date.fromisoformat(str(override))
    if pinned := os.environ.get("INVOICEFLOW_TODAY"):
        return date.fromisoformat(pinned)
    if config.DISCOUNT_TZ:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(config.DISCOUNT_TZ)).date()
    return date.today()


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENTS, rounding=ROUND_HALF_UP)


def _dec(value) -> Optional[Decimal]:
    try:
        return None if value in (None, "") else Decimal(str(value))
    except InvalidOperation:
        return None


def _date(value) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def urgency(days_left: int) -> str:
    return "EXPIRES_TODAY" if days_left <= 0 else "SOON" if days_left <= 3 else "OPEN"


def offer(inv: Invoice) -> tuple[Optional[dict], Optional[str]]:
    """The discount on offer for one invoice as plain facts, or (None, why there is none to track)."""
    ep = early_payment(inv)
    if not ep:
        fv = inv.fields.get("early_payment_terms")
        if fv is not None and fv.raw and fv.final is None:
            return None, "the terms mention a discount but no percentage and days could be read"
        return None, NO_TERMS
    if not ep["discount_deadline"]:
        return None, "no invoice date, so the discount deadline cannot be counted"
    total, pct = _dec(inv.val("total")), Decimal(ep["discount_pct"])
    if total is None or total <= 0:
        return None, "no invoice total to apply the discount to"
    base = total if config.DISCOUNT_BASIS != "subtotal" else _dec(inv.val("subtotal"))
    if base is None:
        return None, "no subtotal to apply the discount to"
    savings = money(base * pct / 100)
    return {"terms_raw": inv.f("payment_terms").raw or inv.f("early_payment_terms").raw, "discount_pct": ep["discount_pct"],
            "discount_days": ep["discount_days"], "net_days": ep["net_days"], "deadline": ep["discount_deadline"],
            "invoice_date": inv.val("invoice_date"), "full_amount": str(money(total)),
            "discounted_amount": str(money(total - savings)), "savings": str(savings)}, None


def resolve(opp: dict, case_state: Optional[str], payment: Optional[dict], today_: date) -> dict:
    """Status and amounts for one opportunity. A payment on file decides; otherwise the case state and the clock."""
    savings, full = Decimal(opp["savings"]), Decimal(opp["full_amount"])
    deadline = date.fromisoformat(opp["deadline"])
    base = {"status": OPEN, "paid_date": None, "amount_paid": None, "realized_savings": None, "missed_amount": None}
    if payment:
        paid, amount = date.fromisoformat(payment["paid_date"]), Decimal(payment["amount_paid"])
        base.update(paid_date=payment["paid_date"], amount_paid=str(money(amount)))
        realized = min(max(full - amount, Decimal(0)), savings) if paid <= deadline else Decimal(0)
        if realized >= CENTS:
            return {**base, "status": CLAIMED, "realized_savings": str(money(realized)),
                    "missed_amount": str(money(savings - realized))}
        return {**base, "status": MISSED, "realized_savings": "0.00", "missed_amount": str(money(savings))}
    if case_state in VOID_STATES:
        return {**base, "status": VOID}
    if today_ > deadline:
        return {**base, "status": MISSED, "realized_savings": "0.00", "missed_amount": str(money(savings))}
    return base


def _view(r) -> dict:
    d = dict(r)
    d["reasons"] = json.loads(d.pop("reasons_json") or "[]")
    return d


def decorate(row: dict, today_: date) -> dict:
    """Add the clock-dependent fields (days left, urgency, stage) to a stored opportunity."""
    deadline = date.fromisoformat(row["deadline"])
    left = (deadline - today_).days
    return {**row, "days_left": left, "urgency": urgency(left) if row["status"] == OPEN else None,
            "stage": STAGE.get(row["case_state"], "In processing"),
            "awaiting_review": row["case_state"] == "AWAITING_REVIEW"}


def outcome_date(row: dict) -> Optional[date]:
    """The day an outcome counts for in a weekly report: when it was paid, or the day the discount expired."""
    if row["status"] == CLAIMED:
        return _date(row["paid_date"])
    if row["status"] == MISSED:
        return _date(row["deadline"])
    return None


class Totals:
    """Per-currency running totals over a set of opportunity rows."""

    def __init__(self):
        self.claimed = self.missed = self.open_savings = self.today_savings = Decimal(0)
        self.claimed_n = self.missed_n = self.open_n = self.today_n = 0

    def add(self, row: dict, today_: date) -> None:
        if row["status"] == CLAIMED:
            self.claimed += Decimal(row["realized_savings"]); self.claimed_n += 1
            self.missed += Decimal(row["missed_amount"])             # a partial discount leaves the rest missed
        elif row["status"] == MISSED:
            self.missed += Decimal(row["missed_amount"]); self.missed_n += 1
        elif row["status"] == OPEN:
            self.open_savings += Decimal(row["savings"]); self.open_n += 1
            if (date.fromisoformat(row["deadline"]) - today_).days <= 0:
                self.today_savings += Decimal(row["savings"]); self.today_n += 1

    def out(self) -> dict:
        decided = self.claimed + self.missed
        return {"claimed": str(money(self.claimed)), "missed": str(money(self.missed)),
                "claimed_count": self.claimed_n, "missed_count": self.missed_n,
                "capture_rate": float(self.claimed / decided) if decided else None,
                "open_savings": str(money(self.open_savings)), "open_count": self.open_n,
                "expiring_today_savings": str(money(self.today_savings)), "expiring_today_count": self.today_n}


def aggregate(rows: list[dict], today_: date) -> dict:
    """{'by_currency': {USD: totals}, 'by_supplier': [...]} for any set of opportunity rows."""
    cur: dict[str, Totals] = {}
    sup: dict[tuple, dict] = {}
    for r in rows:
        if r["status"] == VOID:
            continue
        c = r["currency"] or "?"
        cur.setdefault(c, Totals()).add(r, today_)
        if r["status"] in (CLAIMED, MISSED):
            s = sup.setdefault((r["supplier_id"], c), {"supplier_id": r["supplier_id"], "supplier_name": r["supplier_name"],
                                                       "currency": c, "totals": Totals()})
            s["totals"].add(r, today_)
    suppliers = []
    for s in sup.values():
        t = s.pop("totals")
        n = t.claimed_n + t.missed_n
        suppliers.append({**s, "opportunities": n, "claimed_count": t.claimed_n, "missed_count": t.missed_n,
                          "claimed": str(money(t.claimed)), "missed": str(money(t.missed)),
                          "miss_rate": t.missed_n / n if n else None})
    suppliers.sort(key=lambda s: (-Decimal(s["missed"]), s["supplier_id"] or ""))
    return {"by_currency": {c: t.out() for c, t in sorted(cur.items())}, "by_supplier": suppliers}


# --------------------------------------------------------------------------- the service
class DiscountService:
    def __init__(self, store: Store, ent: EnterpriseSystems):
        self.store, self.ent = store, ent
        self.store.conn.executescript(SCHEMA)

    # ---- reading
    def rows(self, status: Optional[str] = None) -> list[dict]:
        sql = "SELECT * FROM discount_opportunities" + (" WHERE status=?" if status else "") + " ORDER BY deadline, case_id"
        return [_view(r) for r in self.store.conn.execute(sql, (status,) if status else ()).fetchall()]

    def row(self, case_id: str) -> Optional[dict]:
        r = self.store.conn.execute("SELECT * FROM discount_opportunities WHERE case_id=?", (case_id,)).fetchone()
        return _view(r) if r else None

    # ---- the read model
    def _timeline(self, case_id: str) -> tuple[Optional[str], Optional[str]]:
        """When the case first needed a human, and when P2P first accepted it (from the audit log)."""
        entered = submitted = None
        for ev in self.store.events(case_id):
            p = ev["payload"]
            if entered is None and ev["type"] == "step.decide.completed" and p.get("state") == "AWAITING_REVIEW":
                entered = ev["ts"]
            if submitted is None and ev["type"] in ("step.submit.completed", "submission.reconciled") and \
                    "SUBMITTED" in (p.get("state"), p.get("result")):
                submitted = ev["ts"]
        return entered, submitted

    def _supplier_name(self, inv: Invoice) -> Optional[str]:
        rec = self.ent.suppliers.get(inv.val("supplier_id")) if inv.val("supplier_id") else None
        return rec["legal_name"] if rec else inv.val("supplier_name")

    def sync(self, today_=None) -> dict:
        """Rebuild the opportunities from the cases and the payment ledger. Idempotent; safe on every read."""
        t = today(today_)
        payments = self.ent.payments.all()
        existing = {r["case_id"]: r for r in self.rows()}
        tracked, skipped = 0, []
        with self.store.transaction():
            for c in self.store.list_cases():
                cid, old, pay = c["id"], existing.get(c["id"]), payments.get(c["id"])
                if old and (old["status"] in (CLAIMED, VOID) or
                            (old["status"] == MISSED and old["paid_date"] == (pay or {}).get("paid_date"))):
                    continue                                    # settled; only an OPEN row, or a late payment, can change
                if old is None or old["status"] == OPEN:
                    case = self.store.get_case(cid)
                    inv = Invoice(**case["invoice"])
                    opp, why = offer(inv)
                    if opp is None:
                        if old:                                  # a reviewer struck the terms out: nothing left to claim
                            self._write(cid, {**old, "status": VOID, "case_state": c["state"],
                                              "updated_at": utcnow()}, old)
                        elif why != NO_TERMS:
                            skipped.append({"case_id": cid, "reason": why})
                        continue
                    facts = {**opp, "source": "case", "supplier_id": inv.val("supplier_id"),
                             "supplier_name": self._supplier_name(inv), "legal_entity": inv.val("legal_entity"),
                             "invoice_number": inv.val("invoice_number"), "currency": inv.val("currency"),
                             "received_at": (inv.source or {}).get("received_at") or case["created_at"]}
                    route, reasons = case["route"], list(inv.route_reasons)
                    entered, submitted = self._timeline(cid)
                else:                                            # MISSED by the clock, and a payment has now been recorded
                    facts, route, reasons = old, old["route"], old["reasons"]
                    entered, submitted = old["review_entered_at"], old["submitted_at"]
                res = resolve(facts, c["state"], pay, t)
                self._write(cid, {**facts, **res, "case_state": c["state"], "route": route,
                                  "reasons_json": json.dumps(reasons), "review_entered_at": entered,
                                  "submitted_at": submitted, "updated_at": utcnow()}, old)
                tracked += 1
            # opportunities that do not belong to a case (the history seed) can still expire
            for r in existing.values():
                if r["source"] != "case" and r["status"] == OPEN:
                    res = resolve(r, None, payments.get(r["case_id"]), t)
                    if res["status"] != OPEN:
                        self._write(r["case_id"], {**r, **res, "updated_at": utcnow()}, r)
        return {"tracked": tracked, "skipped": skipped}

    def _write(self, case_id: str, row: dict, old: Optional[dict]) -> None:
        row = {**row, "case_id": case_id}
        if not row.get("reasons_json"):
            row["reasons_json"] = json.dumps((row.get("reasons") or (old or {}).get("reasons")) or [])
        was = old["status"] if old else None
        row["first_seen"] = (old or {}).get("first_seen") or row.get("first_seen") or utcnow()
        row["resolved_at"] = (utcnow() if row["status"] != OPEN and was != row["status"]
                              else (old or {}).get("resolved_at") or row.get("resolved_at"))
        self.store.conn.execute(
            f"INSERT OR REPLACE INTO discount_opportunities({','.join(_COLS)}) VALUES({','.join('?' * len(_COLS))})",
            tuple(row.get(k) for k in _COLS))
        if row["source"] != "case":
            return
        if old is None:
            self.store.event(case_id, "discount.detected",
                             {"supplier_id": row["supplier_id"], "deadline": row["deadline"], "terms": row["terms_raw"],
                              "full_amount": row["full_amount"], "discounted_amount": row["discounted_amount"],
                              "savings": row["savings"], "currency": row["currency"]})
        if row["status"] != (was or OPEN):
            self.store.event(case_id, f"discount.{row['status'].lower()}",
                             {k: row.get(k) for k in ("supplier_id", "deadline", "savings", "paid_date", "amount_paid",
                                                      "realized_savings", "missed_amount", "currency")})

    # ---- queries
    def queue(self, scope: str = "review", today_=None, sync: bool = True) -> list[dict]:
        """Open discounts, most urgent first: expiring today, then fewest days left, then the biggest saving.

        scope 'review' is the specialist's queue (cases awaiting review); 'all' adds every other unpaid in-flight case."""
        t = today(today_)
        if sync:
            self.sync(t)
        rows = [decorate(r, t) for r in self.rows(OPEN)]
        if scope == "review":
            rows = [r for r in rows if r["awaiting_review"]]
        rows.sort(key=lambda r: (r["days_left"], -float(r["savings"]), r["case_id"]))
        return [{**r, "position": i + 1} for i, r in enumerate(rows)]

    def opportunity(self, case_id: str, today_=None) -> Optional[dict]:
        r = self.row(case_id)
        return decorate(r, today(today_)) if r else None

    def summary(self, today_=None, sync: bool = True) -> dict:
        """Running totals since inception (per currency) and per supplier."""
        t = today(today_)
        if sync:
            self.sync(t)
        return {"as_of": t.isoformat(), **aggregate(self.rows(), t)}

    def period(self, start: date, end: date, today_=None) -> dict:
        """Outcomes that fall in [start, end]: payments made, and discounts that expired, in that window."""
        t = today(today_)
        rows = [r for r in self.rows() if (d := outcome_date(r)) and start <= d <= end]
        return aggregate(rows, t)["by_currency"]

    # ---- payments (the claimed / missed signal)
    def record_payment(self, case_id: str, paid_date: str, user_id: str, amount_paid: Optional[str] = None,
                       today_=None) -> dict:
        user = self.ent.users.get(user_id)
        if not user:
            raise ReviewError(f"unknown user '{user_id}'")
        if user["role"] not in EDIT_ROLES:
            raise ReviewError(f"{user_id} ({user['role']}) may not record payments")
        case = self.store.get_case(case_id)
        if not case:
            raise ReviewError(f"no case {case_id}")
        if case["state"] != "SUBMITTED":
            raise ReviewError(f"{case_id} is {case['state']}; only invoices submitted to P2P can be paid")
        t = today(today_)
        paid = _date(paid_date)
        if paid is None or len(str(paid_date)) != 10:
            raise ReviewError("paid_date must be a calendar date, YYYY-MM-DD")
        if paid > t:
            raise ReviewError(f"paid_date {paid} is in the future")
        inv = Invoice(**case["invoice"])
        invoice_date = _date(inv.val("invoice_date"))
        if invoice_date and paid < invoice_date:
            raise ReviewError(f"paid_date {paid} is before the invoice date {invoice_date}")
        total = _dec(inv.val("total"))
        if amount_paid in (None, ""):
            offered, _ = offer(inv)         # from the invoice itself: the read model may not have seen it yet
            took = offered and paid <= date.fromisoformat(offered["deadline"])
            amount = Decimal(offered["discounted_amount"]) if took else total
        else:
            amount = _dec(amount_paid)
        if amount is None or amount <= 0:
            raise ReviewError("amount_paid must be a positive amount")
        if total is not None and amount > total:
            raise ReviewError(f"amount_paid {amount} is more than the invoice total {total}")
        with self.store.transaction():
            if not self.ent.payments.record(case_id, paid.isoformat(), str(money(amount)), inv.val("currency"),
                                            inv.source.get("p2p_ref"), user_id):
                raise ReviewError(f"{case_id} already has a payment on file")
            self.store.event(case_id, "payment.recorded",
                             {"paid_date": paid.isoformat(), "amount_paid": str(money(amount)),
                              "currency": inv.val("currency")}, actor=user_id, actor_type="human")
            self.sync(t)
        return {"case_id": case_id, "paid_date": paid.isoformat(), "amount_paid": str(money(amount)),
                "discount": self.opportunity(case_id, t)}

    # ---- demo history
    def seed_history(self, path: Optional[Path] = None, today_=None) -> dict:
        """Load past opportunities (and their payments) so running totals and insights have something to say.

        Rows are marked source='history'. Idempotent: existing case ids are left alone."""
        data = json.loads(Path(path or HISTORY_SEED).read_text())
        t = today(today_)
        pays = {p["case_id"]: p for p in data.get("payments", [])}
        added = 0
        with self.store.transaction():
            for p in pays.values():
                self.ent.payments.record(p["case_id"], p["paid_date"], p["amount_paid"], p.get("currency"),
                                         recorded_by="history-seed")
            for o in data["opportunities"]:
                if self.row(o["case_id"]):
                    continue
                opp = {**o, "source": "history", "reasons_json": json.dumps(o.get("reasons", [])),
                       "first_seen": utcnow(), "updated_at": utcnow()}
                res = resolve(opp, o.get("case_state"), self.ent.payments.get(o["case_id"]), t)
                self._write(o["case_id"], {**opp, **res}, None)
                added += 1
        return {"added": added}


