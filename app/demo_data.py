from __future__ import annotations

import io
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _render_gst_invoice_pdf(
    *,
    supplier_name: str,
    supplier_address: str,
    supplier_gstin: str,
    buyer_name: str,
    buyer_address: str,
    buyer_gstin: str,
    invoice_no: str,
    invoice_date: str,
    place_of_supply: str,
    irn: str,
    ack_no: str,
    ack_date: str,
    items: list[tuple[str, str, float, float, float]],  # (desc, hsn, qty, rate, taxable)
    taxable_value: float,
    cgst_rate: float,
    cgst_amount: float,
    sgst_rate: float,
    sgst_amount: float,
    igst_rate: float,
    igst_amount: float,
    total_amount: float,
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    normal = styles["Normal"]
    normal.fontSize = 9
    normal.leading = 12

    story = []

    # Header Banner
    header_table = Table(
        [[Paragraph("<b>TAX INVOICE</b> <font size='8' color='#475569'>(Original for Recipient)</font>", styles["Title"])]],
        colWidths=[182 * mm],
    )
    header_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F1F5F9")),
                ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 4 * mm))

    # Supplier & Invoice Metadata
    sup_block = Paragraph(
        f"<b>Supplier:</b> {supplier_name}<br/>"
        f"{supplier_address}<br/>"
        f"<b>Supplier GSTIN:</b> {supplier_gstin}",
        normal,
    )
    inv_block = Paragraph(
        f"<b>Invoice No:</b> {invoice_no}<br/>"
        f"<b>Invoice Date:</b> {invoice_date}<br/>"
        f"<b>Place of Supply:</b> {place_of_supply}",
        normal,
    )
    top_grid = Table([[sup_block, inv_block]], colWidths=[106 * mm, 76 * mm])
    top_grid.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(top_grid)
    story.append(Spacer(1, 3 * mm))

    # Buyer & e-Invoice Block
    buy_block = Paragraph(
        f"<b>Buyer (Bill To):</b> {buyer_name}<br/>"
        f"{buyer_address}<br/>"
        f"<b>Buyer GSTIN:</b> {buyer_gstin}",
        normal,
    )
    mid_grid = Table([[buy_block]], colWidths=[182 * mm])
    mid_grid.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(mid_grid)
    story.append(Spacer(1, 3 * mm))

    if irn:
        einv_text = (
            f"<b>e-Invoice IRN:</b> <font name='Courier' size='8'>{irn}</font><br/>"
            f"<b>Ack No.:</b> {ack_no} &nbsp;&nbsp;|&nbsp;&nbsp; <b>Ack Date:</b> {ack_date}"
        )
    else:
        einv_text = "<b>e-Invoice:</b> Not Applicable / Non-IRN B2B"

    einv_grid = Table([[Paragraph(einv_text, normal)]], colWidths=[182 * mm])
    einv_grid.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(einv_grid)
    story.append(Spacer(1, 4 * mm))

    # Line Items Table
    table_data = [["#", "Description of Goods / Services", "HSN / SAC", "Qty", "Rate (INR)", "Taxable Value (INR)"]]
    for idx, (desc, hsn, qty, rate, tax_val) in enumerate(items, start=1):
        table_data.append(
            [
                str(idx),
                desc,
                hsn,
                f"{qty:g}",
                f"{rate:,.2f}",
                f"{tax_val:,.2f}",
            ]
        )

    items_table = Table(
        table_data,
        colWidths=[10 * mm, 76 * mm, 24 * mm, 16 * mm, 26 * mm, 30 * mm],
    )
    items_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (2, 0), (2, -1), "CENTER"),
                ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(items_table)
    story.append(Spacer(1, 4 * mm))

    # Tax Summary Table
    tax_rows = [
        ["Taxable Value", f"INR {taxable_value:,.2f}"],
        [f"CGST @ {cgst_rate:g}%", f"INR {cgst_amount:,.2f}"],
        [f"SGST @ {sgst_rate:g}%", f"INR {sgst_amount:,.2f}"],
        [f"IGST @ {igst_rate:g}%", f"INR {igst_amount:,.2f}"],
        ["Total Invoice Value (INR)", f"INR {total_amount:,.2f}"],
    ]
    tax_table = Table(tax_rows, colWidths=[132 * mm, 50 * mm])
    tax_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (0, -1), "RIGHT"),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#EEF2FF")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(tax_table)
    story.append(Spacer(1, 6 * mm))

    story.append(
        Paragraph(
            "<font size='8' color='#64748B'>Subject to Pune / Mumbai Jurisdiction. This is a computer-generated GST Tax Invoice.</font>",
            normal,
        )
    )

    doc.build(story)
    return buf.getvalue()


