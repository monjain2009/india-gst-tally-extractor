from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

from app.extractor import reconcile_and_score, validate_gstin
from app.license_store import access_store
from app.main import app
from app.models import ExtractedDocument

client = TestClient(app)


def test_health_and_ui() -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["auth_mode"] == "license-access-code"

    ui = client.get("/")
    assert ui.status_code == 200
    assert "India GST Invoice &amp; Tally Extractor" in ui.text
    assert "Access Code" in ui.text
    assert "Access Code Manager" in ui.text


def test_one_time_demo_code_and_paid_revocation() -> None:
    headers = {"X-Admin-Secret": "ADMIN123"}

    # Verify no default DEMO123 or blank access code works unless explicitly seeded
    assert (
        client.post(
            "/api/access/verify",
            data={"passcode": ""},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/access/verify",
            data={"passcode": "DEMO123"},
        ).status_code
        == 401
    )

    # 1. Admin creates a one-time demo code (max 10 PDFs)
    create_demo = client.post(
        "/api/admin/codes",
        headers=headers,
        json={"client_name": "Prospect A", "plan": "demo"},
    )
    assert create_demo.status_code == 201
    demo_code = create_demo.json()["code"]
    assert demo_code.startswith("DEMO-")

    verify_res = client.post("/api/access/verify", data={"passcode": demo_code})
    assert verify_res.status_code == 200
    assert verify_res.json()["valid"] is True
    assert verify_res.json()["pdfs_remaining"] == 10

    # 2. >10 distinct PDFs rejected on demo code (and does NOT mark it used yet)
    eleven_files = [("files", (f"f_{i}.pdf", f"%PDF-dummy-{i}".encode(), "application/pdf")) for i in range(11)]
    cap_res = client.post("/api/extract", data={"passcode": demo_code}, files=eleven_files)
    assert cap_res.status_code == 400
    assert "Demo limit is 10 PDFs total" in cap_res.json()["detail"]

    # 3. Consume all 10 distinct PDFs across 2 batches (5 + 5 = 10)
    five_files_a = [("files", (f"a_{i}.pdf", f"%PDF-a-{i}".encode(), "application/pdf")) for i in range(5)]
    five_files_b = [("files", (f"b_{i}.pdf", f"%PDF-b-{i}".encode(), "application/pdf")) for i in range(5)]
    assert client.post("/api/extract", data={"passcode": demo_code}, files=five_files_a).status_code == 200
    assert client.post("/api/extract", data={"passcode": demo_code}, files=five_files_b).status_code == 200

    # 4. 11th PDF on the same demo code is permanently blocked ('used')
    one_more = [("files", ("extra.pdf", b"%PDF-extra", "application/pdf"))]
    reuse_res = client.post("/api/extract", data={"passcode": demo_code}, files=one_more)
    assert reuse_res.status_code == 403
    assert "already been used" in reuse_res.json()["detail"]

    # 5. Admin creates a paid client code, uses it, then revokes it
    create_paid = client.post(
        "/api/admin/codes",
        headers=headers,
        json={"code": "SHARMA2026", "client_name": "Sharma CA", "plan": "paid"},
    )
    assert create_paid.status_code == 201
    assert client.post("/api/demo", data={"passcode": "SHARMA2026"}).status_code == 200

    # Revoke unpaid client
    revoke_res = client.patch(
        "/api/admin/codes/SHARMA2026",
        headers=headers,
        json={"status": "revoked"},
    )
    assert revoke_res.status_code == 200
    blocked = client.post("/api/demo", data={"passcode": "SHARMA2026"})
    assert blocked.status_code == 403
    assert "revoked" in blocked.json()["detail"]

    # Clean up test codes
    client.delete(f"/api/admin/codes/{demo_code}", headers=headers)
    client.delete("/api/admin/codes/SHARMA2026", headers=headers)


