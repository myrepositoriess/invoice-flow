"""A small, explicit rules engine.

Each rule is a plain Python function with an id and a semantic version, registered with @rule.
Rules only read the invoice and enterprise data and return RuleResults; they never mutate anything.
The ruleset version (a hash of every rule id+version) is stamped on every validation run, so any
decision can be replayed against the exact rule versions that produced it.

Outcomes:
  pass        rule satisfied
  info        satisfied, but worth showing the reviewer (e.g. rounding difference within tolerance)
  review      exception a person with role >= `overridable_by` may approve
  fail        exception nobody may approve; the data must change (correction, new PO...) or be rejected
  overridden  a `review` exception that an authorised person approved (the approval is attached)
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Callable, Optional

from ..enterprise import EnterpriseSystems
from ..models import HEADER_FIELDS, Invoice, RuleResult

ROLE_RANK = {"viewer": 0, "ap_specialist": 1, "ap_manager": 2}


@dataclass
class Ctx:
    inv: Invoice
    ent: EnterpriseSystems
    case_id: str


@dataclass
class Rule:
    id: str
    version: str
    description: str
    fn: Callable[[Ctx], list[RuleResult]]


REGISTRY: list[Rule] = []


def rule(id: str, version: str, description: str):
    def deco(fn):
        REGISTRY.append(Rule(id, version, description, fn))
        return fn
    return deco


def ruleset_version() -> str:
    h = hashlib.sha256("|".join(f"{r.id}@{r.version}" for r in REGISTRY).encode()).hexdigest()
    return f"rs-{h[:10]}"


def ok(message: str, **details) -> RuleResult:
    return RuleResult(rule_id="", rule_version="", outcome="pass", message=message, details=details)


def info(code: str, message: str, **details) -> RuleResult:
    return RuleResult(rule_id="", rule_version="", outcome="info", code=code, message=message, details=details)


def review(code: str, message: str, overridable_by: str, **details) -> RuleResult:
    return RuleResult(rule_id="", rule_version="", outcome="review", code=code, message=message,
                      overridable_by=overridable_by, details=details)


def fail(code: str, message: str, **details) -> RuleResult:
    return RuleResult(rule_id="", rule_version="", outcome="fail", code=code, message=message, details=details)


def can_approve(role: str, required: Optional[str]) -> bool:
    return required is not None and ROLE_RANK.get(role, -1) >= ROLE_RANK[required]


LINE_ATTRS = ("description", "quantity", "unit_price", "amount")


def approval_basis(inv: Invoice, res: RuleResult) -> str:
    """Fingerprint of exactly what an approver signed off: the exception (rule version, code, details)
    plus every final header and line value. Any later change to the invoice, whether a correction,
    a different supplier or PO, or new enterprise data, produces a different fingerprint, so the old
    approval stops applying and the exception goes back to an authorised person."""
    snapshot = {
        "rule": f"{res.rule_id}@{res.rule_version}",
        "code": res.code,
        "details": res.details,
        "fields": {k: inv.val(k) for k in HEADER_FIELDS},
        "lines": [{"po_line": li.po_line, **{a: li.field(a).final for a in LINE_ATTRS}} for li in inv.lines],
    }
    # Early-payment terms are part of what an approver saw, but are added only when present so that the
    # fingerprints of approvals recorded before this field existed stay valid.
    if (early := inv.val("early_payment_terms")) is not None:
        snapshot["fields"]["early_payment_terms"] = early
    blob = json.dumps(snapshot, sort_keys=True, default=str)
    return "ab-" + hashlib.sha256(blob.encode()).hexdigest()[:16]


def evaluate(inv: Invoice, ent: EnterpriseSystems, case_id: str) -> list[RuleResult]:
    ctx = Ctx(inv, ent, case_id)
    results: list[RuleResult] = []
    for r in REGISTRY:
        for res in r.fn(ctx) or []:
            res.rule_id, res.rule_version = r.id, r.version
            results.append(res)
    # Apply recorded human approvals: only to exceptions that permit it, only by a sufficient role,
    # and only while the invoice is still exactly what the approver saw (same fingerprint).
    for res in results:
        if res.outcome != "review":
            continue
        approvals = [a for a in inv.approvals if a.code == res.code and can_approve(a.role, res.overridable_by)]
        if not approvals:
            continue
        basis = approval_basis(inv, res)
        appr = next((a for a in reversed(approvals) if a.basis == basis), None)
        if appr:
            res.outcome = "overridden"
            res.override = appr.model_dump()
        else:
            last = approvals[-1]
            res.message += (f" (approval by {last.by} at {last.at} no longer applies: "
                            f"the invoice changed after it was approved)")
    return results