def build_maharashtra_intra_gst_pdf() -> bytes:
    """Realistic Intra-State Maharashtra B2B GST Invoice with e-Invoice IRN & Ack No."""
    return _render_gst_invoice_pdf(
        supplier_name="Sahyadri Precision Engineering Pvt. Ltd.",
        supplier_address="Plot B-42, MIDC Chakan, Pune, Maharashtra - 410501",
        supplier_gstin="27AABCS1429B1Z5",
        buyer_name="Bharat Auto Components Ltd.",
        buyer_address="Gate 14, Waluj Industrial Area, Aurangabad, Maharashtra - 431136",
        buyer_gstin="27AADCB2230M1Z2",
        invoice_no="SPE/2026-27/0842",
        invoice_date="18-12-2026",
        place_of_supply="27-Maharashtra",
        irn="9f8e7d6c5b4a3210fedcba9876543210abcdef1234567890abcdef1234567890",
        ack_no="112614908234517",
        ack_date="18-12-2026",
        items=[
            ("CNC Machined Steel Shaft Assembly", "84831099", 50, 1450.00, 72500.00),
            ("High-Tensile Flange Coupling Kit", "73079990", 25, 1100.00, 27500.00),
            ("Surface Nitride Heat Treatment Service", "998899", 1, 12000.00, 12000.00),
        ],
        taxable_value=112000.00,
        cgst_rate=9.0,
        cgst_amount=10080.00,
        sgst_rate=9.0,
        sgst_amount=10080.00,
        igst_rate=0.0,
        igst_amount=0.00,
        total_amount=132160.00,
    )


def build_gujarat_inter_gst_pdf() -> bytes:
    """Realistic Inter-State Gujarat -> Maharashtra B2B GST Invoice (IGST 18%)."""
    return _render_gst_invoice_pdf(
        supplier_name="Kutch Industrial Polymers LLP",
        supplier_address="Survey 118, GIDC Ankleshwar, Bharuch, Gujarat - 393002",
        supplier_gstin="24AAACK8912K1Z8",
        buyer_name="Bharat Auto Components Ltd.",
        buyer_address="Gate 14, Waluj Industrial Area, Aurangabad, Maharashtra - 431136",
        buyer_gstin="27AADCB2230M1Z2",
        invoice_no="KIP/GJ/26-27/1194",
        invoice_date="19-12-2026",
        place_of_supply="27-Maharashtra",
        irn="4a5b6c7d8e9f0123456789abcdef0123456789abcdef0123456789abcdef0123",
        ack_no="112615009871234",
        ack_date="19-12-2026",
        items=[
            ("Nylon-66 Glass Filled Granules (25kg Bag)", "39081090", 40, 2100.00, 84000.00),
            ("EPDM Heat-Resistant Sealant Rings", "40169320", 200, 85.00, 17000.00),
        ],
        taxable_value=101000.00,
        cgst_rate=0.0,
        cgst_amount=0.00,
        sgst_rate=0.0,
        sgst_amount=0.00,
        igst_rate=18.0,
        igst_amount=18180.00,
        total_amount=119180.00,
    )


def get_demo_pdfs() -> list[tuple[str, bytes]]:
    return [
        ("sample_india_gst_invoice_MH.pdf", build_maharashtra_intra_gst_pdf()),
        ("sample_india_gst_invoice_GJ_IGST.pdf", build_gujarat_inter_gst_pdf()),
    ]
