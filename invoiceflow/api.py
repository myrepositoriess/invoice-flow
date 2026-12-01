"""REST API (FastAPI). The review endpoints are what a reviewer UI would call.

Auth is stubbed with an `X-User` header resolved against the user directory; in production this is
the corporate IdP (OIDC) and the role comes from a signed token, never from the request body.
"""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from .app import App, build_app
from .models import Invoice
from .review import ReviewError


class EmailIn(BaseModel):
    message_id: str
    sender: str = ""
    subject: str = ""
    body: str = ""
    received_at: str = ""
    attachments: list[dict] = []     # [{filename, path}] (prototype: paths on the server)


class CorrectionIn(BaseModel):
    field: str
    value: str
    reason: str
    line: Optional[int] = None


class ApprovalIn(BaseModel):
    code: str
    reason: str


class SupplierIn(BaseModel):
    supplier_id: str
    reason: str


class ReasonIn(BaseModel):
    reason: str
    fields: Optional[list[str]] = None


def create_api(app: Optional[App] = None) -> FastAPI:
    app = app or build_app()
    api = FastAPI(title="Invoice Flow", version="0.1.0",
                  description="AI-assisted invoice processing prototype. AI proposes, rules decide, humans authorize.")

    def user(x_user: str = Header(..., description="user id, e.g. alice / bob")) -> str:
        if not app.ent.users.get(x_user):
            raise HTTPException(401, "unknown user")
        return x_user

    def guard(fn):
        try:
            result = fn()
        except ReviewError as e:
            raise HTTPException(409, str(e))
        app.run()
        return result

    @api.post("/emails", summary="Webhook from the mailbox connector (at-least-once delivery)")
    def ingest(e: EmailIn):
        r = app.ingest({"message_id": e.message_id, "from": e.sender, "subject": e.subject, "body": e.body,
                        "received_at": e.received_at, "attachments": e.attachments})
        app.run()
        return r

    @api.post("/worker/run")
    def run(ignore_schedule: bool = False):
        return {"jobs_run": app.run(ignore_schedule=ignore_schedule)}

    @api.get("/cases")
    def cases(state: Optional[str] = None):
        return [c for c in app.store.list_cases() if not state or c["state"] == state]

    @api.get("/review-queue")
    def queue():
        out = []
        for c in app.store.list_cases():
            if c["state"] == "AWAITING_REVIEW":
                inv = Invoice(**app.store.get_case(c["id"])["invoice"])
                out.append({"case_id": c["id"], "route": c["route"], "issues": [
                    {"code": r.code, "outcome": r.outcome, "message": r.message, "approvable_by": r.overridable_by}
                    for r in inv.open_issues()]})
        return out

    @api.get("/cases/{case_id}")
    def case(case_id: str):
        c = app.store.get_case(case_id)
        if not c:
            raise HTTPException(404)
        return c

    @api.get("/cases/{case_id}/events")
    def case_events(case_id: str):
        return app.store.events(case_id)

    @api.get("/cases/{case_id}/steps")
    def case_steps(case_id: str):
        return app.store.step_runs(case_id)

    @api.get("/cases/{case_id}/trace/{field}")
    def trace(case_id: str, field: str):
        return app.trace(case_id, field)

    @api.get("/cases/{case_id}/document", summary="Original document location (prototype: server path)")
    def document(case_id: str):
        c = app.store.get_case(case_id)
        return {"blob_path": c["invoice"]["source"]["blob_path"], "sha256": c["attachment_sha"]}

    @api.post("/cases/{case_id}/corrections")
    def correct(case_id: str, body: CorrectionIn, u: str = Depends(user)):
        return guard(lambda: app.review.correct_field(case_id, body.field, body.value, u, body.reason, body.line))

    @api.post("/cases/{case_id}/verify")
    def verify(case_id: str, body: ReasonIn, u: str = Depends(user)):
        return guard(lambda: app.review.verify_fields(case_id, u, body.reason, body.fields))

    @api.post("/cases/{case_id}/supplier")
    def supplier(case_id: str, body: SupplierIn, u: str = Depends(user)):
        return guard(lambda: app.review.resolve_supplier(case_id, body.supplier_id, u, body.reason))

    @api.post("/cases/{case_id}/approvals")
    def approve(case_id: str, body: ApprovalIn, u: str = Depends(user)):
        return guard(lambda: app.review.approve(case_id, body.code, u, body.reason))

    @api.post("/cases/{case_id}/retry-submission", summary="AP manager retry after a lost P2P reply (P2P_ERROR)")
    def retry_submission(case_id: str, body: ReasonIn, u: str = Depends(user)):
        return guard(lambda: app.review.retry_submission(case_id, u, body.reason))

    @api.post("/cases/{case_id}/reject")
    def reject(case_id: str, body: ReasonIn, u: str = Depends(user)):
        return guard(lambda: app.review.reject(case_id, u, body.reason))

    @api.get("/p2p/invoices", summary="Mock P2P contents (for inspection)")
    def p2p():
        return app.ent.p2p.all_invoices()

    from .ui_routes import register as register_ui  # reviewer UI (web/) and its read endpoints
    register_ui(api, app)
    from .discount_routes import register as register_discounts  # early-payment discounts tab and its endpoints
    register_discounts(api, app, user)
    return api
