from __future__ import annotations

import csv
import io
import xml.etree.ElementTree as ET
from xml.dom import minidom

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.models import ExtractedDocument


def export_to_csv(documents: list[ExtractedDocument], include_line_items: bool = True) -> bytes:
    """
    Generate a clean UTF-8 BOM CSV formatted for TallyPrime / Zoho Books import.
    """
    output = io.StringIO()
    writer = csv.writer(output, delimiter=",", quoting=csv.QUOTE_MINIMAL)

    base_headers = [
        "Document_ID",
        "Source_File",
        "Document_Type",
        "Supplier_Name",
        "Supplier_GSTIN",
        "Buyer_Name",
        "Buyer_GSTIN",
        "Invoice_Number",
        "Invoice_Date",
        "Place_of_Supply_Code",
        "Place_of_Supply_State",
        "Supply_Type",
        "Currency",
        "Taxable_Value",
        "CGST_Rate_Pct",
        "CGST_Amount",
        "SGST_Rate_Pct",
        "SGST_Amount",
        "IGST_Rate_Pct",
        "IGST_Amount",
        "Total_Invoice_Value",
        "IRN",
        "Ack_No",
        "Validation_Status",
    ]

    if include_line_items:
        writer.writerow(
            base_headers
            + [
                "Line_No",
                "Line_Description",
                "HSN_SAC",
                "Line_Qty",
                "Line_Unit_Price",
                "Line_Taxable_Value",
            ]
        )
        for doc in documents:
            base_row = [
                doc.id,
                doc.source_filename,
                doc.document_type,
                doc.supplier_name,
                doc.supplier_gstin,
                doc.buyer_name,
                doc.buyer_gstin,
                doc.invoice_number,
                doc.invoice_date,
                doc.place_of_supply_code,
                doc.place_of_supply_state,
                doc.supply_type,
                doc.currency,
                f"{doc.taxable_value:.2f}",
                f"{doc.cgst_rate:.2f}",
                f"{doc.cgst_amount:.2f}",
                f"{doc.sgst_rate:.2f}",
                f"{doc.sgst_amount:.2f}",
                f"{doc.igst_rate:.2f}",
                f"{doc.igst_amount:.2f}",
                f"{doc.total_amount:.2f}",
                doc.irn,
                doc.ack_no,
                doc.validation_status,
            ]
            if doc.line_items:
                for idx, item in enumerate(doc.line_items, start=1):
                    writer.writerow(
                        base_row
                        + [
                            idx,
                            item.description,
                            item.hsn_sac,
                            f"{item.qty:g}",
                            f"{item.unit_price:.2f}",
                            f"{item.taxable_value:.2f}",
                        ]
                    )
            else:
                writer.writerow(base_row + ["", "", "", "", "", ""])
    else:
        writer.writerow(base_headers)
        for doc in documents:
            writer.writerow(
                [
                    doc.id,
                    doc.source_filename,
                    doc.document_type,
                    doc.supplier_name,
                    doc.supplier_gstin,
                    doc.buyer_name,
                    doc.buyer_gstin,
                    doc.invoice_number,
                    doc.invoice_date,
                    doc.place_of_supply_code,
                    doc.place_of_supply_state,
                    doc.supply_type,
                    doc.currency,
                    f"{doc.taxable_value:.2f}",
                    f"{doc.cgst_rate:.2f}",
                    f"{doc.cgst_amount:.2f}",
                    f"{doc.sgst_rate:.2f}",
                    f"{doc.sgst_amount:.2f}",
                    f"{doc.igst_rate:.2f}",
                    f"{doc.igst_amount:.2f}",
                    f"{doc.total_amount:.2f}",
                    doc.irn,
                    doc.ack_no,
                    doc.validation_status,
                ]
            )

    return ("\ufeff" + output.getvalue()).encode("utf-8")


