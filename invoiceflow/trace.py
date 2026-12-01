"""Field-level lineage: answer "where did this number in P2P come from?" for any field."""
from __future__ import annotations

from .db import Store
from .models import FieldValue, Invoice


# Which rules read which field (kept next to trace so a reviewer sees every check a value went through).
FIELD_RULES = {
    "total": {"MATH-003"}, "subtotal": {"MATH-002", "MATH-003", "PO-004"}, "tax": {"MATH-003"},
    "discount": {"MATH-003"}, "shipping": {"MATH-003"},
    "amount": {"MATH-001", "MATH-002"}, "quantity": {"MATH-001", "PO-003"}, "unit_price": {"MATH-001", "PO-003"},
    "description": {"PO-002"},
    "supplier_id": {"SUP-001", "SUP-002", "SUP-003", "DUP-001", "PO-001"},
    "legal_entity": {"ENT-001", "SUP-003", "DUP-001", "PO-001"},
    "invoice_number": {"DUP-001"}, "po_number": {"PO-001", "PO-002", "PO-003", "PO-004", "NONPO-001"},
    "currency": {"PO-001", "CUR-001"}, "payment_terms": {"SUP-004"}, "early_payment_terms": {"SUP-005"},
}


def _layers(fv: FieldValue) -> dict:
    return {
        "final_value": fv.final,
        "provenance": fv.provenance,
        "1_document": {"raw_text": fv.raw, "evidence": fv.evidence.model_dump() if fv.evidence else None},
        "2_extracted": {"value": fv.extracted, "extractor": fv.extractor, "confidence": fv.confidence},
        "3_normalized": {"value": fv.normalized, "note": fv.normalization_note},
        "4_enterprise": fv.enterprise.model_dump() if fv.enterprise else None,
        "5_human": fv.correction.model_dump() if fv.correction else None,
    }


def trace_field(store: Store, case_id: str, field: str) -> dict:
    case = store.get_case(case_id)
    inv = Invoice(**case["invoice"])
    if field.startswith("lines["):
        idx, attr = int(field[6:field.index("]")]), field.split(".")[1]
        fv = inv.lines[idx - 1].field(attr)
    else:
        if field not in inv.fields:
            return {"case_id": case_id, "field": field, "error": "field not present"}
        fv = inv.fields[field]
    base = field.split(".")[-1] if field.startswith("lines[") else field
    wanted = FIELD_RULES.get(base, set()) | {"CONF-001", "REQ-001"}
    rules = [{"rule": f"{r.rule_id}@{r.rule_version}", "outcome": r.outcome, "code": r.code, "message": r.message}
             for r in inv.validation if r.rule_id in wanted]
    sent = None
    for run in reversed(store.step_runs(case_id)):
        if run["step"] in ("submit", "reconcile") and run["output"] and run["output"].get("p2p_ref"):
            sent = run["output"]["p2p_ref"]
            break
    return {"case_id": case_id, "field": field, **_layers(fv), "related_rule_results": rules,
            "submitted_as": sent, "ruleset_version": inv.ruleset_version}