def test_buyer_gstin_lock_and_monthly_quota() -> None:
    headers = {"X-Admin-Secret": "ADMIN123"}
    code = "LOCKED-MH"
    client.delete(f"/api/admin/codes/{code}", headers=headers)

    # Create a paid code locked to Buyer GSTIN 27AADCB2230M1Z2 with max 1 PDF/month
    res = client.post(
        "/api/admin/codes",
        headers=headers,
        json={
            "code": code,
            "client_name": "Bharat Auto",
            "plan": "paid",
            "max_pdfs": 1,
            "allowed_buyer_gstins": "27AADCB2230M1Z2",
        },
    )
    assert res.status_code == 201
    assert res.json()["allowed_buyer_gstins"] == "27AADCB2230M1Z2"
    assert res.json()["usage_period"] != ""

    # 1. Mismatched Buyer GSTIN (sample 04 has Buyer GSTIN 29AAAFB1190H1Z4) is rejected without consuming quota
    wrong_pdf = Path("sample_invoices_10/04_TN_to_KA_Inter_Textiles.pdf").read_bytes()
    blocked_gstin = client.post(
        "/api/extract",
        data={"passcode": code},
        files=[("files", ("wrong_buyer.pdf", wrong_pdf, "application/pdf"))],
    )
    assert blocked_gstin.status_code == 403
    assert "locked to Buyer GSTIN" in blocked_gstin.json()["detail"]

    # 2. Matching Buyer GSTIN (sample 01 has Buyer GSTIN 27AADCB2230M1Z2) succeeds and consumes 1/1
    ok_pdf = Path("sample_invoices_10/01_MH_Intra_Pune_Auto.pdf").read_bytes()
    ok_res = client.post(
        "/api/extract",
        data={"passcode": code},
        files=[("files", ("ok_buyer.pdf", ok_pdf, "application/pdf"))],
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["pdfs_processed"] == 1
    assert ok_res.json()["quota_limit"] == 1

    # 3. Second PDF exceeds monthly quota of 1 -> rejected
    second_pdf = Path("sample_invoices_10/02_GJ_to_MH_Inter_Polymers.pdf").read_bytes()
    quota_res = client.post(
        "/api/extract",
        data={"passcode": code},
        files=[("files", ("second.pdf", second_pdf, "application/pdf"))],
    )
    assert quota_res.status_code == 403
    assert "Monthly plan quota of 1 PDFs reached" in quota_res.json()["detail"]

    # 4. Admin resets quota -> succeeds again
    reset_res = client.patch(
        f"/api/admin/codes/{code}",
        headers=headers,
        json={"reset_usage": True, "status": "active"},
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["pdfs_used"] == 0
    assert (
        client.post(
            "/api/extract",
            data={"passcode": code},
            files=[("files", ("second.pdf", second_pdf, "application/pdf"))],
        ).status_code
        == 200
    )

    client.delete(f"/api/admin/codes/{code}", headers=headers)


def test_gstin_validator() -> None:
    assert validate_gstin("27AABCS1429B1Z5") is True
    assert validate_gstin("24AAACK8912K1Z8") is True
    assert validate_gstin("99AABCS1429B1Z5") is False
    assert validate_gstin("27AABCS1429B1Z") is False
    assert validate_gstin("INVALIDGSTIN123") is False


def test_demo_endpoint_and_sample_pdf_extraction() -> None:
    # Ensure a fresh paid test code for extraction tests
    access_store.delete_code("TESTPRO")
    access_store.create_code(code="TESTPRO", client_name="Test", plan="paid")

    demo_res = client.post("/api/demo", data={"passcode": "TESTPRO"})
    assert demo_res.status_code == 200
    docs = demo_res.json()["documents"]
    assert len(docs) == 2

    mh = docs[0]
    assert mh["supplier_gstin"] == "27AABCS1429B1Z5"
    assert mh["buyer_gstin"] == "27AADCB2230M1Z2"
    assert mh["place_of_supply_code"] == "27"
    assert mh["supply_type"] == "Intra-State"
    assert mh["taxable_value"] == 112000.0
    assert mh["total_amount"] == 132160.0
    assert len(mh["irn"]) == 64
    assert mh["validation_status"] == "Verified"

    sample_path = Path("sample_india_gst_invoice.pdf")
    assert sample_path.exists()
    with sample_path.open("rb") as f:
        pdf_bytes = f.read()
        upload_res = client.post(
            "/api/extract",
            data={"passcode": "TESTPRO"},
            files=[
                ("files", ("sample_india_gst_invoice.pdf", pdf_bytes, "application/pdf")),
                ("files", ("sample_copy.pdf", pdf_bytes, "application/pdf")),
            ],
        )
    assert upload_res.status_code == 200
    assert len(upload_res.json()["documents"]) == 1  # duplicate PDF deduplicated
    assert upload_res.json()["documents"][0]["validation_status"] == "Verified"
    access_store.delete_code("TESTPRO")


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
    access_store.delete_code("TESTIMG")
    access_store.create_code(code="TESTIMG", client_name="Test", plan="paid")
    img = Image.new("RGB", (200, 100), color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    res = client.post(
        "/api/extract",
        data={"passcode": "TESTIMG"},
        files=[("files", ("scanned_bill.png", buf.getvalue(), "image/png"))],
    )
    assert res.status_code == 200
    doc = res.json()["documents"][0]
    assert doc["document_type"] == "Scanned Bill"
    assert doc["validation_status"] == "Needs Review"
    access_store.delete_code("TESTIMG")


def test_exports_csv_xlsx_and_tally_xml() -> None:
    access_store.delete_code("TESTEXP")
    access_store.create_code(code="TESTEXP", client_name="Test", plan="paid")
    docs = client.post("/api/demo", data={"passcode": "TESTEXP"}).json()["documents"]
    payload = {"documents": docs, "include_line_items": True}

    csv_res = client.post("/api/export/csv", json=payload)
    assert csv_res.status_code == 200
    assert "27AABCS1429B1Z5" in csv_res.content.decode("utf-8-sig")

    xlsx_res = client.post("/api/export/xlsx", json=payload)
    assert xlsx_res.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_res.content))
    assert set(wb.sheetnames) == {"GST_Purchase_Register", "Line_Items_HSN", "HSN_Summary"}

    xml_res = client.post("/api/export/tally-xml", json=payload)
    assert xml_res.status_code == 200
    root = ET.fromstring(xml_res.content)
    assert len(root.findall(".//VOUCHER")) == 2
    access_store.delete_code("TESTEXP")