def export_to_xlsx(documents: list[ExtractedDocument]) -> bytes:
    """
    Generate a multi-sheet Excel (.xlsx) workbook formatted for TallyPrime / Zoho Books
    import and CA GSTR-2B reconciliation.
    """
    wb = Workbook()

    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    thin_border = Border(
        left=Side(style="thin", color="E2E8F0"),
        right=Side(style="thin", color="E2E8F0"),
        top=Side(style="thin", color="E2E8F0"),
        bottom=Side(style="thin", color="E2E8F0"),
    )
    verified_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    review_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

    # Sheet 1: GST Purchase Register
    ws1 = wb.active
    ws1.title = "GST_Purchase_Register"
    headers_s1 = [
        "Doc ID",
        "Source File",
        "Supplier Name",
        "Supplier GSTIN",
        "Buyer Name",
        "Buyer GSTIN",
        "Invoice No",
        "Invoice Date",
        "POS Code",
        "Place of Supply",
        "Supply Type",
        "Taxable Value (INR)",
        "CGST Rate %",
        "CGST Amt (INR)",
        "SGST Rate %",
        "SGST Amt (INR)",
        "IGST Rate %",
        "IGST Amt (INR)",
        "Total Invoice Value (INR)",
        "e-Invoice IRN",
        "Ack No",
        "Validation Status",
    ]
    ws1.append(headers_s1)
    for col_idx in range(1, len(headers_s1) + 1):
        cell = ws1.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    for r_idx, doc in enumerate(documents, start=2):
        row = [
            doc.id,
            doc.source_filename,
            doc.supplier_name,
            doc.supplier_gstin,
            doc.buyer_name,
            doc.buyer_gstin,
            doc.invoice_number,
            doc.invoice_date,
            doc.place_of_supply_code,
            doc.place_of_supply_state,
            doc.supply_type,
            doc.taxable_value,
            doc.cgst_rate,
            doc.cgst_amount,
            doc.sgst_rate,
            doc.sgst_amount,
            doc.igst_rate,
            doc.igst_amount,
            doc.total_amount,
            doc.irn,
            doc.ack_no,
            doc.validation_status,
        ]
        ws1.append(row)
        for c_idx in range(1, len(headers_s1) + 1):
            cell = ws1.cell(row=r_idx, column=c_idx)
            cell.border = thin_border
            if c_idx in (12, 14, 16, 18, 19):
                cell.number_format = "#,##0.00"
            elif c_idx in (13, 15, 17):
                cell.number_format = "0.00"
            elif c_idx == 22:
                cell.fill = verified_fill if doc.validation_status == "Verified" else review_fill
                cell.font = Font(bold=True)

    ws1.freeze_panes = "A2"

    # Sheet 2: Line Items & HSN
    ws2 = wb.create_sheet(title="Line_Items_HSN")
    headers_s2 = [
        "Doc ID",
        "Invoice No",
        "Supplier Name",
        "Line No",
        "HSN / SAC",
        "Item Description",
        "Qty",
        "Unit Price (INR)",
        "Taxable Value (INR)",
    ]
    ws2.append(headers_s2)
    for col_idx in range(1, len(headers_s2) + 1):
        cell = ws2.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    r2 = 2
    for doc in documents:
        for l_idx, item in enumerate(doc.line_items, start=1):
            ws2.append(
                [
                    doc.id,
                    doc.invoice_number,
                    doc.supplier_name,
                    l_idx,
                    item.hsn_sac,
                    item.description,
                    item.qty,
                    item.unit_price,
                    item.taxable_value,
                ]
            )
            for c_idx in range(1, len(headers_s2) + 1):
                cell = ws2.cell(row=r2, column=c_idx)
                cell.border = thin_border
                if c_idx in (8, 9):
                    cell.number_format = "#,##0.00"
            r2 += 1
    ws2.freeze_panes = "A2"

    # Sheet 3: HSN Summary
    ws3 = wb.create_sheet(title="HSN_Summary")
    headers_s3 = ["HSN / SAC Code", "Total Qty", "Total Taxable Value (INR)", "Invoice Count"]
    ws3.append(headers_s3)
    for col_idx in range(1, len(headers_s3) + 1):
        cell = ws3.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    hsn_agg: dict[str, dict[str, float | set[str]]] = {}
    for doc in documents:
        for item in doc.line_items:
            code = item.hsn_sac.strip() or "UNCLASSIFIED"
            if code not in hsn_agg:
                hsn_agg[code] = {"qty": 0.0, "taxable": 0.0, "docs": set()}
            hsn_agg[code]["qty"] = float(hsn_agg[code]["qty"]) + item.qty
            hsn_agg[code]["taxable"] = float(hsn_agg[code]["taxable"]) + item.taxable_value
            docs_set = hsn_agg[code]["docs"]
            assert isinstance(docs_set, set)
            docs_set.add(doc.id)

    for r3, (code, stats) in enumerate(sorted(hsn_agg.items()), start=2):
        docs_set = stats["docs"]
        assert isinstance(docs_set, set)
        ws3.append([code, stats["qty"], round(float(stats["taxable"]), 2), len(docs_set)])
        for c_idx in range(1, 5):
            cell = ws3.cell(row=r3, column=c_idx)
            cell.border = thin_border
            if c_idx == 3:
                cell.number_format = "#,##0.00"
    ws3.freeze_panes = "A2"

    # Auto-fit column widths
    for ws in (ws1, ws2, ws3):
        for col in ws.columns:
            col_letter = get_column_letter(col[0].column)
            max_len = max((len(str(c.value or "")) for c in col), default=10)
            ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _format_tally_date(iso_date: str) -> str:
    """Convert YYYY-MM-DD to Tally YYYYMMDD format."""
    cleaned = iso_date.strip().replace("-", "").replace("/", "")
    if len(cleaned) == 8 and cleaned.isdigit():
        return cleaned
    return "20261218"


