from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Optional

from ..config import ENTERPRISE_DATA, P2P_RATE_LIMIT_PER_SECOND
from ..models import utcnow


class P2PTimeout(Exception):
    """The request may or may not have been applied downstream."""


class P2PUnavailable(Exception):
    """The request was definitely not applied (connection refused, 503 before processing)."""


class P2PValidationError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_orders(po_number TEXT PRIMARY KEY, record_json TEXT, remaining_balance TEXT);
CREATE TABLE IF NOT EXISTS registry(
  supplier_id TEXT, legal_entity TEXT, invoice_number_normalized TEXT, invoice_date TEXT, amount TEXT,
  status TEXT, downstream_ref TEXT, case_id TEXT, updated_at TEXT,
  PRIMARY KEY(supplier_id, legal_entity, invoice_number_normalized));
CREATE TABLE IF NOT EXISTS p2p_invoices(
  p2p_id TEXT PRIMARY KEY, supplier_id TEXT, legal_entity TEXT, invoice_number_normalized TEXT,
  idempotency_key TEXT, payload_json TEXT, status TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS p2p_faults(kind TEXT, match TEXT, remaining INTEGER);
CREATE TABLE IF NOT EXISTS payments(
  case_id TEXT PRIMARY KEY, p2p_ref TEXT, paid_date TEXT, amount_paid TEXT, currency TEXT,
  recorded_by TEXT, recorded_at TEXT);
"""


def _load(name: str):
    return json.loads((ENTERPRISE_DATA / name).read_text())


def open_enterprise(path: Path, seed: bool = True) -> "EnterpriseSystems":
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if seed and conn.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0] == 0:
        for po in _load("purchase_orders.json"):
            conn.execute("INSERT INTO purchase_orders VALUES(?,?,?)",
                         (po["po_number"], json.dumps(po), po["remaining_balance"]))
        for r in _load("registry_seed.json"):
            conn.execute("INSERT INTO registry VALUES(?,?,?,?,?,?,?,?,?)",
                         (r["supplier_id"], r["legal_entity"], r["invoice_number_normalized"], r["invoice_date"],
                          r["amount"], r["status"], r["downstream_ref"], r["case_id"], utcnow()))
    return EnterpriseSystems(conn)


class SupplierMaster:
    """Authoritative supplier records. Read-only."""

    def __init__(self):
        self._records = {s["supplier_id"]: s for s in _load("suppliers.json")}

    def get(self, supplier_id: str) -> Optional[dict]:
        rec = self._records.get(supplier_id)
        return dict(rec) if rec else None

    def all(self) -> list[dict]:
        return [dict(r) for r in self._records.values()]


class PurchaseOrderSystem:
    """Approved purchasing commitments. Read-only to Invoice Flow (balances change only via P2P)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get(self, po_number: str) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM purchase_orders WHERE po_number=?", (po_number,)).fetchone()
        if not row:
            return None
        rec = json.loads(row["record_json"])
        rec["remaining_balance"] = row["remaining_balance"]
        return rec


class OrgDirectory:
    """TechGlobal legal entities. Read-only."""

    def __init__(self):
        self.entities = _load("org.json")["legal_entities"]

    def get(self, code: str) -> Optional[dict]:
        return next((e for e in self.entities if e["code"] == code), None)


class UserDirectory:
    """Stand-in for the identity provider: who is allowed to act, and in which role."""

    def __init__(self):
        self.users = {u["user_id"]: u for u in _load("users.json")}

    def get(self, user_id: str) -> Optional[dict]:
        return self.users.get(user_id)


@dataclass
class ClaimResult:
    ok: bool
    existing: Optional[dict] = None


class InvoiceRegistry:
    """Enterprise record of invoices received/submitted, keyed by the business duplicate key."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._lock = threading.Lock()

    def find(self, supplier_id: str, legal_entity: str, inv_no_norm: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM registry WHERE supplier_id=? AND legal_entity=? AND invoice_number_normalized=?",
            (supplier_id, legal_entity, inv_no_norm)).fetchone()
        return dict(row) if row else None

    def claim(self, supplier_id: str, legal_entity: str, inv_no_norm: str, case_id: str,
              invoice_date: str, amount: str) -> ClaimResult:
        """Atomically reserve the duplicate key for one case. Re-claiming by the same case is idempotent."""
        with self._lock:
            existing = self.find(supplier_id, legal_entity, inv_no_norm)
            if existing:
                if existing["case_id"] == case_id:
                    return ClaimResult(True, existing)
                return ClaimResult(False, existing)
            self.conn.execute("INSERT INTO registry VALUES(?,?,?,?,?,?,?,?,?)",
                              (supplier_id, legal_entity, inv_no_norm, invoice_date, amount, "IN_PROCESS", None,
                               case_id, utcnow()))
            return ClaimResult(True, None)

    def mark_submitted(self, supplier_id: str, legal_entity: str, inv_no_norm: str, downstream_ref: str) -> None:
        self.conn.execute(
            "UPDATE registry SET status='SUBMITTED', downstream_ref=?, updated_at=? "
            "WHERE supplier_id=? AND legal_entity=? AND invoice_number_normalized=?",
            (downstream_ref, utcnow(), supplier_id, legal_entity, inv_no_norm))

    def release(self, supplier_id: str, legal_entity: str, inv_no_norm: str, case_id: str) -> None:
        self.conn.execute(
            "DELETE FROM registry WHERE supplier_id=? AND legal_entity=? AND invoice_number_normalized=? "
            "AND case_id=? AND status='IN_PROCESS'", (supplier_id, legal_entity, inv_no_norm, case_id))


class MockP2P:
    """Downstream Procure-to-Pay platform.

    Deliberately NOT idempotent: calling create twice creates two invoices, like many real ERPs.
    Safety therefore has to come from Invoice Flow (lookup-before-create + outbox), which is the point.

    Fault injection (table p2p_faults):
      drop_response  - commit the invoice, then raise P2PTimeout (the "lost response" case)
      unavailable    - raise P2PUnavailable before doing anything
    """

    def __init__(self, conn: sqlite3.Connection, pos: PurchaseOrderSystem):
        self.conn = conn
        self.pos = pos
        self._lock = threading.Lock()
        self._last_call = 0.0

    # --- fault injection (test/demo only) ---
    def inject_fault(self, kind: str, match: str, times: int = 1) -> None:
        self.conn.execute("INSERT INTO p2p_faults VALUES(?,?,?)", (kind, match, times))

    def _take_fault(self, kind: str, match: str) -> bool:
        row = self.conn.execute("SELECT rowid, remaining FROM p2p_faults WHERE kind=? AND match=? AND remaining>0",
                                (kind, match)).fetchone()
        if not row:
            return False
        self.conn.execute("UPDATE p2p_faults SET remaining=remaining-1 WHERE rowid=?", (row["rowid"],))
        return True

    def _rate_limit(self) -> None:
        min_gap = 1.0 / P2P_RATE_LIMIT_PER_SECOND
        wait = self._last_call + min_gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    # --- API ---
    def create_invoice(self, payload: dict, idempotency_key: str) -> dict:
        with self._lock:
            self._rate_limit()
            inv_no = payload.get("invoice_number_normalized", "")
            if self._take_fault("unavailable", inv_no):
                raise P2PUnavailable("503 Service Unavailable")
            errors = []
            for f in ("supplier_id", "legal_entity", "invoice_number", "invoice_date", "currency", "total"):
                if not payload.get(f):
                    errors.append(f"missing {f}")
            if payload.get("total") and Decimal(payload["total"]) <= 0:
                errors.append("total must be positive")
            if errors:
                raise P2PValidationError(errors)
            n = self.conn.execute("SELECT COUNT(*) FROM p2p_invoices").fetchone()[0] + 1
            p2p_id = f"P2P-{n:06d}"
            self.conn.execute("INSERT INTO p2p_invoices VALUES(?,?,?,?,?,?,?,?)",
                              (p2p_id, payload["supplier_id"], payload["legal_entity"], inv_no, idempotency_key,
                               json.dumps(payload), "CREATED", utcnow()))
            if payload.get("po_number"):
                po = self.pos.get(payload["po_number"])
                if po:
                    remaining = Decimal(po["remaining_balance"]) - Decimal(payload["subtotal"])
                    self.conn.execute("UPDATE purchase_orders SET remaining_balance=? WHERE po_number=?",
                                      (str(remaining.quantize(Decimal("0.01"))), payload["po_number"]))
            if self._take_fault("drop_response", inv_no):
                raise P2PTimeout("read timeout after 30s (request may have been applied)")
            return {"p2p_id": p2p_id, "status": "CREATED"}

    def lookup(self, supplier_id: str, legal_entity: str, inv_no_norm: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT p2p_id, status, created_at FROM p2p_invoices WHERE supplier_id=? AND legal_entity=? "
            "AND invoice_number_normalized=? ORDER BY p2p_id LIMIT 1",
            (supplier_id, legal_entity, inv_no_norm)).fetchone()
        return dict(row) if row else None

    def get_status(self, p2p_id: str) -> Optional[str]:
        row = self.conn.execute("SELECT status FROM p2p_invoices WHERE p2p_id=?", (p2p_id,)).fetchone()
        return row["status"] if row else None

    def all_invoices(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT p2p_id, supplier_id, legal_entity, invoice_number_normalized, status, created_at "
            "FROM p2p_invoices ORDER BY p2p_id")]


class PaymentLedger:
    """Payments made against submitted invoices. Prototype stand-in for the payment run / bank feed of the real
    P2P platform: one row per case with the date and amount actually paid. Invoice Flow reads it to decide whether
    an early-payment discount was claimed or missed (invoiceflow/discounts.py)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get(self, case_id: str) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM payments WHERE case_id=?", (case_id,)).fetchone()
        return dict(row) if row else None

    def record(self, case_id: str, paid_date: str, amount_paid: str, currency: Optional[str] = None,
               p2p_ref: Optional[str] = None, recorded_by: str = "system") -> bool:
        """Returns False (and changes nothing) if a payment is already on file for the case."""
        try:
            self.conn.execute("INSERT INTO payments VALUES(?,?,?,?,?,?,?)",
                              (case_id, p2p_ref, paid_date, amount_paid, currency, recorded_by, utcnow()))
            return True
        except sqlite3.IntegrityError:
            return False

    def all(self) -> dict[str, dict]:
        return {r["case_id"]: dict(r) for r in self.conn.execute("SELECT * FROM payments ORDER BY case_id")}


class EnterpriseSystems:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.payments = PaymentLedger(conn)
        self.suppliers = SupplierMaster()
        self.pos = PurchaseOrderSystem(conn)
        self.org = OrgDirectory()
        self.users = UserDirectory()
        self.registry = InvoiceRegistry(conn)
        self.p2p = MockP2P(conn, self.pos)
