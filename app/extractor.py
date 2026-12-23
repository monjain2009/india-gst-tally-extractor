from __future__ import annotations

import hashlib
import io
import re
import time
import uuid
from datetime import datetime

import pdfplumber
from PIL import Image

from app.models import (
    AgentTraceStep,
    BatchExtractionResponse,
    ExtractedDocument,
    LineItem,
    ValidationIssue,
)

INDIAN_STATE_CODES: dict[str, str] = {
    "01": "Jammu & Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra & Nagar Haveli and Daman & Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman & Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
}

STATE_NAME_TO_CODE: dict[str, str] = {v.lower(): k for k, v in INDIAN_STATE_CODES.items()}

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
GSTIN_FIND_REGEX = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1})\b")
IRN_FIND_REGEX = re.compile(r"\b([a-fA-F0-9]{64})\b")


def validate_gstin(gstin: str) -> bool:
    """Validate 15-character Indian GSTIN format and state code prefix."""
    cleaned = gstin.strip().upper()
    if not GSTIN_REGEX.match(cleaned):
        return False
    return cleaned[:2] in INDIAN_STATE_CODES


def parse_inr_amount(raw: str | float | int | None) -> float:
    """Parse Indian-formatted currency strings like '1,25,000.00' or '₹ 45,200.50'."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return round(float(raw), 2)
    cleaned = str(raw).strip()
    cleaned = re.sub(r"[₹$,\s]|INR|Rs\.?", "", cleaned, flags=re.IGNORECASE)
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    if not match:
        return 0.0
    try:
        return round(float(match.group(0)), 2)
    except ValueError:
        return 0.0


def normalize_date(raw: str) -> str:
    """Normalize common Indian invoice date formats to ISO YYYY-MM-DD."""
    text = raw.strip()
    if not text:
        return ""
    formats = (
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d.%m.%Y",
        "%d-%b-%Y",
        "%d %b %Y",
        "%d-%B-%Y",
        "%d %B %Y",
        "%d-%m-%y",
        "%d/%m/%y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


def _extract_state_code_and_name(text: str) -> tuple[str, str]:
    """Resolve Place of Supply state code and name from text."""
    # Pattern like "27-Maharashtra", "27 (Maharashtra)", "Maharashtra (27)", "State Code: 27"
    code_match = re.search(r"\b(0[1-9]|[12][0-9]|3[0-8]|97)\b", text)
    if code_match:
        code = code_match.group(1)
        if code in INDIAN_STATE_CODES:
            return code, INDIAN_STATE_CODES[code]

    lowered = text.lower()
    for name, code in STATE_NAME_TO_CODE.items():
        if name in lowered:
            return code, INDIAN_STATE_CODES[code]
    return "", ""


def _extract_line_items_from_tables(tables: list[list[list[str | None]]]) -> list[LineItem]:
    """Parse HSN/SAC line items from pdfplumber tables."""
    items: list[LineItem] = []
    for table in tables:
        if not table or len(table) < 2:
            continue
        header_idx = -1
        col_map: dict[str, int] = {}
        for idx, row in enumerate(table[:3]):
            cells = [str(c or "").strip().lower() for c in row]
            joined = " ".join(cells)
            if any(k in joined for k in ("description", "particulars", "item", "goods")) and any(
                k in joined for k in ("hsn", "sac", "qty", "rate", "amount", "taxable")
            ):
                header_idx = idx
                for c_idx, cell in enumerate(cells):
                    if any(k in cell for k in ("description", "particulars", "item", "goods")):
                        col_map["desc"] = c_idx
                    elif "hsn" in cell or "sac" in cell:
                        col_map["hsn"] = c_idx
                    elif "qty" in cell or "quantity" in cell:
                        col_map["qty"] = c_idx
                    elif "rate" in cell or "unit price" in cell or "price" in cell:
                        col_map["rate"] = c_idx
                    elif "taxable" in cell or "amount" in cell or "value" in cell or "total" in cell:
                        col_map["amount"] = c_idx
                break

        if header_idx == -1 or "desc" not in col_map:
            continue

        for row in table[header_idx + 1 :]:
            cells = [str(c or "").strip() for c in row]
            if not any(cells):
                continue
            desc = cells[col_map["desc"]] if col_map["desc"] < len(cells) else ""
            if not desc or any(
                skip in desc.lower()
                for skip in ("total", "sub total", "taxable value", "cgst", "sgst", "igst", "grand total")
            ):
                continue

            hsn = ""
            if "hsn" in col_map and col_map["hsn"] < len(cells):
                hsn_match = re.search(r"\b\d{4,8}\b", cells[col_map["hsn"]])
                if hsn_match:
                    hsn = hsn_match.group(0)

            qty = 1.0
            if "qty" in col_map and col_map["qty"] < len(cells):
                parsed_qty = parse_inr_amount(cells[col_map["qty"]])
                if parsed_qty > 0:
                    qty = parsed_qty

            unit_price = 0.0
            if "rate" in col_map and col_map["rate"] < len(cells):
                unit_price = parse_inr_amount(cells[col_map["rate"]])

            taxable_val = 0.0
            if "amount" in col_map and col_map["amount"] < len(cells):
                taxable_val = parse_inr_amount(cells[col_map["amount"]])

            if taxable_val == 0.0 and qty > 0 and unit_price > 0:
                taxable_val = round(qty * unit_price, 2)

            if desc and (taxable_val > 0 or unit_price > 0):
                items.append(
                    LineItem(
                        description=re.sub(r"\s+", " ", desc),
                        hsn_sac=hsn,
                        qty=qty,
                        unit_price=unit_price,
                        taxable_value=taxable_val,
                    )
                )
    return items


def _collect_table_cell_texts(tables: list[list[list[str | None]]]) -> str:
    """Flatten bordered PDF table cells independently to prevent cross-column interleaving."""
    chunks: list[str] = []
    for table in tables:
        for row in table:
            for cell in row:
                if cell:
                    cleaned = str(cell).strip()
                    if cleaned:
                        chunks.append(cleaned)
    return "\n".join(chunks)


def _extract_fields_from_text(text: str, tables: list[list[list[str | None]]], filename: str) -> ExtractedDocument:
    """Extract structured Indian GST invoice fields from PDF text and tables."""
    doc_id = f"GST-{uuid.uuid4().hex[:8].upper()}"
    cell_text = _collect_table_cell_texts(tables)
    # Prefer isolated table-cell text when available for clean party/IRN parsing,
    # falling back to full page text for borderless layouts.
    search_text = f"{cell_text}\n{text}" if cell_text else text
    lines = [ln.strip() for ln in search_text.splitlines() if ln.strip()]

    # 1. Document Type
    lowered = search_text.lower()
    doc_type = "Tax Invoice"
    if "credit note" in lowered:
        doc_type = "Credit Note"
    elif "purchase bill" in lowered or "purchase order" in lowered:
        doc_type = "Purchase Bill"

    # 2. e-Invoice IRN & Ack No
    irn = ""
    irn_match = IRN_FIND_REGEX.search(search_text)
    if not irn_match:
        # Handle 64-char IRN wrapped across lines inside an isolated PDF cell
        wrapped_irn_m = re.search(
            r"IRN\s*[:\-]?\s*([a-fA-F0-9\s]{64,72})",
            search_text,
            flags=re.IGNORECASE,
        )
        if wrapped_irn_m:
            candidate_irn = re.sub(r"\s+", "", wrapped_irn_m.group(1))
            if len(candidate_irn) >= 64 and re.fullmatch(r"[a-fA-F0-9]{64}", candidate_irn[:64]):
                irn = candidate_irn[:64].lower()
    else:
        irn = irn_match.group(1).lower()

    ack_no = ""
    ack_match = re.search(
        r"Ack(?:nowledgement)?\.?\s*No\.?\s*[:\-]?\s*([0-9]{10,20})",
        search_text,
        flags=re.IGNORECASE,
    )
    if ack_match:
        ack_no = ack_match.group(1).strip()

    ack_date = ""
    ack_date_match = re.search(
        r"Ack(?:nowledgement)?\.?\s*Date\s*[:\-]?\s*([0-9]{1,2}[-/\.][0-9A-Za-z]{2,9}[-/\.][0-9]{2,4}|[0-9]{4}-[0-9]{2}-[0-9]{2})",
        search_text,
        flags=re.IGNORECASE,
    )
    if ack_date_match:
        ack_date = normalize_date(ack_date_match.group(1))

    # 3. GSTINs (Supplier & Buyer)
    all_gstins: list[str] = []
    for match in GSTIN_FIND_REGEX.findall(search_text.upper()):
        if match not in all_gstins:
            all_gstins.append(match)

    supplier_gstin = ""
    buyer_gstin = ""

    sup_gstin_m = re.search(
        r"(?:Supplier|Seller|Vendor|From).*?GSTIN(?:/UIN)?\s*[:\-]?\s*([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])",
        search_text.upper(),
        flags=re.DOTALL,
    )
    buy_gstin_m = re.search(
        r"(?:Buyer|Bill\s*To|Recipient|Consignee).*?GSTIN(?:/UIN)?\s*[:\-]?\s*([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])",
        search_text.upper(),
        flags=re.DOTALL,
    )

    if sup_gstin_m:
        supplier_gstin = sup_gstin_m.group(1)
    if buy_gstin_m:
        buyer_gstin = buy_gstin_m.group(1)

    if not supplier_gstin and all_gstins:
        supplier_gstin = all_gstins[0]
    if not buyer_gstin:
        for g in all_gstins:
            if g != supplier_gstin:
                buyer_gstin = g
                break

    # 4. Supplier Name & Buyer Name
    def _clean_party_name(raw_name: str) -> str:
        cleaned = re.split(
            r"\b(?:GSTIN|Invoice\s*No|Bill\s*No|Invoice\s*Date|Place\s*of\s*Supply|e-Invoice|IRN|Ack\s*No)\b",
            raw_name,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        return re.sub(r"\s+", " ", cleaned).strip(" :-|")

    supplier_name = ""
    buyer_name = ""

    sup_name_m = re.search(
        r"(?:Supplier|Seller|Vendor)\s*(?:Name)?\s*[:\-]\s*([^\n]+)",
        search_text,
        flags=re.IGNORECASE,
    )
    if sup_name_m:
        supplier_name = _clean_party_name(sup_name_m.group(1))

    if not supplier_name:
        for ln in lines[:12]:
            if any(
                kw in ln.lower()
                for kw in ("pvt", "private limited", "ltd", "llp", "enterprises", "industries", "traders", "solutions", "engineering", "corp")
            ) and "tax invoice" not in ln.lower():
                supplier_name = _clean_party_name(ln)
                break

    buy_name_m = re.search(
        r"(?:Buyer\s*(?:\(Bill\s*To\))?|Billed?\s*To|Recipient)\s*[:\-]\s*([^\n]+)",
        search_text,
        flags=re.IGNORECASE,
    )
    if buy_name_m:
        candidate = _clean_party_name(buy_name_m.group(1))
        if candidate and candidate.lower() not in ("details", "address", "name"):
            buyer_name = candidate

    # 5. Invoice Number & Invoice Date
    invoice_number = ""
    inv_no_m = re.search(
        r"(?:Tax\s*)?(?:Invoice|Bill)\s*(?:No\.?|Number|#)\s*[:\-]?\s*([A-Za-z0-9/\-_]+)",
        text,
        flags=re.IGNORECASE,
    )
    if inv_no_m:
        invoice_number = inv_no_m.group(1).strip()

    invoice_date = ""
    inv_date_m = re.search(
        r"(?:Invoice\s*Date|Bill\s*Date|Dated)\s*[:\-]?\s*([0-9]{1,2}[-/\.][0-9A-Za-z]{2,9}[-/\.][0-9]{2,4}|[0-9]{4}-[0-9]{2}-[0-9]{2})",
        text,
        flags=re.IGNORECASE,
    )
    if inv_date_m:
        invoice_date = normalize_date(inv_date_m.group(1))

    # 6. Place of Supply
    pos_code = ""
    pos_state = ""
    pos_m = re.search(
        r"Place\s*of\s*Supply\s*[:\-]?\s*([^\n]+)",
        text,
        flags=re.IGNORECASE,
    )
    if pos_m:
        pos_code, pos_state = _extract_state_code_and_name(pos_m.group(1))
    if not pos_code and buyer_gstin and validate_gstin(buyer_gstin):
        pos_code = buyer_gstin[:2]
        pos_state = INDIAN_STATE_CODES.get(pos_code, "")

    # 7. Amounts (Taxable, CGST, SGST, IGST, Total)
    taxable_value = 0.0
    taxable_m = re.search(
        r"(?:Total\s*)?(?:Taxable\s*Value|Taxable\s*Amount|Assessable\s*Value|Sub\s*Total)\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+\.\d{1,2}|[0-9,]+)",
        text,
        flags=re.IGNORECASE,
    )
    if taxable_m:
        taxable_value = parse_inr_amount(taxable_m.group(1))

    cgst_rate = 0.0
    cgst_amount = 0.0
    cgst_m = re.search(
        r"CGST\s*(?:@|\(|at)?\s*(\d+(?:\.\d+)?)\s*%?\)?\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+\.\d{1,2}|[0-9,]+)",
        text,
        flags=re.IGNORECASE,
    )
    if cgst_m:
        cgst_rate = float(cgst_m.group(1))
        cgst_amount = parse_inr_amount(cgst_m.group(2))

    sgst_rate = 0.0
    sgst_amount = 0.0
    sgst_m = re.search(
        r"(?:SGST|UTGST)\s*(?:@|\(|at)?\s*(\d+(?:\.\d+)?)\s*%?\)?\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+\.\d{1,2}|[0-9,]+)",
        text,
        flags=re.IGNORECASE,
    )
    if sgst_m:
        sgst_rate = float(sgst_m.group(1))
        sgst_amount = parse_inr_amount(sgst_m.group(2))

    igst_rate = 0.0
    igst_amount = 0.0
    igst_m = re.search(
        r"IGST\s*(?:@|\(|at)?\s*(\d+(?:\.\d+)?)\s*%?\)?\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+\.\d{1,2}|[0-9,]+)",
        text,
        flags=re.IGNORECASE,
    )
    if igst_m:
        igst_rate = float(igst_m.group(1))
        igst_amount = parse_inr_amount(igst_m.group(2))

    total_amount = 0.0
    total_m = re.search(
        r"(?:Total\s*Invoice\s*Value|Grand\s*Total|Invoice\s*Total|Net\s*Payable)\s*(?:\(INR\))?\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+\.\d{1,2}|[0-9,]+)",
        text,
        flags=re.IGNORECASE,
    )
    if total_m:
        total_amount = parse_inr_amount(total_m.group(1))

    # 8. Line items
    line_items = _extract_line_items_from_tables(tables)
    if taxable_value == 0.0 and line_items:
        taxable_value = round(sum(item.taxable_value for item in line_items), 2)

    doc = ExtractedDocument(
        id=doc_id,
        source_filename=filename,
        document_type=doc_type,
        supplier_name=supplier_name,
        supplier_gstin=supplier_gstin,
        buyer_name=buyer_name,
        buyer_gstin=buyer_gstin,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        place_of_supply_code=pos_code,
        place_of_supply_state=pos_state,
        currency="INR",
        taxable_value=taxable_value,
        cgst_rate=cgst_rate,
        cgst_amount=cgst_amount,
        sgst_rate=sgst_rate,
        sgst_amount=sgst_amount,
        igst_rate=igst_rate,
        igst_amount=igst_amount,
        total_amount=total_amount,
        irn=irn,
        ack_no=ack_no,
        ack_date=ack_date,
        line_items=line_items,
    )
    return reconcile_and_score(doc)


def reconcile_and_score(doc: ExtractedDocument) -> ExtractedDocument:
    """
    Run GST compliance, GSTIN format, math reconciliation, and Intra/Inter-state
    tax logic checks on an extracted document.
    """
    issues: list[ValidationIssue] = []
    notes: list[str] = []
    trace: list[AgentTraceStep] = []

    # Normalize GSTINs
    doc.supplier_gstin = doc.supplier_gstin.strip().upper()
    doc.buyer_gstin = doc.buyer_gstin.strip().upper()
    doc.place_of_supply_code = doc.place_of_supply_code.strip().zfill(2) if doc.place_of_supply_code.strip().isdigit() else doc.place_of_supply_code.strip()
    if doc.place_of_supply_code in INDIAN_STATE_CODES and not doc.place_of_supply_state:
        doc.place_of_supply_state = INDIAN_STATE_CODES[doc.place_of_supply_code]

    # 1. GSTIN Format Check
    doc.supplier_gstin_valid = validate_gstin(doc.supplier_gstin)
    if not doc.supplier_gstin:
        issues.append(ValidationIssue(field="supplier_gstin", severity="red", message="Supplier GSTIN is missing."))
        notes.append("Supplier GSTIN missing.")
    elif not doc.supplier_gstin_valid:
        issues.append(
            ValidationIssue(
                field="supplier_gstin",
                severity="red",
                message=f"Invalid Supplier GSTIN format '{doc.supplier_gstin}' (must be 15 alphanumeric chars with valid state code).",
            )
        )
        notes.append(f"Invalid Supplier GSTIN: {doc.supplier_gstin}")

    if doc.buyer_gstin:
        doc.buyer_gstin_valid = validate_gstin(doc.buyer_gstin)
        if not doc.buyer_gstin_valid:
            issues.append(
                ValidationIssue(
                    field="buyer_gstin",
                    severity="red",
                    message=f"Invalid Buyer GSTIN format '{doc.buyer_gstin}'.",
                )
            )
            notes.append(f"Invalid Buyer GSTIN: {doc.buyer_gstin}")
    else:
        doc.buyer_gstin_valid = False
        issues.append(
            ValidationIssue(
                field="buyer_gstin",
                severity="amber",
                message="Buyer GSTIN not detected — confirm if B2B ITC claim requires Buyer GSTIN.",
            )
        )

    trace.append(
        AgentTraceStep(
            agent="GSTIN Validator",
            status="completed" if doc.supplier_gstin_valid else "error",
            detail=f"Supplier GSTIN {'valid' if doc.supplier_gstin_valid else 'invalid/missing'} ({doc.supplier_gstin or 'N/A'})",
        )
    )

    # 2. Math Check: Taxable + CGST + SGST + IGST == Total Invoice Value
    computed_total = round(doc.taxable_value + doc.cgst_amount + doc.sgst_amount + doc.igst_amount, 2)
    diff = round(abs(doc.total_amount - computed_total), 2)

    if doc.taxable_value <= 0 or doc.total_amount <= 0:
        doc.math_valid = False
        issues.append(
            ValidationIssue(
                field="total_amount",
                severity="red",
                message="Taxable Value or Total Invoice Value is ₹0.00 — manual entry required.",
            )
        )
        notes.append("Missing taxable or total amount.")
    elif diff > 1.00:
        doc.math_valid = False
        issues.append(
            ValidationIssue(
                field="total_amount",
                severity="red",
                message=(
                    f"Math mismatch: Taxable (₹{doc.taxable_value:,.2f}) + CGST (₹{doc.cgst_amount:,.2f}) + "
                    f"SGST (₹{doc.sgst_amount:,.2f}) + IGST (₹{doc.igst_amount:,.2f}) = ₹{computed_total:,.2f}, "
                    f"but Invoice Total is ₹{doc.total_amount:,.2f} (diff ₹{diff:,.2f})."
                ),
            )
        )
        notes.append(f"Math mismatch of ₹{diff:,.2f}")
    else:
        doc.math_valid = True
        if diff > 0.01:
            notes.append(f"Round-off tolerance applied: ₹{diff:.2f} (within ₹1.00 limit).")

    # Check line items sum vs taxable_value
    if doc.line_items:
        items_sum = round(sum(item.taxable_value for item in doc.line_items), 2)
        if abs(items_sum - doc.taxable_value) > 1.00:
            issues.append(
                ValidationIssue(
                    field="taxable_value",
                    severity="amber",
                    message=f"Line items sum (₹{items_sum:,.2f}) differs from Taxable Value (₹{doc.taxable_value:,.2f}).",
                )
            )
            notes.append("Line items sum differs from taxable value.")

    trace.append(
        AgentTraceStep(
            agent="Tax & Math Reconciler",
            status="completed" if doc.math_valid else "error",
            detail=f"Computed ₹{computed_total:,.2f} vs Invoice ₹{doc.total_amount:,.2f} (diff ₹{diff:.2f})",
        )
    )

    # 3. Intra-State vs Inter-State Tax Logic Check
    supplier_state = doc.supplier_gstin[:2] if doc.supplier_gstin_valid else ""
    pos_state = doc.place_of_supply_code

    if supplier_state and pos_state and pos_state in INDIAN_STATE_CODES:
        if supplier_state == pos_state:
            doc.supply_type = "Intra-State"
            if doc.igst_amount > 0:
                doc.tax_logic_valid = False
                issues.append(
                    ValidationIssue(
                        field="igst_amount",
                        severity="red",
                        message=f"Intra-State supply (State {supplier_state} → {pos_state}) must use CGST+SGST, not IGST (₹{doc.igst_amount:,.2f}).",
                    )
                )
                notes.append("Intra-state invoice incorrectly has IGST.")
            elif abs(doc.cgst_amount - doc.sgst_amount) > 1.00:
                doc.tax_logic_valid = False
                issues.append(
                    ValidationIssue(
                        field="cgst_amount",
                        severity="red",
                        message=f"Intra-State CGST (₹{doc.cgst_amount:,.2f}) and SGST (₹{doc.sgst_amount:,.2f}) must be equal.",
                    )
                )
                notes.append("CGST and SGST amounts do not match.")
            else:
                doc.tax_logic_valid = True
        else:
            doc.supply_type = "Inter-State"
            if doc.cgst_amount > 0 or doc.sgst_amount > 0:
                doc.tax_logic_valid = False
                issues.append(
                    ValidationIssue(
                        field="cgst_amount",
                        severity="red",
                        message=f"Inter-State supply (State {supplier_state} → {pos_state}) must use IGST, not CGST/SGST.",
                    )
                )
                notes.append("Inter-state invoice incorrectly has CGST/SGST.")
            elif doc.igst_amount == 0 and doc.taxable_value > 0:
                doc.tax_logic_valid = False
                issues.append(
                    ValidationIssue(
                        field="igst_amount",
                        severity="amber",
                        message=f"Inter-State supply (State {supplier_state} → {pos_state}) has ₹0.00 IGST — verify if exempt/LUT.",
                    )
                )
                notes.append("Inter-state invoice has ₹0.00 IGST.")
            else:
                doc.tax_logic_valid = True
    else:
        doc.supply_type = "Unknown"
        doc.tax_logic_valid = False
        issues.append(
            ValidationIssue(
                field="place_of_supply_code",
                severity="amber",
                message="Place of Supply state code or Supplier GSTIN missing — cannot verify Intra/Inter-state GST split.",
            )
        )

    trace.append(
        AgentTraceStep(
            agent="GST Supply Logic Auditor",
            status="completed" if doc.tax_logic_valid else "warning",
            detail=f"{doc.supply_type} ({supplier_state or '??'} → {pos_state or '??'})",
        )
    )

    # 4. e-Invoice IRN check (if provided)
    if doc.irn and not IRN_FIND_REGEX.match(doc.irn.strip()):
        issues.append(
            ValidationIssue(
                field="irn",
                severity="amber",
                message=f"IRN length/format invalid (expected 64 hex chars, got {len(doc.irn.strip())}).",
            )
        )

    # 5. Confidence & Status
    has_red = any(i.severity == "red" for i in issues)
    has_amber = any(i.severity == "amber" for i in issues)

    score = 0.40
    if doc.supplier_gstin_valid:
        score += 0.20
    if doc.math_valid:
        score += 0.20
    if doc.tax_logic_valid:
        score += 0.15
    if doc.invoice_number and doc.invoice_date:
        score += 0.05
    if has_red:
        score = min(score, 0.72)
    elif has_amber:
        score = min(score, 0.90)

    doc.confidence = round(score, 2)
    doc.validation_issues = issues
    doc.validation_notes = notes
    doc.validation_status = "Verified" if (not has_red and doc.supplier_gstin_valid and doc.math_valid and doc.tax_logic_valid) else "Needs Review"
    doc.agent_trace = trace
    return doc


def extract_single_file(filename: str, content: bytes) -> ExtractedDocument:
    """Extract a single PDF or scanned image file in memory."""
    file_hash = hashlib.sha256(content).hexdigest()
    lower = filename.lower()
    if lower.endswith(".pdf"):
        full_text_parts: list[str] = []
        all_tables: list[list[list[str | None]]] = []
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for page in pdf.pages:
                    page_text = page.extract_text() or ""
                    if page_text:
                        full_text_parts.append(page_text)
                    tables = page.extract_tables() or []
                    all_tables.extend(tables)
        except Exception as exc:
            doc = ExtractedDocument(
                id=f"GST-{uuid.uuid4().hex[:8].upper()}",
                source_filename=filename,
                document_type="Tax Invoice",
            )
            doc = reconcile_and_score(doc)
            doc.validation_issues.append(
                ValidationIssue(field="source_filename", severity="red", message=f"PDF parse error: {exc}")
            )
            doc.validation_status = "Needs Review"
            return doc

        combined_text = "\n".join(full_text_parts).strip()
        if not combined_text:
            # Scanned / image-only PDF fallback
            doc = ExtractedDocument(
                id=f"GST-{uuid.uuid4().hex[:8].upper()}",
                source_filename=filename,
                document_type="Scanned Bill",
            )
            doc = reconcile_and_score(doc)
            doc.validation_issues.insert(
                0,
                ValidationIssue(
                    field="source_filename",
                    severity="amber",
                    message="Scanned/image-only PDF detected (no selectable text layer). Please verify or enter fields manually.",
                ),
            )
            return doc

        return _extract_fields_from_text(combined_text, all_tables, filename)

    # Image file (.png, .jpg, .jpeg, .webp, .tiff, .bmp)
    try:
        with Image.open(io.BytesIO(content)) as img:
            w, h = img.size
            fmt = img.format or "IMAGE"
    except Exception as exc:
        doc = ExtractedDocument(
            id=f"GST-{uuid.uuid4().hex[:8].upper()}",
            source_filename=filename,
            document_type="Scanned Bill",
        )
        doc = reconcile_and_score(doc)
        doc.validation_issues.append(
            ValidationIssue(field="source_filename", severity="red", message=f"Invalid image file: {exc}")
        )
        return doc

    doc = ExtractedDocument(
        id=f"GST-{uuid.uuid4().hex[:8].upper()}",
        source_filename=filename,
        document_type="Scanned Bill",
    )
    doc = reconcile_and_score(doc)
    doc.validation_issues.insert(
        0,
        ValidationIssue(
            field="source_filename",
            severity="amber",
            message=f"Scanned bill image ({fmt}, {w}x{h}px) staged locally. Enter or verify GST fields below for Tally/Excel export.",
        ),
    )
    return doc


def extract_batch(files: list[tuple[str, bytes]]) -> BatchExtractionResponse:
    """Process unique uploaded Indian GST documents in RAM (deduplicating identical files)."""
    start = time.perf_counter()
    seen_hashes: set[str] = set()
    docs: list[ExtractedDocument] = []
    for fname, data in files:
        fhash = hashlib.sha256(data).hexdigest()
        if fhash in seen_hashes:
            continue
        seen_hashes.add(fhash)
        doc = extract_single_file(fname, data)
        doc.file_hash = fhash
        docs.append(doc)
    elapsed_ms = max(1, int((time.perf_counter() - start) * 1000))
    return BatchExtractionResponse(
        documents=docs,
        processing_ms=elapsed_ms,
        privacy_mode="zero-retention-local",
    )