def _add_ledger_entry(parent: ET.Element, ledger_name: str, amount: float, is_deemed_positive: bool) -> None:
    """
    Append a Tally ALLLEDGERENTRIES.LIST block.
    In Tally XML:
      - Debit entries have ISDEEMEDPOSITIVE = Yes and NEGATIVE amount.
      - Credit entries have ISDEEMEDPOSITIVE = No and POSITIVE amount.
    """
    entry = ET.SubElement(parent, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(entry, "LEDGERNAME").text = ledger_name
    ET.SubElement(entry, "ISDEEMEDPOSITIVE").text = "Yes" if is_deemed_positive else "No"
    signed_amt = -abs(amount) if is_deemed_positive else abs(amount)
    ET.SubElement(entry, "AMOUNT").text = f"{signed_amt:.2f}"


def export_to_tally_xml(
    documents: list[ExtractedDocument],
    purchase_ledger: str = "GST Purchases",
) -> bytes:
    """
    Generate a TallyPrime-compatible XML Purchase Voucher import file
    using extracted party, purchase, CGST/SGST/IGST, and round-off ledgers.
    """
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "TALLYREQUEST").text = "Import Data"

    body = ET.SubElement(envelope, "BODY")
    import_data = ET.SubElement(body, "IMPORTDATA")
    req_desc = ET.SubElement(import_data, "REQUESTDESC")
    ET.SubElement(req_desc, "REPORTNAME").text = "Vouchers"
    static_vars = ET.SubElement(req_desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = "My Company"

    req_data = ET.SubElement(import_data, "REQUESTDATA")

    for doc in documents:
        tally_msg = ET.SubElement(req_data, "TALLYMESSAGE", {"xmlns:UDF": "TallyUDF"})
        voucher = ET.SubElement(
            tally_msg,
            "VOUCHER",
            {"VCHTYPE": "Purchase", "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"},
        )
        tally_date = _format_tally_date(doc.invoice_date)
        party_name = doc.supplier_name.strip() or "Sundry Creditor"

        ET.SubElement(voucher, "DATE").text = tally_date
        ET.SubElement(voucher, "EFFECTIVEDATE").text = tally_date
        ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Purchase"
        ET.SubElement(voucher, "VOUCHERNUMBER").text = doc.invoice_number or doc.id
        ET.SubElement(voucher, "REFERENCE").text = doc.invoice_number or doc.id
        ET.SubElement(voucher, "PARTYLEDGERNAME").text = party_name
        ET.SubElement(voucher, "PARTYNAME").text = party_name
        if doc.supplier_gstin:
            ET.SubElement(voucher, "PARTYGSTIN").text = doc.supplier_gstin
        if doc.place_of_supply_state:
            ET.SubElement(voucher, "PLACEOFSUPPLY").text = doc.place_of_supply_state
        if doc.irn:
            ET.SubElement(voucher, "IRN").text = doc.irn
        if doc.ack_no:
            ET.SubElement(voucher, "IRNACKNO").text = doc.ack_no

        narration_parts = [f"Inv: {doc.invoice_number or doc.id}"]
        if doc.supplier_gstin:
            narration_parts.append(f"GSTIN: {doc.supplier_gstin}")
        if doc.irn:
            narration_parts.append(f"IRN: {doc.irn[:16]}...")
        ET.SubElement(voucher, "NARRATION").text = " | ".join(narration_parts)

        # Credit Party Ledger (Total Invoice Value)
        _add_ledger_entry(voucher, party_name, doc.total_amount, is_deemed_positive=False)

        # Debit Purchase Ledger (Taxable Value)
        _add_ledger_entry(voucher, purchase_ledger, doc.taxable_value, is_deemed_positive=True)

        # Debit Input GST Ledgers
        if doc.cgst_amount > 0:
            _add_ledger_entry(voucher, "Input CGST", doc.cgst_amount, is_deemed_positive=True)
        if doc.sgst_amount > 0:
            _add_ledger_entry(voucher, "Input SGST", doc.sgst_amount, is_deemed_positive=True)
        if doc.igst_amount > 0:
            _add_ledger_entry(voucher, "Input IGST", doc.igst_amount, is_deemed_positive=True)

        # Balance Round Off if small difference exists
        computed = round(doc.taxable_value + doc.cgst_amount + doc.sgst_amount + doc.igst_amount, 2)
        round_diff = round(doc.total_amount - computed, 2)
        if abs(round_diff) >= 0.01:
            # If total > computed, we need extra Debit; if total < computed, Credit
            _add_ledger_entry(voucher, "Round Off", abs(round_diff), is_deemed_positive=(round_diff > 0))

    raw_xml = ET.tostring(envelope, encoding="utf-8")
    pretty_xml = minidom.parseString(raw_xml).toprettyxml(indent="  ", encoding="utf-8")
    return pretty_xml
