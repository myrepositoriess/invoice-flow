"""REST endpoints for early-payment discounts (the "Early payment" tab in web/ and anything else that wants them).

Reads are open like the other UI reads; recording a payment needs an editing role, regenerating insights or sending
a digest by hand needs the AP manager (the same X-User stub as the rest of the API). Interface layer only: the
rules, amounts and verification live in discounts.py, discount_insights.py and discount_digest.py.
"""
from __future__ import annotations

from datetime import date
from typing import Callable, Optional

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from .app import App
from .discounts import aggregate, decorate, today
from .review import ReviewError
from .rules.engine import ROLE_RANK


class PaymentIn(BaseModel):
    paid_date: str                      # YYYY-MM-DD
    amount_paid: Optional[str] = None   # default: the discounted amount if paid inside the window, else the full total
    today: Optional[str] = None         # demo / test clock


class DigestRunIn(BaseModel):
    kind: str                           # daily | weekly
    today: Optional[str] = None
    force: bool = False


class RefreshIn(BaseModel):
    today: Optional[str] = None


def _day(value: Optional[str]) -> date:
    try:
        return today(value)
    except ValueError:
        raise HTTPException(400, "today must be YYYY-MM-DD")


def register(api: FastAPI, app: App, user: Callable) -> None:
    def manager(u: str) -> str:
        if ROLE_RANK.get(app.ent.users.get(u)["role"], 0) < ROLE_RANK["ap_manager"]:
            raise HTTPException(403, f"{u} is not an AP manager")
        return u

    @api.get("/discounts/queue", tags=["discounts"],
             summary="Open early-payment discounts, most urgent first (scope: review | all)")
    def queue(scope: str = "review", today: Optional[str] = None):
        if scope not in ("review", "all"):
            raise HTTPException(400, "scope must be review or all")
        t = _day(today)
        items = app.discounts.queue(scope, t)
        return {"as_of": t.isoformat(), "scope": scope, "count": len(items), "items": items,
                "totals": aggregate(items, t)["by_currency"]}

    @api.get("/discounts/summary", tags=["discounts"], summary="Running totals claimed and missed, by currency and supplier")
    def summary(today: Optional[str] = None):
        return app.discounts.summary(_day(today))

    @api.get("/discounts/opportunities", tags=["discounts"], summary="Every tracked opportunity (any status)")
    def opportunities(status: Optional[str] = None, today: Optional[str] = None):
        t = _day(today)
        app.discounts.sync(t)
        rows = app.discounts.rows(status.upper() if status else None)
        return [decorate(r, t) for r in rows]

    @api.get("/cases/{case_id}/discount", tags=["discounts"])
    def case_discount(case_id: str, today: Optional[str] = None):
        t = _day(today)
        app.discounts.sync(t)
        row = app.discounts.opportunity(case_id, t)
        if not row:
            raise HTTPException(404, "no early-payment discount on this case")
        return row

    @api.post("/cases/{case_id}/payment", tags=["discounts"],
              summary="Record the payment made for a submitted invoice (decides claimed vs missed)")
    def pay(case_id: str, body: PaymentIn, u: str = Depends(user)):
        try:
            return app.discounts.record_payment(case_id, body.paid_date, u, body.amount_paid, today_=body.today)
        except ValueError:
            raise HTTPException(400, "today must be YYYY-MM-DD")
        except ReviewError as e:
            raise HTTPException(409, str(e))

    @api.get("/discounts/insights", tags=["discounts"], summary="Pattern insights for a week (default: this week)")
    def insights(week: Optional[str] = None, today: Optional[str] = None):
        key = week or app.insights.week_key(_day(today))
        rec = app.insights.get(key)
        return {**(rec or {"week_key": key, "insights": None, "notes": [], "source": None}),
                "available_weeks": app.insights.weeks()}

    @api.post("/discounts/insights/refresh", tags=["discounts"], summary="AP manager: regenerate this week's insights")
    def refresh(body: RefreshIn, u: str = Depends(user)):
        manager(u)
        return app.insights.generate(_day(body.today), force=True)

    @api.get("/discounts/digests/preview", tags=["discounts"], summary="The Slack digest as it would be sent now")
    def preview(kind: str = "daily", today: Optional[str] = None):
        t = _day(today)
        if kind not in ("daily", "weekly"):
            raise HTTPException(400, "kind must be daily or weekly")
        digest = app.digests.build_daily(t) if kind == "daily" else app.digests.build_weekly(t)
        return digest or {"digest": kind, "period": t.isoformat(), "empty": True}

    @api.post("/discounts/digests/run", tags=["discounts"],
              summary="AP manager: send a digest now (once per period unless force)")
    def run_digest(body: DigestRunIn, u: str = Depends(user)):
        manager(u)
        if body.kind not in ("daily", "weekly"):
            raise HTTPException(400, "kind must be daily or weekly")
        t = _day(body.today)
        out = app.digests.daily(t, body.force) if body.kind == "daily" else app.digests.weekly(t, body.force)
        return {**out, "delivery": app.notifications.drain() if app.notifications else None}

    @api.post("/discounts/seed-history", tags=["discounts"],
              summary="Demo control: load past discount outcomes so totals and insights have data")
    def seed_history(today: Optional[str] = None):
        return app.discounts.seed_history(today_=_day(today))
