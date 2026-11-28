"""Routing: turn rule results into exactly one next action.

The decision is a pure function of rule results. No model output feeds it directly: extraction
confidence only matters through the CONF-001 rule, so a confident extraction that breaks a business
rule still goes to a human.
"""
from __future__ import annotations

from .models import RuleResult

ROUTE_BY_CODE = {
    "DUPLICATE_INVOICE": "DUPLICATE",
    "MISSING_FIELD": "NEEDS_CORRECTION", "NO_LINE_ITEMS": "NEEDS_CORRECTION",
    "LOW_CONFIDENCE": "NEEDS_CORRECTION", "LINE_ARITHMETIC": "NEEDS_CORRECTION",
    "SUBTOTAL_MISMATCH": "NEEDS_CORRECTION", "TOTAL_MISMATCH": "NEEDS_CORRECTION",
    "ENTITY_UNRESOLVED": "NEEDS_CORRECTION", "DOC_TYPE_UNCERTAIN": "NEEDS_CORRECTION",
    "SUPPLIER_AMBIGUOUS": "SUPPLIER_RESOLUTION", "SUPPLIER_NOT_FOUND": "SUPPLIER_RESOLUTION",
    "SUPPLIER_INACTIVE": "SUPPLIER_ISSUE", "SUPPLIER_BLOCKED": "SUPPLIER_ISSUE",
    "ENTITY_NOT_AUTHORIZED": "SUPPLIER_ISSUE",
    "PO_NOT_FOUND": "PO_DISCREPANCY", "PO_CLOSED": "PO_DISCREPANCY", "PO_SUPPLIER_MISMATCH": "PO_DISCREPANCY",
    "PO_ENTITY_MISMATCH": "PO_DISCREPANCY", "PO_CURRENCY_MISMATCH": "PO_DISCREPANCY",
    "PO_LINE_UNMATCHED": "PO_DISCREPANCY", "PRICE_VARIANCE": "PO_DISCREPANCY", "QTY_EXCEEDS_PO": "PO_DISCREPANCY",
    "PO_BALANCE_EXCEEDED": "PO_DISCREPANCY",
    "NONPO_APPROVAL_REQUIRED": "NONPO_APPROVAL", "CURRENCY_UNEXPECTED": "NONPO_APPROVAL",
}

# Most fundamental problem first: no point approving a price variance on an invoice whose total is unreadable.
PRIORITY = ["DUPLICATE", "NEEDS_CORRECTION", "SUPPLIER_RESOLUTION", "SUPPLIER_ISSUE", "PO_DISCREPANCY",
            "NONPO_APPROVAL"]


def decide(results: list[RuleResult], human_touched: bool = False) -> tuple[str, list[str]]:
    """AUTO_SUBMIT is reserved for true straight-through processing (no human input at all), so the
    STP metric can't be inflated by invoices a reviewer had to fix or approve."""
    open_ = [r for r in results if r.outcome in ("review", "fail")]
    if not open_:
        if human_touched or any(r.outcome == "overridden" for r in results):
            return "SUBMIT_AFTER_REVIEW", []
        return "AUTO_SUBMIT", []
    routes = {ROUTE_BY_CODE.get(r.code or "", "NEEDS_CORRECTION") for r in open_}
    route = next(p for p in PRIORITY if p in routes)
    return route, sorted({r.code for r in open_ if r.code})
