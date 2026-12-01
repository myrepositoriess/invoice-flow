"""Build cases with early-payment terms directly in the store, so a test (or a demo) controls the state, route,
dates and amounts exactly, without running the pipeline."""
from __future__ import annotations

from typing import Optional

from invoiceflow.models import Invoice
from invoiceflow.normalize import normalize


def make_case(app, *, state: str = "AWAITING_REVIEW", route: Optional[str] = "PO_DISCREPANCY",
              terms: Optional[str] = "2/10 Net 30", invoice_date: Optional[str] = "2026-11-29", total: str = "1000.00",
              subtotal: Optional[str] = None, supplier_id: str = "SUP-001", entity: str = "TG-US", currency: str = "USD",
              invoice_number: Optional[str] = None, reasons: tuple = (), received_at: str = "2026-11-30T09:00:00Z") -> str:
    cid = app.store.next_case_id()
    inv = Invoice(case_id=cid, source={"received_at": received_at, "sender": "billing@supplier.example"})
    if terms:
        inv.f("payment_terms").raw, inv.f("payment_terms").confidence = terms, 0.95
    if invoice_date:
        inv.f("invoice_date").raw, inv.f("invoice_date").confidence = invoice_date, 0.95
    inv.f("total").raw, inv.f("total").confidence = total, 0.95
    if subtotal:
        inv.f("subtotal").raw, inv.f("subtotal").confidence = subtotal, 0.95
    normalize(inv)
    for name, value in (("supplier_id", supplier_id), ("legal_entity", entity), ("currency", currency),
                        ("invoice_number", invoice_number or f"INV-{cid}")):
        inv.f(name).normalized = value
    inv.route_reasons = list(reasons)
    app.store.create_case(cid, f"<{cid}@test>", f"sha-{cid}", f"{cid}.pdf", inv.model_dump(mode="json"))
    app.store.update_case(cid, state=state, route=route)
    if state == "AWAITING_REVIEW":
        app.store.event(cid, "step.decide.completed", {"state": "AWAITING_REVIEW", "route": route})
    if state == "SUBMITTED":
        app.store.event(cid, "step.submit.completed", {"state": "SUBMITTED", "p2p_ref": f"P2P-{cid}"})
    return cid
