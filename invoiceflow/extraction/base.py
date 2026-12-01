"""Extractor contract.

Every extractor (layout heuristics, Grok, a managed document-AI service) returns the same thing:
candidate values, each tied to a verbatim snippet in the document. Extractors never normalise,
never look anything up and never decide anything. That keeps them swappable and testable.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional, Protocol

from pydantic import BaseModel

from ..documents import DocumentText
from ..models import Evidence, FieldValue, LineItem

# Base trust by how the text was obtained. OCR text is never trusted enough to skip a human check.
BASE_CONFIDENCE = {"text_layer": 0.95, "ocr": 0.75}

# A value must be found on the line the model cites or on a directly adjacent line (label-above-value layouts).
GROUNDING_WINDOW = 1


class ExtractionResult(BaseModel):
    extractor: str
    extractor_version: str
    fields: dict[str, FieldValue]
    lines: list[LineItem]
    warnings: list[str] = []
    # Filled by LLM extractors: values that failed the grounding check (field -> reason) and, if any line item
    # failed it, the reason. Rejected values are never part of `fields` / `lines`.
    rejected: dict[str, str] = {}
    lines_rejected: Optional[str] = None
    # Document lines that look like instructions addressed to automated systems (reported, never obeyed).
    flags: list[str] = []


class Extractor(Protocol):
    name: str
    version: str

    def extract(self, doc: DocumentText, source: dict) -> ExtractionResult: ...


def _norm(text: str) -> str:
    return " ".join(text.split())


def locate(doc: DocumentText, snippet: str, source: dict) -> Optional[Evidence]:
    """Find a verbatim snippet in the document and return its evidence, or None if it isn't there."""
    if not snippet:
        return None
    target = _norm(snippet).lower()
    for i, page in enumerate(doc.pages):
        for line in page.splitlines():
            if target in _norm(line).lower():
                return _evidence(doc, source, i, page, line)
    return None


def _evidence(doc: DocumentText, source: dict, page_no: int, page: str, line: str) -> Evidence:
    start = page.find(line)
    return Evidence(document_sha=source.get("sha256", ""), filename=source.get("filename", ""),
                    page=page_no + 1, snippet=line.strip(), start=start, end=start + len(line),
                    text_method=doc.method)


def _contains_value(line: str, value: str) -> bool:
    """Verbatim (case-sensitive, whitespace-normalised) match on token boundaries, so "1" is not found inside
    "1,080.00" and "80.00" is not found inside "1,080.00"."""
    pat = r"(?<!\w)(?<!\w[.,])" + re.escape(_norm(value)) + r"(?!\w)(?![.,]\w)"
    return re.search(pat, _norm(line)) is not None


def ground(doc: DocumentText, value: str, quote: str, source: dict, blocked: Iterable[str] = (),
           window: int = GROUNDING_WINDOW) -> tuple[Optional[Evidence], Optional[str]]:
    """The check that turns 'the model says so' into 'the document says so'.

    The model cites a line (`quote`). The value is accepted only if it appears verbatim on a line that contains
    that quote, or within `window` non-blank lines of it. Returns (evidence, None) when grounded, otherwise
    (None, reason). Lines in `blocked` (embedded instructions) are never accepted as a source.
    """
    if not value or not value.strip():
        return None, "empty value"
    if not quote or not quote.strip():
        return None, "no line cited"
    q = _norm(quote).lower()
    block = {_norm(b) for b in blocked}
    cited_somewhere = cited_blocked = False
    for p, page in enumerate(doc.pages):
        lines = [ln for ln in page.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            if q not in _norm(ln).lower():
                continue
            if _norm(ln) in block:
                cited_blocked = True
                continue
            cited_somewhere = True
            # nearest line first: the cited line itself, then the lines around it
            for j in sorted(range(max(0, i - window), min(len(lines), i + window + 1)), key=lambda k: abs(k - i)):
                if _norm(lines[j]) not in block and _contains_value(lines[j], value):
                    return _evidence(doc, source, p, page, lines[j]), None
    if not cited_somewhere:
        return None, ("cited line is an embedded instruction" if cited_blocked
                      else "cited line not found in document")
    return None, "value not found verbatim on or near the cited line"
