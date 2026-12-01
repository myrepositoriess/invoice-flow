"""Generate the demo set: a small synthetic invoice corpus, its inbox emails and labels.

These are fixtures for the unit tests and `python -m invoiceflow demo`. The evaluation corpus is the matrix set in
sample_inv/ (TC-01..TC-39), which also carries this set's rounding, legacy-duplicate and unseen-layout scenarios.

Why synthetic: no real supplier PII, and every business rule in the brief gets at least one targeted case.
Each scenario maps to exactly one behaviour we want to prove (see `expected_route`).

Three deliberately different layouts (label wording, date formats, number formats, table headers)
stand in for supplier variety; a fourth ("D", scenario 18) is a layout the extractor was never built for,
to prove that an unknown format fails safe to a human instead of being guessed. One invoice is rasterised to PNG to force the OCR path.

Run:  python scripts/generate_samples.py
"""
from __future__ import annotations

import json
import random
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "data" / "documents"
INBOX = ROOT / "data" / "inbox"
LABELS = ROOT / "data" / "demo"

Q = Decimal("0.01")

SUPPLIERS = {
    "acme": dict(name="Acme Industrial Supplies Inc.", addr=["2200 Foundry Road", "Cleveland, OH 44114"],
                 tax=("Tax ID", "US-12-3456789"), id="SUP-001"),
    "northwind": dict(name="Northwind Cloud Services LLC", addr=["88 Harbor Way, Suite 400", "Seattle, WA 98101"],
                      tax=("EIN", "US-98-7654321"), id="SUP-002"),
    "globex_consulting": dict(name="Globex Consulting GmbH", addr=["Friedrichstrasse 12", "10117 Berlin"],
                              tax=("VAT ID", "DE123456789"), id="SUP-003"),
    "globex_short": dict(name="Globex", addr=["Unit 4, Dockside Park", "Felixstowe IP11 3TW"], tax=None,
                         id="SUP-004"),
    "initech": dict(name="Initech Hardware Corp", addr=["4120 Freidrich Lane", "Austin, TX 78744"],
                    tax=("Tax ID", "US-55-0000555"), id="SUP-005"),
    "umbrella": dict(name="Umbrella Office Supplies LLC", addr=["15 Raccoon Street", "Denver, CO 80202"],
                     tax=("Tax ID", "US-66-1212121"), id="SUP-006"),
}

BILL_TO = {
    "TG-US": ["TechGlobal Inc.", "100 Market Street", "San Francisco, CA 94105"],
    "TG-UK": ["TechGlobal Ltd", "1 Canada Square", "London E14 5AB"],
    "TG-DE": ["TechGlobal GmbH", "Leopoldstrasse 50", "80802 Munich"],
}


@dataclass
class Spec:
    id: str
    template: str            # A | B | C
    supplier: str
    entity: str
    invoice_number: str
    invoice_date: date
    currency: str
    lines: list               # (description, qty, unit_price str)
    po: str | None = None
    terms: str = "Net 30"
    tax_rate: str = "0"
    tax_label: str = "Tax"
    total_override: str | None = None
    footer: str | None = None
    raster: bool = False
    expected_route: str = "AUTO_SUBMIT"
    note: str = ""
    extras: dict = field(default_factory=dict)

    # computed
    def amounts(self):
        line_amounts = [(Decimal(q) * Decimal(u)).quantize(Q) for _, q, u in self.lines]
        subtotal = sum(line_amounts, Decimal("0")).quantize(Q)
        tax = (subtotal * Decimal(self.tax_rate)).quantize(Q, rounding=ROUND_HALF_UP)
        total = Decimal(self.total_override) if self.total_override else subtotal + tax
        return line_amounts, subtotal, tax, total


def money(v: Decimal, eu: bool) -> str:
    s = f"{v:,.2f}"
    if eu:
        s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    return s


def qty(v) -> str:
    return str(v)


def fmt_date(d: date, template: str) -> str:
    if template == "A":
        return d.strftime("%b %d, %Y")
    if template == "B":
        return d.strftime("%m/%d/%Y")
    return d.strftime("%d.%m.%Y")


