from __future__ import annotations

import httpx

from app.models import ExtractedDocument, ZohoPushResult
from app.security import ZohoCredentials

ZOHO_DOMAINS: dict[str, tuple[str, str]] = {
    "in": ("https://www.zohoapis.in/books/v3", "https://accounts.zoho.in/oauth/v2/token"),
    "com": ("https://www.zohoapis.com/books/v3", "https://accounts.zoho.com/oauth/v2/token"),
    "eu": ("https://www.zohoapis.eu/books/v3", "https://accounts.zoho.eu/oauth/v2/token"),
}


def get_zoho_urls(api_domain: str) -> tuple[str, str]:
    key = (api_domain or "in").strip().lower()
    if key not in ZOHO_DOMAINS:
        key = "in"
    return ZOHO_DOMAINS[key]


def build_zoho_bill_payload(
    doc: ExtractedDocument,
    vendor_id: str | None = None,
    creds: ZohoCredentials | None = None,
) -> dict:
    """
    Build a Zoho Books India API v3 Vendor Bill payload from an extracted GST invoice.
    """
    default_account_id = creds.default_account_id.strip() if creds else ""
    intra_tax_id = creds.intra_tax_id.strip() if creds else ""
    inter_tax_id = creds.inter_tax_id.strip() if creds else ""

    total_gst_rate = round(
        doc.igst_rate if doc.supply_type == "Inter-State" else (doc.cgst_rate + doc.sgst_rate),
        2,
    )
    selected_tax_id = inter_tax_id if doc.supply_type == "Inter-State" else intra_tax_id

    line_items_payload: list[dict] = []
    if doc.line_items:
        for item in doc.line_items:
            li: dict = {
                "name": item.description[:100] or "GST Purchase Item",
                "description": item.description,
                "quantity": item.qty or 1.0,
                "rate": item.unit_price if item.unit_price > 0 else item.taxable_value,
            }
            if item.hsn_sac:
                li["hsn_or_sac"] = item.hsn_sac
            if default_account_id:
                li["account_id"] = default_account_id
            if selected_tax_id:
                li["tax_id"] = selected_tax_id
            elif total_gst_rate > 0:
                li["tax_percentage"] = total_gst_rate
            line_items_payload.append(li)
    else:
        li = {
            "name": f"Purchase - {doc.invoice_number or doc.id}",
            "description": f"Taxable value from {doc.source_filename}",
            "quantity": 1.0,
            "rate": doc.taxable_value,
        }
        if default_account_id:
            li["account_id"] = default_account_id
        if selected_tax_id:
            li["tax_id"] = selected_tax_id
        elif total_gst_rate > 0:
            li["tax_percentage"] = total_gst_rate
        line_items_payload.append(li)

    notes_parts = [
        f"Imported via India GST Invoice & Tally Extractor ({doc.supply_type})",
        f"Supplier GSTIN: {doc.supplier_gstin or 'N/A'}",
        f"Taxable: INR {doc.taxable_value:,.2f}",
        f"CGST: INR {doc.cgst_amount:,.2f} | SGST: INR {doc.sgst_amount:,.2f} | IGST: INR {doc.igst_amount:,.2f}",
        f"Total: INR {doc.total_amount:,.2f}",
    ]
    if doc.irn:
        notes_parts.append(f"e-Invoice IRN: {doc.irn}")
    if doc.ack_no:
        notes_parts.append(f"Ack No: {doc.ack_no}")

    payload: dict = {
        "vendor_id": vendor_id or f"DRY_RUN_VENDOR_{doc.supplier_gstin or 'UNKNOWN'}",
        "bill_number": doc.invoice_number or doc.id,
        "reference_number": doc.ack_no or doc.id,
        "date": doc.invoice_date or "2026-12-21",
        "place_of_supply": doc.place_of_supply_code or (doc.supplier_gstin[:2] if len(doc.supplier_gstin) >= 2 else ""),
        "gst_treatment": "business_gst" if doc.supplier_gstin_valid else "business_none",
        "gst_no": doc.supplier_gstin,
        "currency_code": "INR",
        "notes": "\n".join(notes_parts),
        "line_items": line_items_payload,
    }

    # Include small rounding adjustment if present (within ₹1.00 tolerance)
    computed = round(doc.taxable_value + doc.cgst_amount + doc.sgst_amount + doc.igst_amount, 2)
    round_diff = round(doc.total_amount - computed, 2)
    if abs(round_diff) >= 0.01:
        payload["adjustment"] = round_diff
        payload["adjustment_description"] = "Round Off"

    return payload


def build_zoho_vendor_payload(doc: ExtractedDocument) -> dict:
    """Build a Zoho Books India Vendor creation payload when GSTIN is not yet registered."""
    return {
        "contact_name": doc.supplier_name.strip() or f"Vendor {doc.supplier_gstin or doc.id}",
        "company_name": doc.supplier_name.strip(),
        "contact_type": "vendor",
        "gst_treatment": "business_gst" if doc.supplier_gstin_valid else "business_none",
        "gst_no": doc.supplier_gstin,
        "place_of_contact": doc.supplier_gstin[:2] if len(doc.supplier_gstin) >= 2 else doc.place_of_supply_code,
    }


async def _refresh_access_token(client: httpx.AsyncClient, creds: ZohoCredentials) -> str:
    _, accounts_url = get_zoho_urls(creds.api_domain)
    resp = await client.post(
        accounts_url,
        params={
            "refresh_token": creds.refresh_token.strip(),
            "client_id": creds.client_id.strip(),
            "client_secret": creds.client_secret.strip(),
            "grant_type": "refresh_token",
        },
    )
    resp.raise_for_status()
    data = resp.json()
    token = data.get("access_token")
    if not token:
        raise ValueError(f"Zoho OAuth token refresh failed: {data.get('error', data)}")
    creds.access_token = token
    return token


