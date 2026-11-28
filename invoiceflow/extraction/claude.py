"""LLM extractor (Claude, structured output via tool use) with evidence verification and replay cache.

Same contract as the heuristic extractor. Three design choices worth defending:

  1. The model must quote the source text for every value (`*_quote`). We then search for that quote in
     the document. A value whose quote is not found is marked unverified and its confidence is capped,
     so it goes to a human. The model's own sense of certainty is never used as confidence.
  2. The model is told never to compute, infer or fill missing values: null is a valid answer.
  3. Responses are cached by (document text hash, prompt version, model). `replay` mode serves only from
     the cache, which makes demos and regression evals deterministic and free.

Status in this prototype: implemented and unit-tested with a fake client (tests/test_claude_extractor.py).
It was not run against the live API in the build environment (no outbound access).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from ..config import CLAUDE_MODEL, DATA_DIR
from ..documents import DocumentText
from ..models import FieldValue, LineItem
from .base import BASE_CONFIDENCE, ExtractionResult, locate

PROMPT_VERSION = "inv-extract-v3"
CACHE_DIR = DATA_DIR / "llm_cache"
UNVERIFIED_CONFIDENCE = 0.4

HEADER = ["supplier_name", "supplier_tax_id", "invoice_number", "invoice_date", "due_date", "po_number",
          "bill_to", "currency", "payment_terms", "subtotal", "discount", "shipping", "tax", "total"]

SYSTEM = """You extract data from supplier invoices for an accounts payable team.
Rules:
- Copy values exactly as printed. Do not convert formats, compute totals, or infer missing values.
- If a field is not printed on the document, return null for it. Never guess.
- For every value also return `<field>_quote`: the shortest verbatim text from the document that contains it.
- Line items: one entry per printed row, with the printed quantity, unit price and amount strings."""


def _tool_schema() -> dict:
    props: dict[str, Any] = {}
    for f in HEADER:
        props[f] = {"type": ["string", "null"]}
        props[f"{f}_quote"] = {"type": ["string", "null"]}
    props["line_items"] = {"type": "array", "items": {"type": "object", "properties": {
        "description": {"type": "string"}, "quantity": {"type": "string"}, "unit_price": {"type": "string"},
        "amount": {"type": "string"}, "row_quote": {"type": "string"}},
        "required": ["description", "quantity", "unit_price", "amount", "row_quote"]}}
    return {"name": "record_invoice", "description": "Record the fields printed on the invoice.",
            "input_schema": {"type": "object", "properties": props, "required": HEADER + ["line_items"]}}


class ClaudeExtractor:
    name = "claude"

    def __init__(self, client=None, model: str = CLAUDE_MODEL, replay_only: bool = False,
                 cache_dir: Path = CACHE_DIR):
        self.client, self.model, self.replay_only, self.cache_dir = client, model, replay_only, cache_dir
        self.version = f"{model}/{PROMPT_VERSION}"

    def _cache_key(self, doc: DocumentText) -> str:
        h = hashlib.sha256(("\f".join(doc.pages) + PROMPT_VERSION + self.model).encode()).hexdigest()
        return h[:24]

    def _call(self, doc: DocumentText) -> dict:
        path = self.cache_dir / f"{self._cache_key(doc)}.json"
        if path.exists():
            return json.loads(path.read_text())
        if self.replay_only:
            raise RuntimeError(f"replay mode: no cached response {path.name}")
        if self.client is None:
            import anthropic  # optional dependency
            self.client = anthropic.Anthropic()
        text = "\n\n".join(f"--- page {i + 1} ---\n{p}" for i, p in enumerate(doc.pages))
        resp = self.client.messages.create(
            model=self.model, max_tokens=2000, system=SYSTEM, tools=[_tool_schema()],
            tool_choice={"type": "tool", "name": "record_invoice"},
            messages=[{"role": "user", "content": f"Invoice text:\n{text}"}])
        out = next(b.input for b in resp.content if getattr(b, "type", "") == "tool_use")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=2))
        return out

    def extract(self, doc: DocumentText, source: dict) -> ExtractionResult:
        data = self._call(doc)
        base = BASE_CONFIDENCE[doc.method]
        warnings: list[str] = []
        fields: dict[str, FieldValue] = {}
        tag = f"{self.name}@{self.version}"

        def verified(value: Optional[str], quote: Optional[str]):
            ev = locate(doc, quote or value or "", source)
            ok = ev is not None and value is not None and " ".join(value.split()).lower() in \
                " ".join(ev.snippet.split()).lower()
            return ev, (base if ok else UNVERIFIED_CONFIDENCE), ok

        for f in HEADER:
            value = data.get(f)
            if value in (None, ""):
                continue
            ev, conf, ok = verified(value, data.get(f"{f}_quote"))
            if not ok:
                warnings.append(f"{f}: value not found verbatim in document; marked unverified")
            fields[f] = FieldValue(raw=value, extracted=value, extractor=tag, confidence=conf, evidence=ev)

        lines = []
        for i, row in enumerate(data.get("line_items") or [], start=1):
            ev = locate(doc, row.get("row_quote", ""), source)
            li = LineItem(index=i)
            for attr in ("description", "quantity", "unit_price", "amount"):
                v = row.get(attr)
                ok = ev is not None and v is not None and v in ev.snippet
                li.__setattr__(attr, FieldValue(raw=v, extracted=v, extractor=tag, evidence=ev,
                                                confidence=base if ok else UNVERIFIED_CONFIDENCE))
            lines.append(li)
        return ExtractionResult(extractor=self.name, extractor_version=self.version, fields=fields, lines=lines,
                                warnings=warnings)
