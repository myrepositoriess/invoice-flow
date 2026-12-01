"""TechGlobal AP business rules (from the brief), one function per rule.

To add a rule: write a function, decorate it with @rule(id, version, description), add a test.
To change a rule's behaviour: bump its version; the ruleset hash changes and the eval harness re-runs.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional

from ..config import CONFIDENCE_THRESHOLD, LINE_TOLERANCE, PRICE_VARIANCE_TOLERANCE, ROUNDING_TOLERANCE
from ..normalize import duplicate_key_number, early_payment
from .engine import Ctx, fail, info, ok, review, rule

ZERO = Decimal("0")


def D(v) -> Optional[Decimal]:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


# ---------------- completeness & extraction quality ----------------

@rule("CLS-001", "1.0.0", "Document was positively classified as an invoice")
def doc_type(c: Ctx):
    if c.inv.document_type == "uncertain":
        return [fail("DOC_TYPE_UNCERTAIN", "Document looks like a bill but its layout is not recognised; "
                     "confirm it is an invoice and complete the fields")]
    return []


@rule("REQ-001", "1.0.0", "Required invoice fields are present (never fabricated)")
def required_fields(c: Ctx):
    missing = [f for f in ("invoice_number", "invoice_date", "currency", "total") if c.inv.val(f) in (None, "")]
    out = [fail("MISSING_FIELD", f"Missing required field(s): {', '.join(missing)}", fields=missing)] if missing \
        else [ok("All required header fields present")]
    if not c.inv.lines:
        out.append(fail("NO_LINE_ITEMS", "No line items could be read"))
    return out


@rule("CONF-001", "1.1.0", "Document-derived fields below the confidence threshold need human verification")
def confidence(c: Ctx):
    low = []
    for name in ("invoice_number", "invoice_date", "po_number", "currency", "subtotal", "tax", "total"):
        fv = c.inv.fields.get(name)
        if fv and fv.provenance == "document" and fv.confidence < CONFIDENCE_THRESHOLD:
            low.append({"field": name, "confidence": fv.confidence, "value": fv.final})
    for li in c.inv.lines:
        for attr in ("quantity", "unit_price", "amount"):
            fv = li.field(attr)
            if fv.provenance == "document" and fv.confidence < CONFIDENCE_THRESHOLD:
                low.append({"field": f"lines[{li.index}].{attr}", "confidence": fv.confidence, "value": fv.final})
    if low:
        return [fail("LOW_CONFIDENCE", f"{len(low)} field(s) below confidence {CONFIDENCE_THRESHOLD}; "
                     "verify or correct them", fields=low)]
    return [ok("All document-derived fields at or above confidence threshold")]


# ---------------- arithmetic ----------------

@rule("MATH-001", "1.0.0", "Each line: quantity x unit price = line amount")
def line_math(c: Ctx):
    bad = []
    for li in c.inv.lines:
        q, u, a = D(li.quantity.final), D(li.unit_price.final), D(li.amount.final)
        if None in (q, u, a):
            continue
        if abs(q * u - a) > LINE_TOLERANCE:
            bad.append({"line": li.index, "computed": str((q * u).quantize(Decimal('0.01'))), "stated": str(a)})
    return [fail("LINE_ARITHMETIC", f"{len(bad)} line(s) do not multiply out", lines=bad)] if bad \
        else [ok("Line arithmetic reconciles")]


def _line_sum(c: Ctx) -> Optional[Decimal]:
    amounts = [D(li.amount.final) for li in c.inv.lines]
    return sum(amounts, ZERO) if amounts and None not in amounts else None


@rule("MATH-002", "1.0.0", "Subtotal equals the sum of line amounts (within tolerance)")
def subtotal_math(c: Ctx):
    sub, s = D(c.inv.val("subtotal")), _line_sum(c)
    if sub is None or s is None:
        return [info("SUBTOTAL_UNCHECKED", "Subtotal or line amounts unavailable; total check uses line sum")]
    diff = abs(sub - s)
    if diff > ROUNDING_TOLERANCE:
        return [fail("SUBTOTAL_MISMATCH", f"Subtotal {sub} differs from line sum {s} by {diff}",
                     subtotal=str(sub), line_sum=str(s))]
    return [ok(f"Subtotal reconciles to line sum (diff {diff})")]


@rule("MATH-003", "1.0.0", "Total = subtotal - discount + shipping + tax (within $1.00)")
def total_math(c: Ctx):
    total = D(c.inv.val("total"))
    base = D(c.inv.val("subtotal"))
    base = base if base is not None else _line_sum(c)
    if total is None or base is None:
        return []
    computed = base - (D(c.inv.val("discount")) or ZERO) + (D(c.inv.val("shipping")) or ZERO) \
        + (D(c.inv.val("tax")) or ZERO)
    diff = abs(total - computed)
    if diff > ROUNDING_TOLERANCE:
        return [fail("TOTAL_MISMATCH", f"Stated total {total} vs computed {computed}: off by {diff}",
                     stated=str(total), computed=str(computed), difference=str(diff))]
    if diff > 0:
        return [info("ROUNDING_DIFFERENCE", f"Total differs from computed {computed} by {diff}, within tolerance",
                     difference=str(diff))]
    return [ok("Total reconciles exactly")]


# ---------------- organisation & supplier ----------------

@rule("ENT-001", "1.0.0", "Bill-to resolves to exactly one TechGlobal legal entity")
def entity(c: Ctx):
    if c.inv.val("legal_entity"):
        return [ok(f"Legal entity {c.inv.val('legal_entity')}")]
    return [fail("ENTITY_UNRESOLVED", "Could not resolve the bill-to to one legal entity",
                 candidates=c.inv.entity_candidates)]


@rule("SUP-001", "1.0.0", "Invoice resolves to exactly one supplier master record")
def supplier_resolved(c: Ctx):
    sid = c.inv.val("supplier_id")
    if sid:
        return [ok(f"Supplier {sid} ({c.inv.f('supplier_id').enterprise.source if c.inv.f('supplier_id').enterprise else 'set by reviewer'})")]
    cands = [x.model_dump() for x in c.inv.supplier_candidates]
    if len(cands) >= 2:
        return [fail("SUPPLIER_AMBIGUOUS", f"{len(cands)} plausible suppliers; a reviewer must choose",
                     candidates=cands)]
    return [fail("SUPPLIER_NOT_FOUND", "No confident supplier match in the master", candidates=cands)]


@rule("SUP-002", "1.0.0", "Supplier is active (inactive/blocked suppliers never auto-submit)")
def supplier_status(c: Ctx):
    sid = c.inv.val("supplier_id")
    rec = c.ent.suppliers.get(sid) if sid else None
    if not rec:
        return []
    if rec["status"] == "blocked":
        return [fail("SUPPLIER_BLOCKED", f"Supplier {sid} is blocked")]
    if rec["status"] != "active":
        return [fail("SUPPLIER_INACTIVE", f"Supplier {sid} is {rec['status']}")]
    return [ok(f"Supplier {sid} is active")]


@rule("SUP-003", "1.0.0", "Supplier is authorised to transact with the legal entity")
def supplier_entity(c: Ctx):
    sid, le = c.inv.val("supplier_id"), c.inv.val("legal_entity")
    rec = c.ent.suppliers.get(sid) if sid else None
    if not rec or not le:
        return []
    if le not in rec["legal_entities"]:
        return [fail("ENTITY_NOT_AUTHORIZED", f"{sid} is not authorised for {le}",
                     authorised=rec["legal_entities"])]
    return [ok(f"{sid} authorised for {le}")]


@rule("SUP-004", "1.0.0", "Payment terms come from the supplier master; flag if the document disagrees")
def terms(c: Ctx):
    fv = c.inv.fields.get("payment_terms")
    if not fv or not fv.enterprise or not fv.normalized:
        return []
    if fv.normalized != fv.enterprise.value:
        return [info("TERMS_DIFFER", f"Document says {fv.normalized}, master says {fv.enterprise.value}; "
                     "master value used", document=fv.normalized, master=fv.enterprise.value)]
    return [ok("Payment terms agree with master")]


@rule("SUP-005", "1.0.0", "Early-payment discount terms on the invoice are captured and surfaced (never applied to the total)")
def early_payment_terms(c: Ctx):
    ep = early_payment(c.inv)
    if ep:
        by = f" (by {ep['discount_deadline']})" if ep["discount_deadline"] else ""
        net = f", net {ep['net_days']} otherwise" if ep["net_days"] else ""
        return [info("EARLY_PAYMENT_DISCOUNT",
                     f"Invoice offers {ep['discount_pct']}% off if paid within {ep['discount_days']} days of the "
                     f"invoice date{by}{net}. Read from the document, not the Supplier Master; the stated total "
                     "is the full amount, with no discount applied.", **ep)]
    fv = c.inv.fields.get("early_payment_terms")
    if fv and fv.raw and fv.final is None:
        return [info("EARLY_PAYMENT_UNCLEAR",
                     f"Payment terms mention a discount but no percentage and days could be read from '{fv.raw}'. "
                     "Check the document and set early_payment_terms (for example 2/10, or none).", terms=fv.raw)]
    return []


# ---------------- duplicates ----------------

@rule("DUP-001", "1.0.0", "Supplier + legal entity + normalised invoice number not already in the registry")
def duplicate(c: Ctx):
    sid, le, num = c.inv.val("supplier_id"), c.inv.val("legal_entity"), c.inv.val("invoice_number")
    if not (sid and le and num):
        return []
    key = duplicate_key_number(num)
    existing = c.ent.registry.find(sid, le, key)
    if existing and existing.get("case_id") != c.case_id:
        return [fail("DUPLICATE_INVOICE", f"Already in registry as {existing['status']} "
                     f"({existing.get('downstream_ref') or 'no downstream ref yet'})", existing=existing)]
    return [ok("No duplicate in registry", key=f"{sid}|{le}|{key}")]


# ---------------- purchase order ----------------

@rule("PO-001", "1.0.0", "PO exists, is open, and matches supplier, entity and currency")
def po_header(c: Ctx):
    po_no = c.inv.val("po_number")
    if not po_no:
        return []
    po = c.inv.po_snapshot
    if not po:
        return [fail("PO_NOT_FOUND", f"PO {po_no} does not exist")]
    out = []
    if po["status"] != "open":
        out.append(fail("PO_CLOSED", f"PO {po_no} is {po['status']}"))
    sid, le, ccy = c.inv.val("supplier_id"), c.inv.val("legal_entity"), c.inv.val("currency")
    if sid and po["supplier_id"] != sid:
        out.append(fail("PO_SUPPLIER_MISMATCH", f"PO supplier {po['supplier_id']} != invoice supplier {sid}"))
    if le and po["legal_entity"] != le:
        out.append(fail("PO_ENTITY_MISMATCH", f"PO entity {po['legal_entity']} != invoice entity {le}"))
    if ccy and po["currency"] != ccy:
        out.append(fail("PO_CURRENCY_MISMATCH", f"PO currency {po['currency']} != invoice currency {ccy}"))
    return out or [ok(f"PO {po_no} open and consistent")]


@rule("PO-002", "1.0.0", "Every invoice line maps to exactly one PO line (never silently resolved)")
def po_lines(c: Ctx):
    if not c.inv.po_snapshot:
        return []
    unmatched = [{"line": li.index, "description": li.description.final, "candidates": (li.po_match or {}).get(
        "candidates")} for li in c.inv.lines if not li.po_line]
    if unmatched:
        return [review("PO_LINE_UNMATCHED", f"{len(unmatched)} line(s) have no unambiguous PO line",
                       "ap_specialist", lines=unmatched)]
    return [ok("All lines matched to PO lines")]


@rule("PO-003", "1.0.0", "Unit price within 2% of PO line; quantity within PO line quantity")
def po_price(c: Ctx):
    po = c.inv.po_snapshot
    if not po:
        return []
    by_line = {pl["line"]: pl for pl in po["line_items"]}
    variances, over_qty = [], []
    for li in c.inv.lines:
        pl = by_line.get(li.po_line or "")
        u, q = D(li.unit_price.final), D(li.quantity.final)
        if not pl or u is None:
            continue
        po_u = Decimal(pl["unit_price"])
        var = (u - po_u) / po_u
        if abs(var) > PRICE_VARIANCE_TOLERANCE:
            variances.append({"line": li.index, "po_line": pl["line"], "invoice_unit_price": str(u),
                              "po_unit_price": str(po_u), "variance_pct": f"{var * 100:.2f}"})
        if q is not None and q > Decimal(pl["quantity"]):
            over_qty.append({"line": li.index, "invoice_qty": str(q), "po_qty": pl["quantity"]})
    out = []
    if variances:
        out.append(review("PRICE_VARIANCE", f"{len(variances)} line(s) exceed the 2% unit-price tolerance",
                          "ap_specialist", lines=variances))
    if over_qty:
        out.append(review("QTY_EXCEEDS_PO", f"{len(over_qty)} line(s) exceed PO quantity", "ap_specialist",
                          lines=over_qty))
    return out or [ok("Prices and quantities within PO tolerances")]


@rule("PO-004", "1.0.0", "Pre-tax subtotal does not exceed the PO's remaining balance")
def po_balance(c: Ctx):
    po = c.inv.po_snapshot
    if not po:
        return []
    sub = D(c.inv.val("subtotal"))
    sub = sub if sub is not None else _line_sum(c)
    remaining = Decimal(po["remaining_balance"])
    if sub is not None and sub > remaining:
        return [review("PO_BALANCE_EXCEEDED", f"Subtotal {sub} exceeds PO remaining balance {remaining}",
                       "ap_manager", subtotal=str(sub), remaining=str(remaining))]
    return [ok(f"Within PO balance ({remaining} remaining)")]


# ---------------- non-PO ----------------

@rule("NONPO-001", "1.0.0", "Non-PO invoices require an authorised AP approval (never by the AI)")
def non_po(c: Ctx):
    if c.inv.val("po_number"):
        return []
    return [review("NONPO_APPROVAL_REQUIRED", "Invoice has no PO; requires AP manager approval", "ap_manager")]


@rule("CUR-001", "1.0.0", "Non-PO invoice currency matches the supplier's default currency")
def currency(c: Ctx):
    if c.inv.val("po_number"):
        return []
    sid, ccy = c.inv.val("supplier_id"), c.inv.val("currency")
    rec = c.ent.suppliers.get(sid) if sid else None
    if rec and ccy and ccy != rec["default_currency"]:
        return [review("CURRENCY_UNEXPECTED", f"Invoice currency {ccy} != supplier default "
                       f"{rec['default_currency']}", "ap_specialist")]
    return []
