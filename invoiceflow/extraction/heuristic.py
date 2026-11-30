"""Layout-aware, label-driven extractor. Deterministic and offline.

It handles the label wording, column headers and number formats of the supplier layouts we have seen,
and it is the default so the prototype runs without network access and gives the same result every time.
In production it would sit beside an LLM/document-AI extractor (see claude.py) as a cheap first pass and
as a cross-check: agreement between two independent extractors is a much better confidence signal than
any self-reported score.
"""
from __future__ import annotations

import re
from typing import Optional

from ..documents import DocumentText
from ..models import FieldValue, LineItem
from .base import BASE_CONFIDENCE, ExtractionResult

HEADER_LABELS: dict[str, list[str]] = {
    "invoice_number": ["invoice number", "invoice no.", "invoice no", "invoice #", "rechnungsnummer"],
    "invoice_date": ["invoice date", "date of issue", "date"],
    "due_date": ["due date"],
    "po_number": ["po number", "purchase order", "order ref", "po #"],
    "payment_terms": ["payment terms", "terms"],
    "supplier_tax_id": ["tax id", "vat id", "vat no.", "ein"],
    "currency": ["currency"],
    "bill_to": ["bill to"],
}
TOTAL_LABELS: dict[str, list[str]] = {
    "subtotal": ["subtotal", "sub-total", "net amount"],
    "discount": ["discount"],
    "shipping": ["shipping", "freight", "delivery"],
    "tax": ["sales tax", "vat", "tax", "gst"],
    "total": ["total due", "amount due", "grand total", "total"],
}
TABLE_HEADER = re.compile(r"^(description|item)\b.*\b(qty|quantity)\b", re.I)
ROW = re.compile(r"^(?P<desc>.*?[A-Za-z].*?)\s+(?P<qty>\d[\d.,]*)\s+(?P<unit>[$€£]?\d[\d.,]*)\s+"
                 r"(?P<amt>[$€£]?\d[\d.,]*)\s*$")
MONEY = re.compile(r"[$€£]?-?\d[\d.,]*\d|[$€£]?\d")
ISO_CCY = re.compile(r"\b(USD|EUR|GBP|CAD|AUD|CHF|JPY|INR)\b")
SYMBOL_CCY = {"€": "EUR", "£": "GBP"}       # "$" is deliberately absent: it is ambiguous


def _label_regex(labels: list[str]) -> re.Pattern:
    alts = "|".join(re.escape(lab) for lab in sorted(labels, key=len, reverse=True))
    return re.compile(rf"^\s*(?P<label>{alts})(?=$|[\s:#.(])\s*(?P<rest>.*)$", re.I)


HEADER_RX = {k: _label_regex(v) for k, v in HEADER_LABELS.items()}
TOTAL_RX = {k: _label_regex(v) for k, v in TOTAL_LABELS.items()}


