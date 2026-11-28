"""The LLM extractor's safety net: values must be found verbatim in the document, or they lose trust."""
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
