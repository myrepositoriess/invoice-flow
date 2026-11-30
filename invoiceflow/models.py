"""Canonical invoice model.

Every field keeps its full lineage as separate layers, so nothing silently overwrites anything:

    raw (as printed) -> extracted (extractor output) -> normalized (deterministic parse)
                     -> enterprise (authoritative system value) -> correction (named human)

`FieldValue.final` applies the precedence: human correction > enterprise > normalized document value.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Evidence(BaseModel):
    document_sha: str
    filename: str
    page: int                      # 1-based
    snippet: str                   # verbatim line from the document text
    start: Optional[int] = None    # char offset of snippet within the page text
    end: Optional[int] = None
    text_method: str               # text_layer | ocr


class EnterpriseValue(BaseModel):
    value: Any
    source: str                    # e.g. "supplier_master:SUP-001.payment_terms"


class Correction(BaseModel):
    value: Any
    by: str
    role: str
    reason: str
    at: str = Field(default_factory=utcnow)


class FieldValue(BaseModel):
    raw: Optional[str] = None
    extracted: Any = None
    extractor: Optional[str] = None
    confidence: float = 0.0
    evidence: Optional[Evidence] = None
    normalized: Any = None
    normalization_note: Optional[str] = None
    enterprise: Optional[EnterpriseValue] = None
    correction: Optional[Correction] = None

    @property
    def final(self) -> Any:
        if self.correction is not None:
            return self.correction.value
        if self.enterprise is not None:
            return self.enterprise.value
        return self.normalized

    @property
    def provenance(self) -> str:
        if self.correction is not None:
            return "human"
        if self.enterprise is not None:
            return "enterprise"
        if self.normalized is not None:
            return "document"
        return "missing"


class LineItem(BaseModel):
    index: int
    description: FieldValue = Field(default_factory=FieldValue)
    quantity: FieldValue = Field(default_factory=FieldValue)
    unit_price: FieldValue = Field(default_factory=FieldValue)
    amount: FieldValue = Field(default_factory=FieldValue)
    po_line: Optional[str] = None
    po_match: Optional[dict] = None    # {line, score, method, candidates}

    def field(self, name: str) -> FieldValue:
        return getattr(self, name)


class SupplierCandidate(BaseModel):
    supplier_id: str
    legal_name: str
    status: str
    score: float
    method: str
    reasons: list[str] = []


Outcome = Literal["pass", "info", "review", "fail", "overridden"]


class RuleResult(BaseModel):
    rule_id: str
    rule_version: str
    outcome: Outcome
    code: Optional[str] = None
    message: str
    details: dict = {}
    overridable_by: Optional[str] = None   # minimum role that may approve the exception
    override: Optional[dict] = None


class Approval(BaseModel):
    code: str
    by: str
    role: str
    reason: str
    at: str = Field(default_factory=utcnow)
    # Fingerprint of the exception and every final invoice value at the moment of approval
    # (rules.engine.approval_basis). The approval only counts while the invoice still matches it.
    basis: Optional[str] = None


HEADER_FIELDS = [
    "supplier_name", "supplier_tax_id", "supplier_id", "invoice_number", "invoice_date",
    "due_date", "po_number", "bill_to", "legal_entity", "currency", "payment_terms",
    "subtotal", "discount", "shipping", "tax", "total",
]
LINE_FIELDS = ["description", "quantity", "unit_price", "amount"]


class Invoice(BaseModel):
    case_id: str
    source: dict = {}
    document_type: Optional[str] = None
    fields: dict[str, FieldValue] = {}
    lines: list[LineItem] = []
    supplier_candidates: list[SupplierCandidate] = []
    entity_candidates: list[dict] = []
    po_snapshot: Optional[dict] = None
    approvals: list[Approval] = []
    validation: list[RuleResult] = []
    ruleset_version: Optional[str] = None
    route: Optional[str] = None
    route_reasons: list[str] = []

    def f(self, name: str) -> FieldValue:
        if name not in self.fields:
            self.fields[name] = FieldValue()
        return self.fields[name]

    def val(self, name: str) -> Any:
        fv = self.fields.get(name)
        return fv.final if fv else None

    def open_issues(self) -> list[RuleResult]:
        return [r for r in self.validation if r.outcome in ("review", "fail")]
