from __future__ import annotations

import io
import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

from app.extractor import reconcile_and_score, validate_gstin
from app.main import app
from app.models import ExtractedDocument
from app.security import ZohoCredentials, security_store
from app.zoho_books import push_documents_to_zoho

client = TestClient(app)


def _login_demo_client(test_client: TestClient) -> None:
    res = test_client.post(
        "/api/auth/login",
        json={"email": "demo@ca-firm.local", "password": "IndiaGST@2026", "ttl_minutes": 15},
    )
    assert res.status_code == 200


def test_health_and_ui() -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["privacy_mode"] == "zero-retention-local"

    ui = client.get("/")
    assert ui.status_code == 200
    assert "India GST Invoice &amp; Tally Extractor" in ui.text
    assert "Privacy-First / Zero Data Retention" in ui.text


def test_auth_required_and_auto_delete_security() -> None:
    anon = TestClient(app)
    assert anon.post("/api/demo").status_code == 401
    assert anon.get("/api/session/status").status_code == 401

    # Register a new client
    reg = anon.post(
        "/api/auth/register",
        json={
            "email": "ca.test@example.in",
            "password": "StrongPassword123",
            "client_name": "Test CA LLP",
            "ttl_minutes": 5,
        },
    )
    assert reg.status_code == 201
    assert reg.json()["client_name"] == "Test CA LLP"

    # Load demo docs into isolated session RAM
    demo = anon.post("/api/demo")
    assert demo.status_code == 200
    assert anon.get("/api/session/status").json()["doc_count"] == 2

    # Immediate wipe
    wipe = anon.post("/api/session/wipe")
    assert wipe.status_code == 200
    assert wipe.json()["wiped_documents"] == 2
    assert anon.get("/api/session/status").json()["doc_count"] == 0

    # Simulate TTL expiration -> auto-delete sweeper purges session
    anon.post("/api/demo")
    token = anon.cookies.get("gst_session_token")
    assert token is not None
    sess = security_store.get_session(token)
    assert sess is not None
    sess.expires_at = time.time() - 5  # force expired
    expired_count, wiped_docs = security_store.purge_expired_sessions()
    assert expired_count >= 1
    assert wiped_docs >= 2
    assert anon.get("/api/session/status").status_code == 401


def test_gstin_validator() -> None:
    assert validate_gstin("27AABCS1429B1Z5") is True
    assert validate_gstin("24AAACK8912K1Z8") is True
    assert validate_gstin("99AABCS1429B1Z5") is False
    assert validate_gstin("27AABCS1429B1Z") is False
    assert validate_gstin("INVALIDGSTIN123") is False


def test_demo_endpoint_and_sample_pdf_extraction() -> None:
    authed = TestClient(app)
    _login_demo_client(authed)

    demo_res = authed.post("/api/demo")
    assert demo_res.status_code == 200
    docs = demo_res.json()["documents"]
    assert len(docs) == 2

    mh = docs[0]
    assert mh["supplier_gstin"] == "27AABCS1429B1Z5"
    assert mh["buyer_gstin"] == "27AADCB2230M1Z2"
    assert mh["place_of_supply_code"] == "27"
    assert mh["supply_type"] == "Intra-State"
    assert mh["taxable_value"] == 112000.0
    assert mh["cgst_amount"] == 10080.0
    assert mh["sgst_amount"] == 10080.0
    assert mh["igst_amount"] == 0.0
    assert mh["total_amount"] == 132160.0
    assert len(mh["irn"]) == 64
    assert mh["ack_no"] == "112614908234517"
    assert len(mh["line_items"]) == 3
    assert mh["validation_status"] == "Verified"

    sample_path = Path("sample_india_gst_invoice.pdf")
    assert sample_path.exists()
    with sample_path.open("rb") as f:
        upload_res = authed.post(
            "/api/extract",
            files=[("files", ("sample_india_gst_invoice.pdf", f.read(), "application/pdf"))],
        )
    assert upload_res.status_code == 200
    uploaded_doc = upload_res.json()["documents"][0]
    assert uploaded_doc["validation_status"] == "Verified"
    assert uploaded_doc["total_amount"] == 132160.0