def render_pdf(spec: Spec, path: Path) -> None:
    sup = SUPPLIERS[spec.supplier]
    eu = spec.template == "C"
    line_amounts, subtotal, tax, total = spec.amounts()
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.setTitle(f"Invoice {spec.invoice_number}")
    y = 800

    def text(s, x=50, size=10, bold=False):
        nonlocal y
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        c.drawString(x, y, s)
        y -= size + 6

    text(sup["name"], size=16, bold=True)
    for a in sup["addr"]:
        text(a)
    if sup["tax"]:
        text(f"{sup['tax'][0]}: {sup['tax'][1]}")
    y -= 10
    text({"A": "INVOICE", "B": "TAX INVOICE", "C": "INVOICE / RECHNUNG", "D": "INVOICE"}[spec.template], size=14, bold=True)

    if spec.template == "A":
        text(f"Invoice Number: {spec.invoice_number}")
        text(f"Invoice Date: {fmt_date(spec.invoice_date, 'A')}")
        if spec.po:
            text(f"PO Number: {spec.po}")
        text(f"Terms: {spec.terms}")
        text(f"Currency: {spec.currency}")
        y -= 6
        text("Bill To:", bold=True)
        for b in BILL_TO[spec.entity]:
            text(b)
        header = ("Description", "Qty", "Unit Price", "Amount")
    elif spec.template == "B":
        text(f"Invoice # {spec.invoice_number}")
        text(f"Date: {fmt_date(spec.invoice_date, 'B')}")
        if spec.po:
            text(f"Purchase Order: {spec.po}")
        text(f"Payment Terms: {spec.terms}")
        y -= 6
        text(f"Bill To: {BILL_TO[spec.entity][0]}")
        text(", ".join(BILL_TO[spec.entity][1:]))
        header = ("Item", "Quantity", "Rate", "Line Total")
    elif spec.template == "D":
        text(f"Bill No {spec.invoice_number}")
        text(f"Issued {spec.invoice_date.isoformat()}")
        if spec.po:
            text(f"Your order {spec.po}")
        y -= 6
        text(f"Customer: {BILL_TO[spec.entity][0]}")
        header = ("Item description", "Units", "Each", "Line value")
    else:
        text(f"Invoice No.: {spec.invoice_number}")
        text(f"Date: {fmt_date(spec.invoice_date, 'C')}")
        if spec.po:
            text(f"Order Ref: {spec.po}")
        text(f"Payment Terms: {spec.terms}")
        y -= 6
        text("Bill To:", bold=True)
        for b in BILL_TO[spec.entity]:
            text(b)
        header = ("Description", "Qty", "Unit Price", "Amount")

    y -= 14
    cols = (50, 340, 430, 540)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(cols[0], y, header[0])
    for x, h in zip(cols[1:], header[1:]):
        c.drawRightString(x, y, h)
    y -= 4
    c.line(50, y, 545, y)
    y -= 14
    c.setFont("Helvetica", 10)
    for (desc, q, u), amt in zip(spec.lines, line_amounts):
        c.drawString(cols[0], y, desc)
        c.drawRightString(cols[1], y, qty(q))
        c.drawRightString(cols[2], y, money(Decimal(u), eu))
        c.drawRightString(cols[3], y, money(amt, eu))
        y -= 16
    y -= 4
    c.line(300, y, 545, y)
    y -= 16

    def total_line(label, value):
        nonlocal y
        c.drawString(330, y, label)
        c.drawRightString(540, y, value)
        y -= 16

    pct = f"{Decimal(spec.tax_rate) * 100:.4g}%"
    if spec.template == "A":
        total_line("Subtotal:", money(subtotal, eu))
        total_line(f"{spec.tax_label} ({pct}):", money(tax, eu))
        c.setFont("Helvetica-Bold", 10)
        total_line("Total:", money(total, eu))
    elif spec.template == "B":
        total_line("Subtotal", "$" + money(subtotal, eu))
        total_line("Sales Tax", "$" + money(tax, eu))
        c.setFont("Helvetica-Bold", 10)
        total_line(f"Amount Due ({spec.currency})", "$" + money(total, eu))
    elif spec.template == "D":
        total_line("Net", money(subtotal, eu))
        total_line("Sales tax", money(tax, eu))
        c.setFont("Helvetica-Bold", 10)
        total_line(f"Balance due {spec.currency}", money(total, eu))
    else:
        total_line("Net Amount:", money(subtotal, eu))
        total_line(f"VAT {pct}:", money(tax, eu))
        c.setFont("Helvetica-Bold", 10)
        total_line(f"Total {spec.currency}:", money(total, eu))

    c.setFont("Helvetica", 8)
    if spec.footer:
        c.drawString(50, 60, spec.footer)
    c.drawString(50, 45, "Please remit to the bank account on file. Thank you for your business.")
    c.showPage()
    c.save()


