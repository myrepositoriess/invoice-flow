"""Human-in-the-loop actions.

Every action:
  1. authenticates the actor against the user directory and checks the role
  2. validates the new value with the same parsers the pipeline uses (no free-text money or dates)
  3. writes a correction/approval layer, never overwriting the extracted or enterprise value
  4. appends an audit event with before/after, reviewer, role and reason
  5. resumes the workflow from the earliest step the change affects, reusing everything before it
  Steps 3 to 5 commit as one transaction: the audit log never records an action that didn't take effect.

AI never calls these: there is no AI identity in the user directory, so it cannot approve anything.
"""
from __future__ import annotations

import functools
from decimal import Decimal
from typing import Any, Optional

from .db import Store
from .enterprise import EnterpriseSystems
from .models import Approval, Correction, Invoice
from .normalize import ISO_CURRENCIES, find_early_payment, parse_date, parse_number
from .rules.engine import approval_basis, can_approve
from .workflow import Workflow

EDIT_ROLES = {"ap_specialist", "ap_manager"}
MONEY = {"subtotal", "discount", "shipping", "tax", "total", "amount", "unit_price"}
NUMBER = {"quantity"}
DATES = {"invoice_date", "due_date"}
# Which step to resume from when a field changes: identity/linking fields need re-enrichment,
# everything else only needs re-validation. Extraction and normalisation are never repeated.
ENRICH_FIELDS = {"supplier_name", "supplier_tax_id", "supplier_id", "po_number", "bill_to", "legal_entity",
                 "currency", "description"}


class ReviewError(Exception):
    pass