def test_validation_flags_red_mismatches() -> None:
    bad_doc = ExtractedDocument(
        id="TEST-1",
        source_filename="bad.pdf",
        supplier_name="Test Corp",
        supplier_gstin="27AABCS1429B1Z5",
        buyer_gstin="27AADCB2230M1Z2",
        invoice_number="INV-001",
        invoice_date="2026-12-18",
        place_of_supply_code="27",
        taxable_value=10000.0,
        cgst_amount=0.0,
        sgst_amount=0.0,
        igst_amount=1800.0,
        total_amount=12500.0,
    )
    checked = reconcile_and_score(bad_doc)
    assert checked.validation_status == "Needs Review"
    assert checked.math_valid is False
    assert checked.tax_logic_valid is False


def test_image_upload_handled_gracefully() -> None:
    authed = TestClient(app)
    _login_demo_client(authed)

    img = Image.new("RGB", (200, 100), color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    res = authed.post(
        "/api/extract",
        files=[("files", ("scanned_bill.png", buf.getvalue(), "image/png"))],
    )
    assert res.status_code == 200
    doc = res.json()["documents"][0]
    assert doc["document_type"] == "Scanned Bill"
    assert doc["validation_status"] == "Needs Review"


def test_exports_and_auto_delete_on_export() -> None:
    authed = TestClient(app)
    _login_demo_client(authed)
    docs = authed.post("/api/demo").json()["documents"]
    payload = {"documents": docs, "include_line_items": True}

    csv_res = authed.post("/api/export/csv", json=payload)
    assert csv_res.status_code == 200
    assert "27AABCS1429B1Z5" in csv_res.content.decode("utf-8-sig")

    xml_res = authed.post("/api/export/tally-xml", json=payload)
    assert xml_res.status_code == 200
    root = ET.fromstring(xml_res.content)
    assert len(root.findall(".//VOUCHER")) == 2

    # Export XLSX with auto_delete_after_export=True
    xlsx_res = authed.post(
        "/api/export/xlsx",
        json={**payload, "auto_delete_after_export": True},
    )
    assert xlsx_res.status_code == 200
    assert xlsx_res.headers.get("X-Auto-Deleted") == "true"
    wb = load_workbook(io.BytesIO(xlsx_res.content))
    assert set(wb.sheetnames) == {"GST_Purchase_Register", "Line_Items_HSN", "HSN_Summary"}
    assert authed.get("/api/session/status").json()["doc_count"] == 0


def test_zoho_books_dry_run_and_mock_live_push() -> None:
    authed = TestClient(app)
    _login_demo_client(authed)
    docs = authed.post("/api/demo").json()["documents"]

    # 1. Dry-run via API endpoint
    dry_res = authed.post(
        "/api/zoho/push",
        json={"documents": docs, "dry_run": True, "auto_delete_after_push": False},
    )
    assert dry_res.status_code == 200
    dry_data = dry_res.json()
    assert dry_data["dry_run_count"] == 2
    assert dry_data["results"][0]["payload_preview"]["gst_no"] == "27AABCS1429B1Z5"
    assert dry_data["results"][0]["payload_preview"]["place_of_supply"] == "27"
    assert dry_data["results"][0]["payload_preview"]["line_items"][0]["hsn_or_sac"] == "84831099"

    # 2. Live push via mocked httpx.AsyncClient
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/contacts") and request.method == "GET":
            return httpx.Response(200, json={"code": 0, "contacts": [{"contact_id": "VEND-101"}]})
        if request.url.path.endswith("/bills") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                201,
                json={"code": 0, "bill": {"bill_id": f"BILL-{body['bill_number']}"}},
            )
        return httpx.Response(404, json={"message": "Not found"})

    import asyncio

    creds = ZohoCredentials(org_id="60012345", api_domain="in", access_token="1000.test")
    parsed_docs = [ExtractedDocument(**d) for d in docs]

    async def _run() -> list:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            return await push_documents_to_zoho(parsed_docs, creds=creds, dry_run=False, http_client=mock_client)

    live_results = asyncio.run(_run())
    assert len(live_results) == 2
    assert all(r.status == "pushed" for r in live_results)
    assert live_results[0].zoho_vendor_id == "VEND-101"
    assert live_results[0].zoho_bill_id == "BILL-SPE/2026-27/0842"