async def _find_or_create_vendor(
    client: httpx.AsyncClient,
    api_base: str,
    headers: dict[str, str],
    org_id: str,
    doc: ExtractedDocument,
) -> tuple[str, bool]:
    """Lookup vendor in Zoho Books by GSTIN or name; create if not found. Returns (vendor_id, created)."""
    search_params = {"organization_id": org_id, "contact_type": "vendor"}
    if doc.supplier_gstin:
        search_params["gst_no"] = doc.supplier_gstin
    elif doc.supplier_name:
        search_params["contact_name"] = doc.supplier_name

    lookup_resp = await client.get(f"{api_base}/contacts", params=search_params, headers=headers)
    if lookup_resp.status_code == 200:
        contacts = lookup_resp.json().get("contacts") or []
        if contacts:
            return str(contacts[0]["contact_id"]), False

    create_resp = await client.post(
        f"{api_base}/contacts",
        params={"organization_id": org_id},
        headers=headers,
        json=build_zoho_vendor_payload(doc),
    )
    create_resp.raise_for_status()
    created_data = create_resp.json()
    if created_data.get("code") not in (0, None):
        raise ValueError(created_data.get("message", "Failed to create Zoho vendor"))
    contact = created_data.get("contact") or {}
    vendor_id = str(contact.get("contact_id", ""))
    if not vendor_id:
        raise ValueError("Zoho Books vendor response missing contact_id.")
    return vendor_id, True


async def push_documents_to_zoho(
    documents: list[ExtractedDocument],
    creds: ZohoCredentials,
    dry_run: bool = False,
    http_client: httpx.AsyncClient | None = None,
) -> list[ZohoPushResult]:
    """
    Push extracted GST invoices as Vendor Bills to Zoho Books India API v3.
    Supports safe dry-run payload preview without external calls.
    """
    results: list[ZohoPushResult] = []
    api_base, _ = get_zoho_urls(creds.api_domain)

    if dry_run:
        for doc in documents:
            payload = build_zoho_bill_payload(doc, vendor_id=None, creds=creds)
            results.append(
                ZohoPushResult(
                    doc_id=doc.id,
                    invoice_number=doc.invoice_number or doc.id,
                    supplier_name=doc.supplier_name,
                    status="dry_run",
                    message=f"Validated Zoho Books ({creds.api_domain.upper()}) /bills payload (no live call made).",
                    zoho_bill_id="",
                    zoho_vendor_id="",
                    payload_preview=payload,
                )
            )
        return results

    if not creds.is_live_configured():
        for doc in documents:
            results.append(
                ZohoPushResult(
                    doc_id=doc.id,
                    invoice_number=doc.invoice_number or doc.id,
                    supplier_name=doc.supplier_name,
                    status="failed",
                    message="Zoho Books credentials missing. Configure Org ID + Access Token (or Refresh Token) or use Dry-Run mode.",
                )
            )
        return results

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        access_token = creds.access_token.strip()
        if not access_token and creds.refresh_token.strip():
            access_token = await _refresh_access_token(client, creds)

        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
        org_id = creds.org_id.strip()

        for doc in documents:
            try:
                vendor_id, vendor_created = await _find_or_create_vendor(
                    client, api_base, headers, org_id, doc
                )
                bill_payload = build_zoho_bill_payload(doc, vendor_id=vendor_id, creds=creds)
                bill_resp = await client.post(
                    f"{api_base}/bills",
                    params={"organization_id": org_id},
                    headers=headers,
                    json=bill_payload,
                )

                # Retry once on 401 if refresh token is available
                if bill_resp.status_code == 401 and creds.refresh_token.strip():
                    access_token = await _refresh_access_token(client, creds)
                    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
                    bill_resp = await client.post(
                        f"{api_base}/bills",
                        params={"organization_id": org_id},
                        headers=headers,
                        json=bill_payload,
                    )

                bill_data = bill_resp.json()
                if bill_resp.status_code >= 400 or bill_data.get("code") not in (0, None):
                    results.append(
                        ZohoPushResult(
                            doc_id=doc.id,
                            invoice_number=doc.invoice_number or doc.id,
                            supplier_name=doc.supplier_name,
                            status="failed",
                            message=bill_data.get("message") or f"HTTP {bill_resp.status_code} from Zoho Books",
                            zoho_vendor_id=vendor_id,
                            payload_preview=bill_payload,
                        )
                    )
                    continue

                bill = bill_data.get("bill") or {}
                results.append(
                    ZohoPushResult(
                        doc_id=doc.id,
                        invoice_number=doc.invoice_number or doc.id,
                        supplier_name=doc.supplier_name,
                        status="pushed",
                        message=(
                            f"Pushed to Zoho Books ({'new vendor created' if vendor_created else 'matched existing vendor'})."
                        ),
                        zoho_bill_id=str(bill.get("bill_id", "")),
                        zoho_vendor_id=vendor_id,
                        payload_preview=bill_payload,
                    )
                )
            except Exception as exc:
                results.append(
                    ZohoPushResult(
                        doc_id=doc.id,
                        invoice_number=doc.invoice_number or doc.id,
                        supplier_name=doc.supplier_name,
                        status="failed",
                        message=str(exc),
                    )
                )
    finally:
        if owns_client:
            await client.aclose()

    return results