def _atomic(method):
    """Run a review action in one store transaction (any ReviewError rolls back everything it wrote)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.store.transaction():
            return method(self, *args, **kwargs)
    return wrapper


class ReviewService:
    def __init__(self, store: Store, ent: EnterpriseSystems, workflow: Workflow):
        self.store, self.ent, self.workflow = store, ent, workflow

    # ---------- helpers ----------
    def _actor(self, user_id: str, need_edit: bool = True) -> dict:
        user = self.ent.users.get(user_id)
        if not user:
            raise ReviewError(f"unknown user '{user_id}'")
        if need_edit and user["role"] not in EDIT_ROLES:
            raise ReviewError(f"{user_id} ({user['role']}) may not change invoices")
        return user

    def _load(self, case_id: str) -> tuple[dict, Invoice]:
        case = self.store.get_case(case_id)
        if not case:
            raise ReviewError(f"no case {case_id}")
        if case["state"] != "AWAITING_REVIEW":
            raise ReviewError(f"{case_id} is {case['state']}, not awaiting review")
        return case, Invoice(**case["invoice"])

    @staticmethod
    def _validate_value(field: str, value: Any) -> Any:
        if value is None or str(value).strip() == "":
            raise ReviewError("empty values are not allowed; reject the invoice instead")
        s = str(value).strip()
        if field in MONEY or field in NUMBER:
            v, note = parse_number(s, "US")
            if v is None:
                raise ReviewError(f"{field}: {note}")
            return str(v.quantize(Decimal("0.01"))) if field in MONEY - {"unit_price"} else str(v)
        if field in DATES:
            d, note, _ = parse_date(s, None)
            if d is None:
                raise ReviewError(f"{field}: {note} (use YYYY-MM-DD)")
            return d.isoformat()
        if field == "currency":
            if s.upper() not in ISO_CURRENCIES:
                raise ReviewError(f"unknown currency {s}")
            return s.upper()
        if field == "early_payment_terms":
            if s.lower() == "none":                 # the invoice offers no early-payment discount
                return "none"
            early = find_early_payment(s)
            if early is None:
                raise ReviewError("early_payment_terms: give the percentage and days, for example 2/10, or 'none'")
            return early.canonical
        return s

    def _save_and_resume(self, case_id: str, inv: Invoice, from_step: str, user: dict, reason: str) -> dict:
        self.store.update_case(case_id, invoice=inv.model_dump())
        self.workflow.resume(case_id, from_step, user["user_id"], reason)
        return {"case_id": case_id, "resumed_from": from_step}

    # ---------- actions ----------
    @_atomic
    def correct_field(self, case_id: str, field: str, value: Any, user_id: str, reason: str,
                      line: Optional[int] = None) -> dict:
        user = self._actor(user_id)
        if not reason:
            raise ReviewError("a reason is required")
        _, inv = self._load(case_id)
        if field == "legal_entity" and not any(e["code"] == value for e in self.ent.org.entities):
            raise ReviewError(f"unknown legal entity {value}")
        if field == "supplier_id":
            raise ReviewError("use resolve_supplier to set the supplier")
        new = self._validate_value(field, value)
        fv = inv.lines[line - 1].field(field) if line else inv.f(field)
        before = fv.final
        fv.correction = Correction(value=new, by=user["user_id"], role=user["role"], reason=reason)
        self.store.event(case_id, "review.field_corrected",
                         {"field": field if not line else f"lines[{line}].{field}", "before": before, "after": new,
                          "reason": reason, "extracted_raw": fv.raw}, actor=user["user_id"], actor_type="human")
        return self._save_and_resume(case_id, inv, "enrich" if field in ENRICH_FIELDS else "validate", user, reason)

    @_atomic
    def verify_fields(self, case_id: str, user_id: str, reason: str, fields: Optional[list[str]] = None) -> dict:
        """Confirm low-confidence values as correct after checking them against the document image."""
        user = self._actor(user_id)
        _, inv = self._load(case_id)
        low = next((r for r in inv.validation if r.code == "LOW_CONFIDENCE"), None)
        targets = [f["field"] for f in (low.details.get("fields", []) if low else [])]
        targets = [t for t in targets if not fields or t in fields]
        if not targets:
            raise ReviewError("nothing to verify")
        for t in targets:
            if t.startswith("lines["):
                idx, attr = int(t[6:t.index("]")]), t.split(".")[1]
                fv = inv.lines[idx - 1].field(attr)
            else:
                fv = inv.f(t)
            if fv.final is None:
                raise ReviewError(f"{t} has no value to verify; correct it instead")
            fv.correction = Correction(value=fv.final, by=user["user_id"], role=user["role"],
                                       reason=f"verified against document: {reason}")
        self.store.event(case_id, "review.fields_verified", {"fields": targets, "reason": reason},
                         actor=user["user_id"], actor_type="human")
        return self._save_and_resume(case_id, inv, "validate", user, reason)

    @_atomic
    def resolve_supplier(self, case_id: str, supplier_id: str, user_id: str, reason: str) -> dict:
        user = self._actor(user_id)
        _, inv = self._load(case_id)
        rec = self.ent.suppliers.get(supplier_id)
        if not rec:
            raise ReviewError(f"{supplier_id} is not in the supplier master")
        fv = inv.f("supplier_id")
        before = fv.final
        fv.correction = Correction(value=supplier_id, by=user["user_id"], role=user["role"], reason=reason)
        self.store.event(case_id, "review.supplier_resolved",
                         {"before": before, "after": supplier_id, "candidates": [c.supplier_id for c in
                                                                                  inv.supplier_candidates],
                          "reason": reason}, actor=user["user_id"], actor_type="human")
        return self._save_and_resume(case_id, inv, "enrich", user, reason)

    @_atomic
    def approve(self, case_id: str, code: str, user_id: str, reason: str) -> dict:
        user = self._actor(user_id)
        if not reason:
            raise ReviewError("a reason is required for an approval")
        _, inv = self._load(case_id)
        issue = next((r for r in inv.open_issues() if r.code == code), None)
        if not issue:
            raise ReviewError(f"{code} is not an open exception on {case_id}")
        if issue.outcome == "fail":
            raise ReviewError(f"{code} cannot be approved; the data must be corrected or the invoice rejected")
        if not can_approve(user["role"], issue.overridable_by):
            raise ReviewError(f"{code} requires role {issue.overridable_by}; {user_id} is {user['role']}")
        basis = approval_basis(inv, issue)
        inv.approvals.append(Approval(code=code, by=user["user_id"], role=user["role"], reason=reason, basis=basis))
        self.store.event(case_id, "review.exception_approved",
                         {"code": code, "rule": issue.rule_id, "rule_version": issue.rule_version,
                          "details": issue.details, "basis": basis, "reason": reason},
                         actor=user["user_id"], actor_type="human")
        return self._save_and_resume(case_id, inv, "validate", user, reason)

    @_atomic
    def retry_submission(self, case_id: str, user_id: str, reason: str) -> dict:
        """AP manager retry of a submission whose P2P reply was lost (state P2P_ERROR).

        Nothing on the invoice changes. The queued reconcile job looks the invoice up in P2P first and links
        it if it is there; only when it is missing does it create again (bounded by MAX_SUBMIT_ATTEMPTS).
        The registry claim and outbox row are still held, so this can never produce a second P2P record."""
        user = self._actor(user_id, need_edit=False)
        case = self.store.get_case(case_id)
        if not case:
            raise ReviewError(f"no case {case_id}")
        if case["state"] != "P2P_ERROR":
            raise ReviewError(f"{case_id} is {case['state']}, not in P2P error")
        if not (reason or "").strip():
            raise ReviewError("a reason is required to retry a submission")
        if not can_approve(user["role"], "ap_manager"):
            raise ReviewError(f"retrying a P2P submission requires role ap_manager; "
                              f"{user_id} is {user['role']}")
        self.store.update_case(case_id, state="QUEUED")
        self.store.event(case_id, "review.submission_retried", {"reason": reason.strip()},
                         actor=user["user_id"], actor_type="human")
        self.store.enqueue(case_id, "reconcile")
        return {"case_id": case_id, "state": "QUEUED", "action": "reconcile"}

    @_atomic
    def reject(self, case_id: str, user_id: str, reason: str) -> dict:
        user = self._actor(user_id)
        _, inv = self._load(case_id)
        self.store.update_case(case_id, state="REJECTED", next_step=None)
        self.store.event(case_id, "review.rejected", {"reason": reason}, actor=user["user_id"], actor_type="human")
        return {"case_id": case_id, "state": "REJECTED"}
