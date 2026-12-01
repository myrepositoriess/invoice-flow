"""Read-mostly endpoints for the reviewer UI (web/), plus a few demo controls.

Interface layer only: everything here reads the store, the enterprise mocks, the rule registry and the eval
reports, or calls the same public App operations the CLI uses (ingest + run, P2P fault injection). Nothing
here validates, routes, approves or submits; those stay in the review service and the workflow.
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, decision, rules
from .app import App
from .models import Invoice
from .rules.engine import ROLE_RANK
from .trace import FIELD_RULES

WEB_DIR = config.ROOT / "web"
CORPORA = {
    "sample_inv": {"inbox": config.ROOT / "sample_inv" / "inbox", "labels": config.ROOT / "sample_inv" / "labels.json",
                   "plan": config.ROOT / "sample_inv" / "eval_plan.json",
                   "title": "Incoming correspondence (demo cases)"},
    "demo": {"inbox": config.ROOT / "data" / "inbox", "labels": config.ROOT / "data" / "demo" / "labels.json",
             "plan": None, "title": "Unit-test fixture set (data/demo)"},
}
UPLOAD_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}


class CorpusIngestIn(BaseModel):
    corpus: str
    file: str
    inject_faults: bool = True


class UploadIn(BaseModel):
    filename: str
    content_base64: str
    sender: str = "upload@reviewer.example"
    subject: str = ""


class FaultIn(BaseModel):
    kind: str            # drop_response | unavailable | timeout ... (see MockP2P)
    match: str           # normalized invoice number, e.g. NW89135
    times: int = 1


def _json(path: Optional[Path]):
    return json.loads(path.read_text()) if path and path.exists() else None


def _key(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def case_summary(app: App, c: dict) -> dict:
    full = app.store.get_case(c["id"])
    inv = Invoice(**full["invoice"])
    fv = lambda k: inv.fields.get(k)
    doc_conf = [f.confidence for k, f in inv.fields.items() if f.raw is not None]
    p2p_ref, extractor, fallback = None, None, False
    for run in app.store.step_runs(c["id"]):
        out = run.get("output") or {}
        if run["step"] in ("submit", "reconcile") and out.get("p2p_ref"):
            p2p_ref = out["p2p_ref"]
        if run["step"] == "extract" and out:
            extractor = out.get("extractor")
            fallback = any(str(w).startswith("fallback:") for w in out.get("warnings", []))
    cand = next((s for s in inv.supplier_candidates if s.supplier_id == inv.val("supplier_id")), None)
    return {
        **{k: full[k] for k in ("id", "filename", "state", "route", "next_step", "generation", "created_at", "updated_at")},
        "invoice_number": inv.val("invoice_number"), "supplier_id": inv.val("supplier_id"),
        "supplier_name": cand.legal_name if cand else (fv("supplier_name").final if fv("supplier_name") else None),
        "legal_entity": inv.val("legal_entity"), "currency": inv.val("currency"),
        "total": None if inv.val("total") is None else str(inv.val("total")), "po_number": inv.val("po_number"),
        "document_type": inv.document_type, "route_reasons": inv.route_reasons,
        "open_codes": [r.code for r in inv.open_issues()], "approvals": len(inv.approvals),
        "human_touched": any(f.correction for f in inv.fields.values()) or bool(inv.approvals),
        "min_confidence": min(doc_conf) if doc_conf else None, "p2p_ref": p2p_ref,
        "extractor": extractor, "extractor_fell_back": fallback,
        "sender": inv.source.get("sender"), "received_at": inv.source.get("received_at"),
        "text_method": inv.source.get("text_method"),
    }


def register(api: FastAPI, app: App) -> None:
    @api.get("/ui-config", tags=["ui"])
    def ui_config():
        return {
            "users": list(app.ent.users.users.values()), "role_rank": ROLE_RANK,
            "legal_entities": app.ent.org.entities, "ruleset_version": rules.ruleset_version(),
            "extractor": f"{app.workflow.extractor.name}@{app.workflow.extractor.version}",
            "max_submit_attempts": config.MAX_SUBMIT_ATTEMPTS,
            "thresholds": {"confidence": config.CONFIDENCE_THRESHOLD, "rounding": str(config.ROUNDING_TOLERANCE),
                           "line": str(config.LINE_TOLERANCE), "price_variance": str(config.PRICE_VARIANCE_TOLERANCE)},
            "route_by_code": decision.ROUTE_BY_CODE, "route_priority": decision.PRIORITY, "field_rules":
                {k: sorted(v) for k, v in FIELD_RULES.items()},
        }

    @api.get("/rules", tags=["ui"])
    def rule_catalog():
        return [{"id": r.id, "version": r.version, "description": r.description} for r in rules.engine.REGISTRY]

    @api.get("/cases-summary", tags=["ui"])
    def cases_summary():
        return [case_summary(app, c) for c in app.store.list_cases()]

    @api.get("/cases/{case_id}/text", tags=["ui"])
    def case_text(case_id: str):
        c = app.store.get_case(case_id)
        if not c:
            raise HTTPException(404)
        path = app.var / "text" / f"{c['attachment_sha']}.json"
        if not path.exists():
            raise HTTPException(404, "document not read yet")
        return json.loads(path.read_text())

    @api.get("/cases/{case_id}/original", tags=["ui"], response_class=FileResponse)
    def case_original(case_id: str):
        c = app.store.get_case(case_id)
        if not c:
            raise HTTPException(404)
        path = Path(c["invoice"]["source"]["blob_path"])
        if not path.exists() or path.resolve().parent != (app.var / "blobs").resolve():
            raise HTTPException(404)
        return FileResponse(path, filename=c["filename"], content_disposition_type="inline")

    @api.get("/events", tags=["ui"])
    def all_events(limit: int = 500):
        return app.store.events()[-limit:]

    @api.get("/notifications", tags=["ui"])
    def notifications(status: Optional[str] = None):
        return app.notifications.list(status) if app.notifications else []

    @api.get("/enterprise/suppliers", tags=["ui"])
    def suppliers():
        return app.ent.suppliers.all()

    @api.get("/enterprise/purchase-orders", tags=["ui"])
    def purchase_orders():
        rows = app.ent.conn.execute("SELECT po_number FROM purchase_orders ORDER BY po_number").fetchall()
        return [app.ent.pos.get(r["po_number"]) for r in rows]

    @api.get("/enterprise/registry", tags=["ui"])
    def registry():
        return [dict(r) for r in app.ent.conn.execute("SELECT * FROM registry ORDER BY updated_at")]

    @api.get("/p2p/faults", tags=["ui"])
    def faults():
        return [dict(r) for r in app.ent.conn.execute("SELECT kind, match, remaining FROM p2p_faults WHERE remaining>0")]

    @api.post("/p2p/faults", tags=["ui"], summary="Demo control: queue a fault in the mock P2P")
    def add_fault(body: FaultIn):
        app.ent.p2p.inject_fault(body.kind, _key(body.match), body.times)
        return {"ok": True}

    @api.get("/corpus", tags=["ui"])
    def corpus():
        seen = {r["message_id"] for r in app.store.conn.execute("SELECT message_id FROM emails")}
        out = []
        for name, spec in CORPORA.items():
            labels = _json(spec["labels"]) or {"documents": {}, "emails": {}}
            plan = (_json(spec["plan"]) or {}).get("cases", {})
            items = []
            for f in sorted(spec["inbox"].glob("*.json")):
                email = json.loads(f.read_text())
                docs = []
                for a in email.get("attachments", []):
                    lab = labels["documents"].get(a["filename"], {})
                    tc = lab.get("tc")
                    docs.append({"filename": a["filename"], "tc": tc, "expected_route": plan.get(tc, {}).get(
                        "expected_route", lab.get("expected_route")), "note": lab.get("note"), "fault": lab.get("fault"),
                        "req": plan.get(tc, {}).get("req", [])})
                items.append({"file": f.name, "message_id": email["message_id"], "subject": email.get("subject"),
                              "sender": email.get("from"), "documents": docs, "received": email["message_id"] in seen,
                              "expected_email": labels.get("emails", {}).get(f.name)})
            out.append({"corpus": name, "title": spec["title"], "items": items})
        return out

    @api.post("/corpus/ingest", tags=["ui"], summary="Demo control: deliver one sample email, then run the worker")
    def corpus_ingest(body: CorpusIngestIn):
        spec = CORPORA.get(body.corpus)
        path = (spec["inbox"] / body.file) if spec else None
        if not path or path.parent != spec["inbox"] or not path.exists():
            raise HTTPException(404, "unknown sample")
        email = json.loads(path.read_text())
        if body.inject_faults:
            labels = _json(spec["labels"]) or {"documents": {}}
            for a in email.get("attachments", []):
                lab = labels["documents"].get(a["filename"], {})
                if lab.get("fault"):
                    app.ent.p2p.inject_fault(lab["fault"], _key(lab["fields"].get("invoice_number")))
        r = app.ingest(email)
        app.run(ignore_schedule=True)
        return r

    @api.post("/documents", tags=["ui"], summary="Demo control: upload one document as if it arrived by email")
    def upload(body: UploadIn):
        name = Path(body.filename).name
        if Path(name).suffix.lower() not in UPLOAD_SUFFIXES:
            raise HTTPException(400, f"unsupported file type; use one of {sorted(UPLOAD_SUFFIXES)}")
        data = base64.b64decode(body.content_base64)
        if len(data) > 10_000_000:
            raise HTTPException(413, "file too large")
        up = app.var / "uploads"
        up.mkdir(exist_ok=True)
        dest = up / re.sub(r"[^A-Za-z0-9._-]", "_", name)
        dest.write_bytes(data)
        import hashlib
        mid = f"<upload-{hashlib.sha256(data).hexdigest()[:16]}@reviewer.example>"
        r = app.ingest({"message_id": mid, "from": body.sender, "subject": body.subject or name, "body": "",
                        "received_at": "", "attachments": [{"filename": name, "path": str(dest)}]})
        app.run(ignore_schedule=True)
        return r

    @api.get("/evaluation", tags=["ui"], summary="Saved evaluation reports (python -m invoiceflow eval ...)")
    def evaluation():
        out = []
        for p in sorted((config.ROOT / "reports").glob("eval*.json")):
            r = json.loads(p.read_text())
            out.append({"name": p.stem, "corpus": r.get("corpus"), "extractor": r.get("extractor"),
                        "ruleset": r.get("ruleset"), "metrics": r.get("metrics"), "gates": r.get("gates"),
                        "changes": r.get("changes"), "documents": r.get("documents"),
                        "modified": p.stat().st_mtime})
        return out

    if WEB_DIR.exists():
        api.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

        @api.get("/", include_in_schema=False)
        def root():
            return RedirectResponse("/ui/")
