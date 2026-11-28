"""Deterministic normalisation: raw document strings -> typed canonical values.

Rules of the road:
  * the raw value is never discarded; the normalised value sits beside it with a note saying how it was read
  * when a format is genuinely ambiguous ("1,234" or "03/04/2026" with no other clue) we do NOT guess:
    the normalised value is left empty and confidence drops, which sends the field to a human
  * a document-level format hint (e.g. other amounts on the page are clearly 1.234,56) is evidence,
    so we use it, and say so in the note
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

from .models import FieldValue, Invoice

MONEY_FIELDS = ["subtotal", "discount", "shipping", "tax", "total"]
DATE_FIELDS = ["invoice_date", "due_date"]
AMBIGUOUS_CONFIDENCE = 0.3
ISO_CURRENCIES = {"USD", "EUR", "GBP", "CAD", "AUD", "CHF", "JPY", "INR"}

EU_RX = re.compile(r"^\d{1,3}(\.\d{3})+,\d{1,4}$|^\d+,\d{1,4}$|^\d{1,3}(\.\d{3})+$")
US_RX = re.compile(r"^\d{1,3}(,\d{3})+\.\d{1,4}$|^\d+\.\d{1,4}$")


def _clean_number(raw: str) -> str:
    return re.sub(r"[^\d.,\-]", "", raw or "")


def detect_number_format(raws: list[str]) -> tuple[Optional[str], str]:
    eu = sum(1 for r in raws if r and EU_RX.match(_clean_number(r)))
    us = sum(1 for r in raws if r and US_RX.match(_clean_number(r)))
    if eu and us:
        return None, f"conflicting number formats on document ({eu} EU-style, {us} US-style)"
    if eu:
        return "EU", f"{eu} amounts on the document use 1.234,56 style"
    if us:
        return "US", f"{us} amounts on the document use 1,234.56 style"
    return None, "no unambiguous number format on document"


def parse_number(raw: str, fmt: Optional[str]) -> tuple[Optional[Decimal], str]:
    s = _clean_number(raw)
    if not s:
        return None, "no digits"
    if re.fullmatch(r"-?\d+", s):
        return Decimal(s), "integer"
    if fmt == "EU":
        s2 = s.replace(".", "").replace(",", ".")
    elif fmt == "US":
        s2 = s.replace(",", "")
    else:
        # no document hint: only accept forms that are unambiguous on their own
        if re.fullmatch(r"-?\d+\.\d{2}", s):
            s2 = s
        elif re.fullmatch(r"-?\d+,\d{2}", s):
            s2 = s.replace(",", ".")
        else:
            return None, f"ambiguous number '{raw}' and no document-level format"
    try:
        return Decimal(s2), f"read '{raw}' as {fmt or 'self-evident'} format"
    except InvalidOperation:
        return None, f"could not parse number '{raw}'"


MONTH_FORMATS = ["%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%b %d %Y"]


def parse_date(raw: str, fmt: Optional[str]) -> tuple[Optional[date], str, bool]:
    """Returns (date, note, assumed). `assumed` = a format choice was inferred from document context."""
    try:
        return _parse_date(raw, fmt)
    except ValueError:                      # e.g. 31/31/2026 or 30.02.2026: impossible calendar date
        return None, f"invalid calendar date '{raw}'", False


def _parse_date(raw: str, fmt: Optional[str]) -> tuple[Optional[date], str, bool]:
    s = (raw or "").strip().rstrip(".")
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s):
        return date(int(m[1]), int(m[2]), int(m[3])), "ISO date", False
    if m := re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s):
        return date(int(m[3]), int(m[2]), int(m[1])), "dotted date read as DD.MM.YYYY", False
    if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if a > 12 and b <= 12:
            return date(y, b, a), "slash date read as DD/MM/YYYY (first part > 12)", False
        if b > 12 and a <= 12:
            return date(y, a, b), "slash date read as MM/DD/YYYY (second part > 12)", False
        if a == b:
            return date(y, a, b), "slash date, day equals month", False
        if fmt == "EU":
            return date(y, b, a), "ambiguous slash date read as DD/MM/YYYY from EU number format", True
        if fmt == "US":
            return date(y, a, b), "ambiguous slash date read as MM/DD/YYYY from US number format", True
        return None, f"ambiguous date '{raw}' (could be MM/DD or DD/MM)", False
    for f in MONTH_FORMATS:
        try:
            return datetime.strptime(s, f).date(), f"month-name date ({f})", False
        except ValueError:
            pass
    return None, f"unrecognised date '{raw}'", False


def normalize_invoice_number(raw: str) -> tuple[str, str]:
    cleaned = re.sub(r"\s+", "", raw or "").upper().lstrip("#")
    return cleaned, "uppercased, whitespace removed"


def duplicate_key_number(invoice_number: str) -> str:
    """Business duplicate key component: 'INV-2026-1001', 'inv 2026/1001' -> 'INV20261001'."""
    return re.sub(r"[^A-Z0-9]", "", (invoice_number or "").upper())


def normalize_terms(raw: str) -> tuple[Optional[str], str]:
    s = (raw or "").lower()
    if m := re.search(r"net\s*(\d+)|(\d+)\s*days?\s*net|(\d+)\s*days", s):
        n = next(g for g in m.groups() if g)
        return f"NET{n}", f"'{raw}' -> NET{n}"
    if "receipt" in s:
        return "DUE_ON_RECEIPT", "due on receipt"
    return None, f"unrecognised terms '{raw}'"


def _set(fv: FieldValue, value, note: str, ok: bool = True, assumed: bool = False) -> None:
    fv.normalized = value
    fv.normalization_note = note
    if not ok:
        fv.confidence = min(fv.confidence, AMBIGUOUS_CONFIDENCE)
    elif assumed:
        fv.confidence = min(fv.confidence, 0.8)


def normalize(inv: Invoice) -> dict:
    """Mutates `inv` in place. Returns a summary for the step log."""
    raws = [inv.fields[f].raw for f in MONEY_FIELDS if f in inv.fields]
    raws += [li.amount.raw for li in inv.lines] + [li.unit_price.raw for li in inv.lines]
    fmt, fmt_note = detect_number_format(raws)
    problems = []

    for name in MONEY_FIELDS:
        fv = inv.fields.get(name)
        if not fv or fv.raw is None:
            continue
        v, note = parse_number(fv.raw, fmt)
        _set(fv, str(v.quantize(Decimal("0.01"))) if v is not None else None, note, ok=v is not None)
        if v is None:
            problems.append(f"{name}: {note}")

    for li in inv.lines:
        li.description.normalized = " ".join((li.description.raw or "").split())
        li.description.normalization_note = "whitespace collapsed"
        for attr, places in (("quantity", None), ("unit_price", None), ("amount", "0.01")):
            fv = li.field(attr)
            v, note = parse_number(fv.raw, fmt)
            if v is not None and places:
                v = v.quantize(Decimal(places))
            _set(fv, str(v) if v is not None else None, note, ok=v is not None)
            if v is None:
                problems.append(f"line {li.index} {attr}: {note}")

    for name in DATE_FIELDS:
        fv = inv.fields.get(name)
        if not fv or fv.raw is None:
            continue
        d, note, assumed = parse_date(fv.raw, fmt)
        _set(fv, d.isoformat() if d else None, note, ok=d is not None, assumed=assumed)
        if d is None:
            problems.append(f"{name}: {note}")

    if (fv := inv.fields.get("invoice_number")) and fv.raw:
        _set(fv, *normalize_invoice_number(fv.raw))
    if (fv := inv.fields.get("po_number")) and fv.raw:
        _set(fv, re.sub(r"\s+", "", fv.raw).upper(), "uppercased, whitespace removed")
    if (fv := inv.fields.get("payment_terms")) and fv.raw:
        v, note = normalize_terms(fv.raw)
        _set(fv, v, note, ok=v is not None)
    if (fv := inv.fields.get("currency")) and fv.raw:
        code = fv.raw.strip().upper()
        ok = code in ISO_CURRENCIES
        _set(fv, code if ok else None, "ISO 4217 code" if ok else f"unknown currency '{fv.raw}'", ok=ok)
    for name in ("supplier_name", "supplier_tax_id", "bill_to"):
        if (fv := inv.fields.get(name)) and fv.raw:
            _set(fv, " ".join(fv.raw.split()), "whitespace collapsed")

    return {"number_format": fmt, "number_format_reason": fmt_note, "problems": problems}
