"""The LLM extractor's safety net: values must be found verbatim in the document, or they lose trust."""
import json
from types import SimpleNamespace

from invoiceflow.documents import DocumentText
from invoiceflow.extraction.claude import UNVERIFIED_CONFIDENCE, ClaudeExtractor

DOC = DocumentText(pages=["Acme Industrial Supplies Inc.\nInvoice Number: INV-9\nTotal: 1,080.00\n"
                          "Gloves 250 4.00 1,000.00"], method="text_layer")


class FakeClient:
    def __init__(self, payload):
        self.payload, self.calls = payload, 0
        self.messages = self

    def create(self, **kwargs):
        self.calls += 1
        assert kwargs["tool_choice"]["name"] == "record_invoice"
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=self.payload)])


def payload(**over):
    p = {k: None for k in ["supplier_name", "supplier_tax_id", "invoice_number", "invoice_date", "due_date",
                           "po_number", "bill_to", "currency", "payment_terms", "subtotal", "discount", "shipping",
                           "tax", "total"]}
    p.update(invoice_number="INV-9", invoice_number_quote="Invoice Number: INV-9", total="1,080.00",
             total_quote="Total: 1,080.00",
             line_items=[{"description": "Gloves", "quantity": "250", "unit_price": "4.00", "amount": "1,000.00",
                          "row_quote": "Gloves 250 4.00 1,000.00"}])
    p.update(over)
    return p


def test_verified_values_keep_base_confidence(tmp_path):
    ex = ClaudeExtractor(client=FakeClient(payload()), cache_dir=tmp_path)
    r = ex.extract(DOC, {"sha256": "x", "filename": "f.pdf"})
    assert r.fields["total"].confidence == 0.95
    assert r.fields["total"].evidence.snippet == "Total: 1,080.00"
    assert r.lines[0].amount.confidence == 0.95


def test_hallucinated_value_is_capped_and_flagged(tmp_path):
    ex = ClaudeExtractor(client=FakeClient(payload(po_number="PO-7777", po_number_quote="PO: PO-7777")),
                         cache_dir=tmp_path)
    r = ex.extract(DOC, {"sha256": "x", "filename": "f.pdf"})
    assert r.fields["po_number"].confidence == UNVERIFIED_CONFIDENCE
    assert r.fields["po_number"].evidence is None
    assert any("po_number" in w for w in r.warnings)


def test_cache_makes_second_call_free(tmp_path):
    client = FakeClient(payload())
    ClaudeExtractor(client=client, cache_dir=tmp_path).extract(DOC, {})
    ClaudeExtractor(client=client, cache_dir=tmp_path, replay_only=True).extract(DOC, {})
    assert client.calls == 1


# ---------------- strict schema, schema check, transport, fallback ----------------
import httpx  # noqa: E402
import pytest  # noqa: E402

from invoiceflow.extraction.claude import (ExtractorOutputError, ExtractorUnavailable,  # noqa: E402
                                           HttpxAnthropicClient, tool_definition)
from invoiceflow.extraction.fallback import DISAGREEMENT_CONFIDENCE, FallbackExtractor  # noqa: E402
from invoiceflow.extraction.heuristic import HeuristicExtractor  # noqa: E402
from invoiceflow.extraction.schema import payload_schema, validate  # noqa: E402


def _walk(schema):
    yield schema
    for v in schema.get("properties", {}).values():
        yield from _walk(v)
    if "items" in schema:
        yield from _walk(schema["items"])


def test_strict_tool_schema_is_closed_and_union_free():
    tool = tool_definition()
    assert tool["strict"] is True
    for node in _walk(tool["input_schema"]):
        assert not isinstance(node.get("type"), list), "union types count against strict-mode limits"
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])


def test_schema_invalid_payload_raises_and_is_not_cached(tmp_path):
    bad = payload(total=1080)                       # number instead of string
    with pytest.raises(ExtractorOutputError):
        ClaudeExtractor(client=FakeClient(bad), cache_dir=tmp_path).extract(DOC, {})
    assert not list(tmp_path.glob("*.json"))
    assert validate({"surprise": 1}, payload_schema())  # extra keys and missing keys are reported


def test_truncated_response_raises(tmp_path):
    class Truncating(FakeClient):
        def create(self, **kw):
            r = super().create(**kw)
            r.stop_reason = "max_tokens"
            return r
    with pytest.raises(ExtractorOutputError):
        ClaudeExtractor(client=Truncating(payload()), cache_dir=tmp_path).extract(DOC, {})


def test_no_api_key_means_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ExtractorUnavailable):
        ClaudeExtractor(cache_dir=tmp_path).extract(DOC, {})


def test_httpx_transport_sends_strict_tool_and_parses_tool_use(tmp_path):
    seen = {}

    def handler(request: httpx.Request):
        seen["headers"], seen["body"] = request.headers, json.loads(request.content)
        return httpx.Response(200, json={"stop_reason": "tool_use", "usage": {"input_tokens": 10, "output_tokens": 5},
                                         "content": [{"type": "tool_use", "id": "t1", "name": "record_invoice",
                                                      "input": payload()}]})
    client = HttpxAnthropicClient("test-key", transport=httpx.MockTransport(handler))
    r = ClaudeExtractor(client=client, cache_dir=tmp_path).extract(DOC, {"sha256": "x", "filename": "f.pdf"})
    assert r.fields["total"].confidence == 0.95
    assert seen["headers"]["x-api-key"] == "test-key" and seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["body"]["tools"][0]["strict"] is True
    assert seen["body"]["tool_choice"] == {"type": "tool", "name": "record_invoice"}


def test_http_overload_is_unavailable(tmp_path):
    client = HttpxAnthropicClient("k", transport=httpx.MockTransport(lambda r: httpx.Response(529, text="overloaded")))
    with pytest.raises(ExtractorUnavailable):
        ClaudeExtractor(client=client, cache_dir=tmp_path).extract(DOC, {})


def test_embedded_instructions_are_reported_not_obeyed(tmp_path):
    r = ClaudeExtractor(client=FakeClient(payload(instructions_detected=True)), cache_dir=tmp_path).extract(DOC, {})
    assert any("instructions addressed to automated systems" in w for w in r.warnings)


class _Boom:
    name, version = "claude", "test"

    def extract(self, doc, source):
        raise ExtractorUnavailable("ANTHROPIC_API_KEY is not set")


def test_fallback_uses_heuristic_and_says_why():
    fx = FallbackExtractor(_Boom(), HeuristicExtractor())
    r = fx.extract(DOC, {"sha256": "x", "filename": "f.pdf"})
    assert r.extractor == "heuristic"
    assert r.warnings[0].startswith("fallback: claude unavailable (ExtractorUnavailable")
    assert fx.stats["fallback"] == 1


def test_cross_check_disagreement_caps_confidence(tmp_path):
    claude = ClaudeExtractor(client=FakeClient(payload(invoice_number="INV-8", invoice_number_quote="INV-9")),
                             cache_dir=tmp_path)
    r = FallbackExtractor(claude, HeuristicExtractor()).extract(DOC, {"sha256": "x", "filename": "f.pdf"})
    assert r.extractor == "claude"
    assert r.fields["invoice_number"].confidence <= DISAGREEMENT_CONFIDENCE
    assert r.fields["total"].confidence == 0.95          # agreement keeps the verified confidence
    assert any("invoice_number" in w and "capped" in w for w in r.warnings)
