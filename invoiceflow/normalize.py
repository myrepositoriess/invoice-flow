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
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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
    if m := re.search(r"net\s*(\d+)|\bn\s*/\s*(\d+)|(\d+)\s*days?\s*net|(\d+)\s*days", s):
        n = next(g for g in m.groups() if g)
        return f"NET{n}", f"'{raw}' -> NET{n}"
    if "receipt" in s:
        return "DUE_ON_RECEIPT", "due on receipt"
    return None, f"unrecognised terms '{raw}'"


# ---- early-payment discount terms ("2/10 Net 30": 2% off if paid within 10 days, otherwise net 30) ----
# Read from the printed payment terms only. A percentage and a day count are both required: a lone "2%" is
# reported as unclear, never completed with a guessed number of days.
EARLY_SLASH = re.compile(r"(?<![\d./,])(?P<pct>\d{1,2}(?:[.,]\d{1,3})?)\s*%?\s*/\s*(?P<days>\d{1,3})(?![\d/])"
                         r"(?:\s*days?\b)?", re.I)
EARLY_PCT = re.compile(r"(?<![\d./,])(?P<pct>\d{1,2}(?:[.,]\d{1,3})?)\s*%\s*(?:discount\s*)?"
                       r"(?:(?:if\s+)?(?:paid\s+)?(?:within|in)\s+|/\s*)?(?P<days>\d{1,3})(?!\d)"
                       r"(?:\s*(?:calendar\s+)?days?\b)?", re.I)
NOT_A_DISCOUNT = re.compile(r"late|penalt|interest|surcharge|fee|per\s+month|monthly", re.I)
EARLY_CANONICAL = re.compile(r"(\d{1,2}(?:\.\d{1,3})?)/(\d{1,3})")


@dataclass(frozen=True)
class EarlyPayment:
    pct: Decimal
    days: int
    span: tuple[int, int]        # where it sits in the printed terms, so the net terms can be read without it

    @property
    def canonical(self) -> str:
        return f"{self.pct.normalize():f}/{self.days}"


def find_early_payment(raw: str) -> Optional[EarlyPayment]:
    s = raw or ""
    for rx in (EARLY_SLASH, EARLY_PCT):
        if rx is EARLY_PCT and NOT_A_DISCOUNT.search(s):
            continue                                    # "1.5% 30 days late fee" is not a discount
        for m in rx.finditer(s):
            if rx is EARLY_SLASH and re.search(r"\b(net|n)\s*$", s[:m.start()], re.I):
                continue                                # "Net 30/60" is two net periods, not a discount
            pct, days = Decimal(m["pct"].replace(",", ".")), int(m["days"])
            if 0 < pct < 100 and 1 <= days <= 365:
                return EarlyPayment(pct, days, m.span())
    return None


def mentions_discount(raw: str) -> bool:
    """Terms that talk about a discount (or carry a bare percentage) but gave no readable percentage and days."""
    s = raw or ""
    return bool(re.search(r"discount|\bdisc\b", s, re.I) or (re.search(r"\d\s*%", s) and not NOT_A_DISCOUNT.search(s)))


def parse_early_value(value) -> Optional[tuple[Decimal, int]]:
    """'2/10' -> (Decimal('2'), 10). Anything else, including a reviewer's 'none', is no early-payment terms."""
    m = EARLY_CANONICAL.fullmatch(str(value).strip()) if value not in (None, "") else None
    return (Decimal(m[1]), int(m[2])) if m else None


def early_payment(inv: Invoice) -> Optional[dict]:
    """The invoice's early-payment terms as facts for the rules and the P2P payload; None if it has none.

    The deadline counts from the invoice date, the usual reading of "2/10 Net 30". Nothing here changes the
    invoice total: the discount is a payment-time term, taken (or not) when the invoice is paid."""
    parsed = parse_early_value(inv.val("early_payment_terms"))
    if not parsed:
        return None
    pct, days = parsed
    out = {"discount_pct": f"{pct:f}", "discount_days": days, "net_days": None, "discount_deadline": None,
           "counted_from": "invoice_date"}
    if m := re.fullmatch(r"NET(\d+)", str(inv.val("payment_terms") or "")):
        out["net_days"] = int(m[1])
    try:
        out["discount_deadline"] = (date.fromisoformat(inv.val("invoice_date")) + timedelta(days=days)).isoformat()
    except (TypeError, ValueError):
        pass
    return out


def _derive_early_payment(inv: Invoice, terms: FieldValue, early: Optional[EarlyPayment], confidence: float) -> None:
    """Record the early-payment terms as their own field, with the same printed line as evidence."""
    if not early and not mentions_discount(terms.raw):
        return
    fv = inv.f("early_payment_terms")                  # a reviewer's correction layer, if any, is left alone
    fv.extractor, fv.evidence, fv.confidence = terms.extractor, terms.evidence, confidence
    if early:
        fv.raw = fv.extracted = terms.raw[early.span[0]:early.span[1]].strip()
        _set(fv, early.canonical, f"{early.pct:f}% off if paid within {early.days} days (read from '{terms.raw}')")
    else:
        fv.raw = fv.extracted = terms.raw
        _set(fv, None, f"terms mention a discount but no percentage and days could be read from '{terms.raw}'",
             ok=False)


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
        early = find_early_payment(fv.raw)
        if not early:
            v, note = normalize_terms(fv.raw)
        else:
            # read the net days without the early-payment clause: "2% 10 days, Net 30" is NET30, not NET10
            net_text = f"{fv.raw[:early.span[0]]} {fv.raw[early.span[1]:]}".strip(" ,;:/-")
            v, note = normalize_terms(net_text) if net_text else (None, f"no net terms in '{fv.raw}'")
        terms_confidence = fv.confidence
        _set(fv, v, note, ok=v is not None)
        _derive_early_payment(inv, fv, early, terms_confidence)
    if (fv := inv.fields.get("currency")) and fv.raw:
        code = fv.raw.strip().upper()
        ok = code in ISO_CURRENCIES
        _set(fv, code if ok else None, "ISO 4217 code" if ok else f"unknown currency '{fv.raw}'", ok=ok)
    for name in ("supplier_name", "supplier_tax_id", "bill_to"):
        if (fv := inv.fields.get(name)) and fv.raw:
            _set(fv, " ".join(fv.raw.split()), "whitespace collapsed")

    return {"number_format": fmt, "number_format_reason": fmt_note, "problems": problems}