def rasterize(pdf_path: Path, png_path: Path) -> None:
    """Turn the PDF into a slightly degraded scan: grey background noise and a small rotation."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    page = pdfium.PdfDocument(str(pdf_path))[0]
    img = page.render(scale=2.2).to_pil().convert("L")
    rng = random.Random(13)
    px = img.load()
    w, h = img.size
    for _ in range(w * h // 60):
        x, y = rng.randrange(w), rng.randrange(h)
        px[x, y] = max(0, px[x, y] - rng.randrange(40, 120))
    img = img.rotate(0.6, fillcolor=255, expand=False).filter(ImageFilter.GaussianBlur(0.6))
    img.save(png_path)


def render_statement(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    y = 800
    for s, size in [("Acme Industrial Supplies Inc.", 16), ("STATEMENT OF ACCOUNT", 14),
                    ("Customer: TechGlobal Inc.", 10), ("Statement date: Nov 20, 2026", 10),
                    ("Open items", 11), ("Invoice INV-2026-0950   Oct 02, 2026   1,240.00", 10),
                    ("Invoice INV-2026-0981   Oct 19, 2026     860.00", 10),
                    ("Balance outstanding: 2,100.00 USD", 10),
                    ("This is not an invoice. Please do not pay from this statement.", 9)]:
        c.setFont("Helvetica", size)
        c.drawString(50, y, s)
        y -= size + 8
    c.showPage()
    c.save()


D = date
SPECS = [
    Spec("01_clean_po", "A", "acme", "TG-US", "INV-2026-1001", D(2026, 11, 3), "USD",
         [("Industrial safety gloves (box)", 500, "4.00"), ("Hard hats, class E", 100, "18.50")],
         po="PO-1001", tax_rate="0.08", note="Clean PO invoice: everything reconciles"),
    Spec("02_price_variance", "B", "northwind", "TG-US", "NW-88123", D(2026, 11, 18), "USD",
         [("Cloud compute - monthly commitment", 1, "12360.00"), ("Premium support plan - monthly", 1, "2500.00")],
         po="PO-1002", terms="Net 45", expected_route="PO_DISCREPANCY", note="Unit price 3% above PO line"),
    Spec("03_eu_over_balance", "C", "globex_consulting", "TG-DE", "RE-2026-044", D(2026, 11, 3), "EUR",
         [("Senior consulting days", 10, "1200.00")], po="PO-1004", terms="30 days net", tax_rate="0.19",
         expected_route="PO_DISCREPANCY", note="European formats; subtotal 12,000 exceeds PO balance 6,000"),
    Spec("04_closed_po", "A", "acme", "TG-US", "INV-2026-1050", D(2026, 11, 10), "USD",
         [("Safety goggles", 100, "6.00")], po="PO-1003", tax_rate="0.08",
         expected_route="PO_DISCREPANCY", note="References a closed PO"),
    Spec("05_ambiguous_supplier", "A", "globex_short", "TG-UK", "GX-7781", D(2026, 11, 12), "GBP",
         [("Freight forwarding - October", 1, "1850.00")], tax_rate="0.20", tax_label="VAT",
         expected_route="SUPPLIER_RESOLUTION", note="'Globex' matches two suppliers; no tax id, no PO"),
    Spec("06_non_po", "B", "umbrella", "TG-US", "UOS-5531", D(2026, 11, 14), "USD",
         [("Printer paper A4 (case)", 10, "42.50"), ("Toner cartridge, black", 2, "89.00")],
         terms="Net 15", tax_rate="0.0825", expected_route="NONPO_APPROVAL", note="Legitimate non-PO invoice"),
    Spec("08_resent_invoice", "A", "acme", "TG-US", "INV-2026-1001", D(2026, 11, 3), "USD",
         [("Industrial safety gloves (box)", 500, "4.00"), ("Hard hats, class E", 100, "18.50")],
         po="PO-1001", tax_rate="0.08", footer="Re-sent copy - original sent Nov 03, 2026",
         expected_route="DUPLICATE", note="Same invoice as 01, new email, different file bytes"),
    Spec("09a_two_invoices_northwind", "B", "northwind", "TG-US", "NW-88200", D(2026, 11, 19), "USD",
         [("Premium support plan - monthly", 1, "2500.00")], po="PO-1002", terms="Net 45",
         note="First of two invoices in one email"),
    Spec("09b_two_invoices_acme", "A", "acme", "TG-US", "INV-2026-1060", D(2026, 11, 19), "USD",
         [("Industrial safety gloves (box)", 100, "4.00")], po="PO-1001", tax_rate="0.08",
         note="Second of two invoices in one email"),
    Spec("11_rounding_within_tolerance", "A", "acme", "TG-US", "INV-2026-1070", D(2026, 11, 20), "USD",
         [("Hard hats, class E", 10, "18.50")], po="PO-1001", tax_rate="0.08", total_override="200.60",
         note="Stated total is 0.80 above computed: inside the $1.00 tolerance"),
    Spec("12_total_mismatch", "B", "northwind", "TG-US", "NW-88300", D(2026, 11, 20), "USD",
         [("Premium support plan - monthly", 1, "2500.00")], po="PO-1002", terms="Net 45",
         total_override="2505.00", expected_route="NEEDS_CORRECTION", note="Stated total is 5.00 off"),
    Spec("13_scanned_invoice", "A", "acme", "TG-US", "INV-2026-1080", D(2026, 11, 21), "USD",
         [("Industrial safety gloves (box)", 50, "4.00")], po="PO-1001", tax_rate="0.08", raster=True,
         expected_route="NEEDS_CORRECTION", note="Image-only scan: OCR path, confidence capped"),
    Spec("14_downstream_timeout", "B", "northwind", "TG-US", "NW-88400", D(2026, 11, 21), "USD",
         [("Premium support plan - monthly", 1, "2500.00")], po="PO-1002", terms="Net 45",
         note="P2P accepts but the response is lost", extras={"fault": "drop_response"}),
    Spec("15_inactive_supplier", "A", "initech", "TG-US", "IH-3001", D(2026, 11, 22), "USD",
         [("Rack mount rails", 4, "65.00")], tax_rate="0.08", expected_route="SUPPLIER_ISSUE",
         note="Supplier is inactive in the master"),
    Spec("16_legacy_duplicate", "A", "acme", "TG-US", "INV-2024-0077", D(2024, 6, 12), "USD",
         [("Industrial safety gloves (box)", 250, "4.00")], po="PO-1001", tax_rate="0.08",
         expected_route="DUPLICATE", note="Already in the Invoice Registry from a 2024 manual process"),
    Spec("18_unseen_layout", "D", "acme", "TG-US", "AC-55120", D(2026, 11, 23), "USD",
         [("Industrial safety gloves (box)", 100, "4.00")], po="PO-1001", tax_rate="0.08",
         expected_route="NEEDS_CORRECTION",
         note="Layout the extractor has never seen: it must fail safe (to a human), not guess"),
]


def email(mid: str, subject: str, body: str, attachments: list[str], received: str,
          sender: str = "ar@supplier.example") -> dict:
    return {"message_id": mid, "from": sender, "to": "invoices@techglobal.example", "subject": subject,
            "received_at": received, "body": body,
            "attachments": [{"filename": Path(a).name, "path": f"data/documents/{Path(a).name}"}
                            for a in attachments]}


def main() -> None:
    for d in (DOCS, INBOX, LABELS):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    label_docs: dict = {}
    files: dict[str, str] = {}
    for spec in SPECS:
        pdf = DOCS / f"{spec.id}.pdf"
        render_pdf(spec, pdf)
        fname = pdf.name
        if spec.raster:
            png = DOCS / f"{spec.id}.png"
            rasterize(pdf, png)
            pdf.unlink()
            fname = png.name
        files[spec.id] = fname
        line_amounts, subtotal, tax, total = spec.amounts()
        label_docs[fname] = {
            "expected_route": spec.expected_route,
            "note": spec.note,
            "fields": {
                "supplier_id": SUPPLIERS[spec.supplier]["id"] if spec.supplier != "globex_short" else None,
                "invoice_number": spec.invoice_number,
                "invoice_date": spec.invoice_date.isoformat(),
                "po_number": spec.po,
                "legal_entity": spec.entity,
                "currency": spec.currency,
                "subtotal": str(subtotal),
                "tax": str(tax),
                "total": str(total),
            },
            "line_count": len(spec.lines),
            **({"fault": spec.extras["fault"]} if spec.extras.get("fault") else {}),
        }
    render_statement(DOCS / "10_statement_of_account.pdf")
    label_docs["10_statement_of_account.pdf"] = {"expected_route": "NOT_INVOICE",
                                                  "note": "Supplier statement, not an invoice", "fields": {}}

    t = "2026-11-24T09:{:02d}:00Z"
    emails = [
        ("01", email("<acme-1001@acme.example>", "Invoice INV-2026-1001", "Please find attached our invoice.",
                     [files["01_clean_po"]], t.format(1))),
        ("02", email("<nw-88123@northwind.example>", "Northwind invoice NW-88123", "Invoice attached.",
                     [files["02_price_variance"]], t.format(2))),
        ("03", email("<re-2026-044@globex.example>", "Rechnung RE-2026-044", "Anbei unsere Rechnung.",
                     [files["03_eu_over_balance"]], t.format(3))),
        ("04", email("<acme-1050@acme.example>", "Invoice INV-2026-1050", "Invoice attached.",
                     [files["04_closed_po"]], t.format(4))),
        ("05", email("<gx-7781@globex-logistics.example>", "Invoice GX-7781", "Invoice for October freight.",
                     [files["05_ambiguous_supplier"]], t.format(5))),
        ("06", email("<uos-5531@umbrella.example>", "Office supplies invoice", "Thanks for your order.",
                     [files["06_non_po"]], t.format(6))),
        # 07: the mail gateway redelivers message 01 (same Message-ID)
        ("07", email("<acme-1001@acme.example>", "Invoice INV-2026-1001", "Please find attached our invoice.",
                     [files["01_clean_po"]], t.format(1))),
        ("08", email("<acme-1001-resend@acme.example>", "RE: Invoice INV-2026-1001 (resent)",
                     "We have not received payment yet, resending.", [files["08_resent_invoice"]], t.format(8))),
        ("09", email("<batch-1119@multi.example>", "Two invoices", "Two invoices attached.",
                     [files["09a_two_invoices_northwind"], files["09b_two_invoices_acme"]], t.format(9))),
        ("10", email("<stmt-1120@acme.example>", "Statement of account", "Your monthly statement.",
                     ["10_statement_of_account.pdf"], t.format(10))),
        ("11", email("<acme-1070@acme.example>", "Invoice INV-2026-1070", "Invoice attached.",
                     [files["11_rounding_within_tolerance"]], t.format(11))),
        ("12", email("<nw-88300@northwind.example>", "Northwind invoice NW-88300", "Invoice attached.",
                     [files["12_total_mismatch"]], t.format(12))),
        ("13", email("<scan-1080@acme.example>", "Scanned invoice", "Scanned copy attached.",
                     [files["13_scanned_invoice"]], t.format(13))),
        ("14", email("<nw-88400@northwind.example>", "Northwind invoice NW-88400", "Invoice attached.",
                     [files["14_downstream_timeout"]], t.format(14))),
        ("15", email("<ih-3001@initech.example>", "Invoice IH-3001", "Invoice attached.",
                     [files["15_inactive_supplier"]], t.format(15))),
        ("16", email("<acme-0077-again@acme.example>", "Invoice INV-2024-0077", "Resending an old invoice.",
                     [files["16_legacy_duplicate"]], t.format(16))),
        ("18", email("<ac-55120@acme.example>", "Bill AC-55120", "New billing system, new format.",
                     [files["18_unseen_layout"]], t.format(18))),
        ("17", email("<hello-1124@umbrella.example>", "Holiday hours", "Our office closes Dec 24-26.", [],
                     t.format(17))),
    ]
    label_emails = {}
    for prefix, e in emails:
        (INBOX / f"{prefix}.json").write_text(json.dumps(e, indent=2))
    label_emails["07.json"] = "duplicate_event_ignored"
    label_emails["17.json"] = "no_attachments_correspondence"

    (LABELS / "labels.json").write_text(json.dumps({"documents": label_docs, "emails": label_emails}, indent=2))
    print(f"wrote {len(list(DOCS.iterdir()))} documents, {len(emails)} emails, demo labels")


if __name__ == "__main__":
    sys.exit(main())