class HeuristicExtractor:
    name = "heuristic"
    version = "1.3.0"

    def extract(self, doc: DocumentText, source: dict) -> ExtractionResult:
        base = BASE_CONFIDENCE[doc.method]
        fields: dict[str, FieldValue] = {}
        lines: list[LineItem] = []
        warnings: list[str] = []

        def ev(page_no: int, line: str):
            page = doc.pages[page_no]
            start = page.find(line)
            from ..models import Evidence
            return Evidence(document_sha=source.get("sha256", ""), filename=source.get("filename", ""),
                            page=page_no + 1, snippet=line.strip(), start=start if start >= 0 else None,
                            end=start + len(line) if start >= 0 else None, text_method=doc.method)

        def put(name: str, raw: str, page_no: int, line: str, conf: float = base):
            if name in fields:      # first occurrence wins; a second, different one is a conflict
                if fields[name].raw != raw:
                    warnings.append(f"conflicting values for {name}: '{fields[name].raw}' vs '{raw}'")
                    fields[name].confidence = min(fields[name].confidence, 0.5)
                return
            fields[name] = FieldValue(raw=raw, extracted=raw, extractor=f"{self.name}@{self.version}",
                                      confidence=conf, evidence=ev(page_no, line))

        for p, page in enumerate(doc.pages):
            page_lines = [ln for ln in page.splitlines() if ln.strip()]
            if p == 0 and page_lines:
                put("supplier_name", page_lines[0].strip(), 0, page_lines[0])

            table_start = next((i for i, ln in enumerate(page_lines) if TABLE_HEADER.search(ln)), None)
            header_part = page_lines if table_start is None else page_lines[:table_start]
            body_part = [] if table_start is None else page_lines[table_start + 1:]

            # ---- header block: "Label: value" lines ----
            for i, ln in enumerate(header_part):
                for fname, rx in HEADER_RX.items():
                    m = rx.match(ln)
                    if not m:
                        continue
                    value = m.group("rest").strip().lstrip(":#").strip()
                    if fname == "bill_to" and not value and i + 1 < len(header_part):
                        value, ln = header_part[i + 1].strip(), header_part[i + 1]
                    if fname == "po_number" and not re.search(r"\d", value):
                        continue        # e.g. "PO Box" in an address
                    if value:
                        put(fname, value, p, ln)
                    break

            # ---- line items, then totals ----
            in_totals = False
            for ln in body_part:
                # a full table row wins over a label: "Freight forwarding 1 1,850.00 1,850.00" is an item
                row = None if in_totals else ROW.match(ln.strip())
                total_hit = None if row else next(((k, rx.match(ln)) for k, rx in TOTAL_RX.items()
                                                   if rx.match(ln)), None)
                if total_hit:
                    in_totals = True
                    fname, m = total_hit
                    rest = m.group("rest")
                    # the amount is the last number on the line that is not a rate ("19%", "8.00%")
                    amounts = [t.group().strip() for t in MONEY.finditer(rest)
                               if not rest[t.end():].lstrip().startswith("%")]
                    if amounts:
                        put(fname, amounts[-1], p, ln)
                    if fname == "total":
                        ccy = ISO_CCY.search(ln)
                        if ccy:
                            put("currency", ccy.group(1), p, ln)
                        else:
                            sym = next((s for s in SYMBOL_CCY if s in ln), None)
                            if sym:
                                put("currency", SYMBOL_CCY[sym], p, ln, conf=min(base, 0.9))
                    continue
                if in_totals:
                    continue
                m = row
                if m:
                    item = LineItem(index=len(lines) + 1)
                    for attr, grp in (("description", "desc"), ("quantity", "qty"), ("unit_price", "unit"),
                                      ("amount", "amt")):
                        raw = m.group(grp).strip()
                        setattr(item, attr, FieldValue(raw=raw, extracted=raw, extractor=f"{self.name}@{self.version}",
                                                       confidence=base, evidence=ev(p, ln)))
                    lines.append(item)
                elif ln.strip():
                    warnings.append(f"unparsed table line: {ln.strip()[:60]}")

        if not lines:
            warnings.append("no line items found")
        return ExtractionResult(extractor=self.name, extractor_version=self.version, fields=fields, lines=lines,
                                warnings=warnings)


def get_extractor(name: Optional[str] = None):
    from ..config import EXTRACTOR
    name = name or EXTRACTOR
    if name == "heuristic":
        return HeuristicExtractor()
    if name in ("claude", "replay"):
        # LLM first, heuristic as fallback and cross-check (see extraction/fallback.py)
        from .claude import ClaudeExtractor
        from .fallback import FallbackExtractor
        return FallbackExtractor(ClaudeExtractor(replay_only=(name == "replay")), HeuristicExtractor())
    if name in ("claude-only", "replay-only"):
        # the raw model with no fallback or cross-check: for measuring the model itself
        from .claude import ClaudeExtractor
        return ClaudeExtractor(replay_only=(name == "replay-only"))
    raise ValueError(f"unknown extractor {name}")
