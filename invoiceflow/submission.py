"""Reliable downstream submission: the only code path that mutates the P2P platform.

The P2P platform is assumed NOT to be idempotent. Guarantees come from here:

  1. Business idempotency key = supplier_id | legal_entity | normalised invoice number (the duplicate key).
  2. The Invoice Registry claim is atomic: two cases can never both hold the same key.
  3. Outbox row per key records intent BEFORE the call and outcome AFTER it.
  4. ALWAYS look up before create. This covers a retry after a lost response and a crash between
     "P2P accepted" and "we recorded it".
  5. A timeout is UNKNOWN, not FAILED: we reconcile by lookup before any retry.
  6. P2PUnavailable (definitely not applied) is safe to retry with backoff.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .config import MAX_SUBMIT_ATTEMPTS
from .db import Store
from .enterprise import EnterpriseSystems, P2PTimeout, P2PUnavailable, P2PValidationError
from .models import Invoice
from .normalize import duplicate_key_number, early_payment


class TransientError(Exception):
    """Safe to retry the same step later."""


@dataclass
class SubmitResult:
    status: str                  # SUBMITTED | UNKNOWN | DUPLICATE | REJECTED | GAVE_UP
    p2p_ref: Optional[str] = None
    detail: Optional[str] = None
    via: Optional[str] = None    # create | lookup


def key_parts(inv: Invoice) -> tuple[str, str, str]:
    return inv.val("supplier_id"), inv.val("legal_entity"), duplicate_key_number(inv.val("invoice_number"))


def idempotency_key(inv: Invoice) -> str:
    return "|".join(key_parts(inv))


def build_payload(inv: Invoice) -> dict:
    """Map the canonical invoice to the P2P contract. Only `final` values; lineage stays in Invoice Flow."""
    sid, le, inv_no_norm = key_parts(inv)
    return {
        "supplier_id": sid,
        "legal_entity": le,
        "invoice_number": inv.val("invoice_number"),
        "invoice_number_normalized": inv_no_norm,
        "invoice_date": inv.val("invoice_date"),
        "po_number": inv.val("po_number"),
        "currency": inv.val("currency"),
        "payment_terms": inv.val("payment_terms"),
        "early_payment": early_payment(inv),     # {discount_pct, discount_days, net_days, discount_deadline} or None
        "lines": [{"po_line": li.po_line, "description": li.description.final, "quantity": li.quantity.final,
                   "unit_price": li.unit_price.final, "amount": li.amount.final} for li in inv.lines],
        "subtotal": inv.val("subtotal"),
        "discount": inv.val("discount"),
        "shipping": inv.val("shipping"),
        "tax": inv.val("tax"),
        "total": inv.val("total"),
        "source_document": {"sha256": inv.source.get("sha256"), "filename": inv.source.get("filename"),
                            "message_id": inv.source.get("message_id")},
        "approvals": [a.model_dump() for a in inv.approvals],
        "invoice_flow_case": inv.case_id,
    }


class Submitter:
    def __init__(self, store: Store, ent: EnterpriseSystems):
        self.store, self.ent = store, ent

    def submit(self, case_id: str, inv: Invoice) -> SubmitResult:
        sid, le, num = key_parts(inv)
        key = idempotency_key(inv)
        ob = self.store.get_outbox(key)
        if ob and ob["status"] == "SUBMITTED":
            if ob["case_id"] == case_id:
                return SubmitResult("SUBMITTED", ob["p2p_ref"], "already submitted by this case", "outbox")
            return SubmitResult("DUPLICATE", ob["p2p_ref"], f"submitted by case {ob['case_id']}")

        claim = self.ent.registry.claim(sid, le, num, case_id, inv.val("invoice_date"), inv.val("total"))
        if not claim.ok:
            return SubmitResult("DUPLICATE", claim.existing.get("downstream_ref"),
                                f"registry holds key as {claim.existing['status']} for "
                                f"{claim.existing.get('case_id') or 'a pre-existing record'}")

        payload = build_payload(inv)
        self.store.upsert_outbox(key, case_id, "PENDING", payload=payload)

        existing = self.ent.p2p.lookup(sid, le, num)          # rule 4: look before you leap
        if existing:
            self._mark_submitted(key, case_id, sid, le, num, existing["p2p_id"])
            self.store.event(case_id, "submission.found_existing", {"p2p_ref": existing["p2p_id"], "key": key})
            return SubmitResult("SUBMITTED", existing["p2p_id"], "found existing downstream record", "lookup")

        attempts = (self.store.get_outbox(key) or {}).get("attempts", 0)
        if attempts >= MAX_SUBMIT_ATTEMPTS:
            self.store.upsert_outbox(key, case_id, "GAVE_UP", error="max attempts reached")
            return SubmitResult("GAVE_UP", None, "max submit attempts reached; manual reconciliation needed")

        self.store.upsert_outbox(key, case_id, "SENDING", bump_attempt=True)
        self.store.event(case_id, "submission.sent", {"key": key, "attempt": attempts + 1})
        try:
            resp = self.ent.p2p.create_invoice(payload, idempotency_key=key)
        except P2PTimeout as e:
            self.store.upsert_outbox(key, case_id, "UNKNOWN", error=str(e))
            return SubmitResult("UNKNOWN", None, str(e))
        except P2PUnavailable as e:
            self.store.upsert_outbox(key, case_id, "RETRYABLE", error=str(e))
            raise TransientError(str(e)) from e
        except P2PValidationError as e:
            self.store.upsert_outbox(key, case_id, "REJECTED", error=str(e))
            self.ent.registry.release(sid, le, num, case_id)
            return SubmitResult("REJECTED", None, str(e))
        self._mark_submitted(key, case_id, sid, le, num, resp["p2p_id"])
        return SubmitResult("SUBMITTED", resp["p2p_id"], None, "create")

    def reconcile(self, case_id: str, inv: Invoice) -> SubmitResult:
        """Called after an UNKNOWN outcome: lookup first; only if absent, try again (bounded)."""
        sid, le, num = key_parts(inv)
        key = idempotency_key(inv)
        existing = self.ent.p2p.lookup(sid, le, num)
        if existing:
            self._mark_submitted(key, case_id, sid, le, num, existing["p2p_id"])
            return SubmitResult("SUBMITTED", existing["p2p_id"], "reconciled: downstream had accepted it", "lookup")
        return self.submit(case_id, inv)

    def _mark_submitted(self, key, case_id, sid, le, num, p2p_ref) -> None:
        self.store.upsert_outbox(key, case_id, "SUBMITTED", p2p_ref=p2p_ref)
        self.ent.registry.mark_submitted(sid, le, num, p2p_ref)
