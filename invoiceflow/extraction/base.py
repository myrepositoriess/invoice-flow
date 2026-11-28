"""Extractor contract.

Every extractor (layout heuristics, Claude, a managed document-AI service) returns the same thing:
candidate values, each tied to a verbatim snippet in the document. Extractors never normalise,
never look anything up and never decide anything. That keeps them swappable and testable.
"""
from __future__ import annotations

from typing import Optional, Protocol

from pydantic import BaseModel

from ..documents import DocumentText
from ..models import Evidence, FieldValue, LineItem

# Base trust by how the text was obtained. OCR text is never trusted enough to skip a human check.
BASE_CONFIDENCE = {"text_layer": 0.95, "ocr": 0.75}


class ExtractionResult(BaseModel):
    extractor: str
    extractor_version: str
    fields: dict[str, FieldValue]
    lines: list[LineItem]
    warnings: list[str] = []


class Extractor(Protocol):
    name: str
    version: str

    def extract(self, doc: DocumentText, source: dict) -> ExtractionResult: ...


def locate(doc: DocumentText, snippet: str, source: dict) -> Optional[Evidence]:
    """Find a verbatim snippet in the document and return its evidence, or None if it isn't there.

    This is the check that turns 'the model says so' into 'the document says so'.
    """
    if not snippet:
        return None
    target = " ".join(snippet.split()).lower()
    for i, page in enumerate(doc.pages):
        for line in page.splitlines():
            if target in " ".join(line.split()).lower():
                start = page.find(line)
                return Evidence(document_sha=source.get("sha256", ""), filename=source.get("filename", ""),
                                page=i + 1, snippet=line.strip(), start=start, end=start + len(line),
                                text_method=doc.method)
    return None
