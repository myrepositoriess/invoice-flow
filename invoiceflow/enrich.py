"""Enrichment: attach authoritative enterprise data to the document-derived invoice.

Boundaries:
  * enterprise values go into the `enterprise` layer of a field, never over the document value
  * matching PROPOSES ranked candidates with reasons; it only RESOLVES when the evidence is unambiguous
    (tax-id match, a single strong name match, or a name match corroborated by the PO)
  * nothing here writes to any enterprise system
"""
from __future__ import annotations

import re
from typing import Optional

from rapidfuzz import fuzz

from .enterprise import EnterpriseSystems
from .models import EnterpriseValue, Invoice, SupplierCandidate

SUFFIXES = r"\b(inc|llc|ltd|limited|gmbh|corp|corporation|co|company|plc|ag|sa|bv)\b\.?"


def norm_name(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(SUFFIXES, " ", s)
    return " ".join(s.split())


def norm_tax(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def match_suppliers(name: Optional[str], tax_id: Optional[str], ent: EnterpriseSystems) -> list[SupplierCandidate]:
    cands: list[SupplierCandidate] = []
    n_name, n_tax = norm_name(name or ""), norm_tax(tax_id or "")
    for s in ent.suppliers.all():
        reasons, score, method = [], 0.0, ""
        if n_tax and norm_tax(s["tax_id"]) == n_tax:
            score, method = 1.0, "tax_id"
            reasons.append(f"tax id {tax_id} matches master")
        names = [s["legal_name"], *s.get("aliases", [])]
        best_name = max((fuzz.token_set_ratio(n_name, norm_name(x)) for x in names), default=0) if n_name else 0
        exact = n_name and any(n_name == norm_name(x) for x in names)
        if method != "tax_id":
            if exact:
                score, method = 0.92, "exact_name"
                reasons.append(f"name '{name}' equals legal name/alias")
            elif best_name >= 80:
                score, method = round(best_name / 100 * 0.85, 3), "fuzzy_name"
                reasons.append(f"name similarity {best_name:.0f}")
        if n_tax and norm_tax(s["tax_id"]) != n_tax and score > 0:
            score = round(score * 0.5, 3)
            reasons.append("tax id on invoice differs from master")
        if score >= 0.4:
            cands.append(SupplierCandidate(supplier_id=s["supplier_id"], legal_name=s["legal_name"],
                                           status=s["status"], score=score, method=method, reasons=reasons))
    return sorted(cands, key=lambda c: -c.score)


def resolve_supplier(cands: list[SupplierCandidate], po: Optional[dict]) -> Optional[tuple[str, str]]:
    if not cands:
        return None
    top = cands[0]
    second = cands[1].score if len(cands) > 1 else 0.0
    if top.method == "tax_id" and second < 1.0:
        return top.supplier_id, "tax_id"
    if top.score >= 0.9 and second < 0.75:
        return top.supplier_id, "unique_name"
    if po and any(c.supplier_id == po["supplier_id"] and c.score >= 0.75 for c in cands):
        return po["supplier_id"], "name_corroborated_by_po"
    return None


def match_entity(bill_to: Optional[str], ent: EnterpriseSystems) -> list[dict]:
    if not bill_to:
        return []
    # Unlike supplier names, the legal suffix is the whole point here ("TechGlobal Inc." vs "TechGlobal Ltd"),
    # so we compare punctuation-stripped full names and do not drop suffixes.
    def key(s: str) -> str:
        return " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())
    out = []
    for e in ent.org.entities:
        names = [key(n) for n in [e["name"], *e["aliases"]]]
        score = 100.0 if key(bill_to) in names else max(fuzz.ratio(key(bill_to), n) for n in names)
        if score >= 70:
            out.append({"code": e["code"], "name": e["name"], "score": score})
    return sorted(out, key=lambda x: -x["score"])


def match_po_lines(inv: Invoice, po: dict) -> None:
    for li in inv.lines:
        desc = li.description.final or ""
        scored = sorted(((fuzz.token_set_ratio(desc.lower(), pl["description"].lower()), pl)
                         for pl in po["line_items"]), key=lambda t: -t[0])
        best = scored[0] if scored else None
        runner = scored[1][0] if len(scored) > 1 else 0
        cands = [{"line": pl["line"], "description": pl["description"], "score": s} for s, pl in scored[:3]]
        if best and best[0] >= 80 and best[0] - runner >= 10:
            li.po_line = best[1]["line"]
            li.po_match = {"line": best[1]["line"], "score": best[0], "method": "description_similarity",
                           "candidates": cands}
        else:
            li.po_line = None
            li.po_match = {"line": None, "score": best[0] if best else 0, "method": "unmatched",
                           "candidates": cands}


def enrich(inv: Invoice, ent: EnterpriseSystems) -> dict:
    summary: dict = {}

    # Legal entity (org directory is authoritative)
    inv.entity_candidates = match_entity(inv.val("bill_to"), ent)
    le = inv.f("legal_entity")
    strong = [c for c in inv.entity_candidates if c["score"] >= 90]
    le.enterprise = (EnterpriseValue(value=strong[0]["code"], source=f"org_directory:{strong[0]['code']}")
                     if len(strong) == 1 else None)
    summary["legal_entity"] = le.final

    # Purchase order (looked up before supplier: it can corroborate a name match)
    po = None
    if po_no := inv.val("po_number"):
        po = ent.pos.get(po_no)
        inv.po_snapshot = ({**po, "_source": f"po_system:{po_no}"} if po else None)
    else:
        inv.po_snapshot = None
    summary["po_found"] = bool(po)

    # Supplier
    inv.supplier_candidates = match_suppliers(inv.val("supplier_name"), inv.val("supplier_tax_id"), ent)
    sid_field = inv.f("supplier_id")
    if sid_field.correction is None:
        resolved = resolve_supplier(inv.supplier_candidates, po)
        sid_field.enterprise = (EnterpriseValue(value=resolved[0], source=f"supplier_master:{resolved[0]} "
                                                f"(matched by {resolved[1]})") if resolved else None)
    summary["supplier_id"] = sid_field.final
    summary["supplier_candidates"] = [(c.supplier_id, c.score, c.method) for c in inv.supplier_candidates]

    # Supplier-owned attributes come from the master, never from the document
    inv.f("payment_terms").enterprise = None
    if sid := sid_field.final:
        rec = ent.suppliers.get(sid)
        if rec:
            inv.f("payment_terms").enterprise = EnterpriseValue(value=rec["payment_terms"],
                                                                source=f"supplier_master:{sid}.payment_terms")
            inv.f("supplier_legal_name").enterprise = EnterpriseValue(value=rec["legal_name"],
                                                                      source=f"supplier_master:{sid}.legal_name")
    if po:
        match_po_lines(inv, po)
        summary["po_line_matches"] = [(li.index, li.po_line) for li in inv.lines]
    return summary
