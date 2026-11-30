"""Document reading: text layer first, OCR only when there is no usable text layer.

The result records *how* the text was obtained, because that changes how far we trust it downstream.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class UnsupportedDocument(Exception):
    pass


@dataclass
class DocumentText:
    pages: list[str]
    method: str          # text_layer | ocr

    def to_dict(self) -> dict:
        return {"pages": self.pages, "method": self.method}

    @classmethod
    def from_dict(cls, d: dict) -> "DocumentText":
        return cls(d["pages"], d["method"])


MIN_TEXT_CHARS = 40
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}


def read_document(path: Path) -> DocumentText:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            pages = [(p.extract_text() or "") for p in pdf.pages]
        if sum(len(p.strip()) for p in pages) >= MIN_TEXT_CHARS:
            return DocumentText(pages, "text_layer")
        return DocumentText(_ocr_pdf(path), "ocr")
    if suffix in IMAGE_SUFFIXES:
        from PIL import Image
        return DocumentText([_ocr_image(Image.open(path))], "ocr")
    if suffix == ".txt":
        return DocumentText([path.read_text()], "text_layer")
    raise UnsupportedDocument(f"unsupported attachment type {suffix}")


def _ocr_pdf(path: Path) -> list[str]:
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(path))
    return [_ocr_image(page.render(scale=3).to_pil()) for page in pdf]


def _ocr_image(img) -> str:
    import pytesseract
    text = pytesseract.image_to_string(img.convert("L"), config="--psm 4")
    # collapse the blank lines tesseract inserts between blocks
    return "\n".join(line for line in text.splitlines() if line.strip())


def classify(doc: DocumentText) -> tuple[str, str]:
    """Deterministic triage. Returns (document_type, reason).

    Conservative by design: anything that is not clearly an invoice is kept out of the invoice workflow
    but still archived with its email. Nobody reviews archived documents yet: a triage queue with a
    reclassify action is planned for v1.1 (docs/ARCHITECTURE.md, section 2).
    """
    text = "\n".join(doc.pages).lower()
    head = "\n".join(text.splitlines()[:8])
    for marker in ("statement of account", "remittance advice", "credit note", "purchase order acknowledgement"):
        if marker in head:
            return "not_invoice", f"header says '{marker}'"
    import re
    if re.search(r"^\s*(invoice\s*(number|no\.?|#)|rechnungsnummer)", text, re.M):
        if re.search(r"^\s*(total|amount due|grand total)", text, re.M):
            return "invoice", "has invoice-number label and a total"
        return "invoice", "has invoice-number label (no total found)"
    # Looks billing-like but not in a shape we recognise: keep it in the workflow and let a human triage.
    # Misfiling a real invoice as "not an invoice" is the expensive mistake (late payment, lost discount).
    if re.search(r"\b(invoice|bill|rechnung|factura|facture)\b", head) and \
            re.search(r"\b(total|balance due|amount due|due)\b", text):
        return "uncertain", "billing words present but no recognised invoice-number label"
    return "not_invoice", "no invoice-number label or billing language found"
