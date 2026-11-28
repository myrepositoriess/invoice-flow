"""Mock TechGlobal enterprise systems.

Each system is a small class behind a narrow interface. Invoice Flow only ever talks to these interfaces,
so swapping a mock for a real API client (SAP, Coupa, Oracle...) is an adapter change, not a redesign.

Source-of-truth boundaries enforced here:
  * Supplier Master, PO system and Org directory are READ-ONLY to Invoice Flow (no write methods exist).
  * The Invoice Registry is written only through claim/mark/release, keyed by the business duplicate key.
  * The P2P platform is the only system Invoice Flow mutates, and only through the submission module.
"""
from .systems import (  # noqa: F401
    EnterpriseSystems, InvoiceRegistry, MockP2P, OrgDirectory, P2PTimeout, P2PUnavailable,
    P2PValidationError, PurchaseOrderSystem, SupplierMaster, UserDirectory, open_enterprise,
)
