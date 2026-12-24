from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.demo_data import (
    build_gujarat_inter_gst_pdf,
    build_maharashtra_intra_gst_pdf,
    get_demo_pdfs,
)
from app.exporter import export_to_csv, export_to_tally_xml, export_to_xlsx
from app.extractor import extract_batch, reconcile_and_score
from app.license_store import CodeStatus, PlanType, access_store
from app.models import (
    BatchExtractionResponse,
    ExportRequest,
    ExtractedDocument,
    ZohoPushRequest,
    ZohoPushResponse,
)
from app.security import ZohoCredentials
from app.zoho_books import push_documents_to_zoho

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}


class CreateAccessCodeRequest(BaseModel):
    code: str | None = None
    client_name: str = ""
    plan: PlanType = "demo"
    max_pdfs: int | None = None
    expires_at: str | None = None
    allowed_buyer_gstins: str = ""


class UpdateAccessCodeRequest(BaseModel):
    status: CodeStatus | None = None
    client_name: str | None = None
    max_pdfs: int | None = None
    expires_at: str | None = None
    allowed_buyer_gstins: str | None = None
    reset_usage: bool = False


def require_admin(x_admin_secret: str = Header(default="")) -> None:
    expected = os.getenv("ADMIN_SECRET", "ADMIN123")
    if not x_admin_secret or not hmac.compare_digest(x_admin_secret, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin secret.",
        )


app = FastAPI(
    title="India GST Invoice & Tally Extractor",
    description="FastAPI + Tailwind CSS pipeline with one-time demo access codes, paid client license management, and zero-retention RAM processing.",
    version="1.3.0",
)

app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=["*"])
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "India GST Invoice & Tally Extractor",
        "auth_mode": "license-access-code",
        "upgrade_url": os.getenv(
            "UPGRADE_URL",
            "mailto:sales@yourcafirm.in?subject=Upgrade%20India%20GST%20Extractor%20Pro",
        ),
    }


@app.post("/api/access/verify")
async def verify_access_code_endpoint(passcode: str = Form("")) -> dict:
    """Validate an access code before unlocking the upload zone (does not consume quota)."""
    record = access_store.validate_only(passcode)
    max_pdfs = record["max_pdfs"]
    pdfs_used = int(record["pdfs_used"])
    remaining = max(0, max_pdfs - pdfs_used) if max_pdfs is not None else None
    return {
        "valid": True,
        "code": record["code"],
        "plan": record["plan"],
        "status": record["status"],
        "pdfs_used": pdfs_used,
        "max_pdfs": max_pdfs,
        "pdfs_remaining": remaining,
        "expires_at": record["expires_at"],
    }


@app.post("/api/extract", response_model=BatchExtractionResponse)
async def extract_documents(
    files: list[UploadFile] = File(...),
    passcode: str = Form(""),
) -> BatchExtractionResponse:
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    import hashlib

    in_memory_files: list[tuple[str, bytes]] = []
    seen_hashes: set[str] = set()
    for upload in files:
        filename = upload.filename or "invoice.pdf"
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file '{filename}'. Accepted formats: PDF, PNG, JPG, WEBP, TIFF, BMP.",
            )
        content = await upload.read()
        if not content:
            raise HTTPException(
                status_code=400,
                detail=f"Uploaded file '{filename}' is empty.",
            )
        fhash = hashlib.sha256(content).hexdigest()
        if fhash in seen_hashes:
            continue
        seen_hashes.add(fhash)
        in_memory_files.append((filename, content))

    # 1. Verify code & remaining quota before parsing PDFs
    pre_record = access_store.check_quota_available(passcode, len(in_memory_files))

    # 2. Extract in RAM and enforce Buyer GSTIN lock (if configured for this code)
    batch = extract_batch(in_memory_files)
    access_store.validate_buyer_gstins(pre_record, [d.buyer_gstin for d in batch.documents])

    # 3. Record usage atomically only after Buyer GSTIN check succeeds
    record = access_store.validate_and_consume(passcode, len(in_memory_files))
    batch.pdfs_processed = int(record["pdfs_used"])
    limit = record["max_pdfs"] or (10 if record["plan"] == "demo" else 0)
    batch.quota_limit = limit
    batch.pdfs_remaining = max(0, limit - batch.pdfs_processed) if limit > 0 else 999999
    batch.quota_exceeded = record["status"] == "used" or (limit > 0 and batch.pdfs_processed >= limit)
    return batch


@app.post("/api/demo", response_model=BatchExtractionResponse)
async def load_demo_samples(passcode: str = Form("")) -> BatchExtractionResponse:
    """Preview built-in sample invoices without consuming the client's 10-PDF upload quota."""
    record = access_store.validate_only(passcode)
    batch = extract_batch(get_demo_pdfs())
    batch.pdfs_processed = int(record["pdfs_used"])
    limit = record["max_pdfs"] or 10
    batch.quota_limit = limit
    batch.pdfs_remaining = max(0, limit - batch.pdfs_processed) if record["plan"] == "demo" else 999999
    batch.quota_exceeded = record["status"] == "used"
    return batch


@app.get("/api/demo-pdf/{sample_key}")
async def download_demo_pdf(sample_key: str) -> Response:
    if sample_key == "mh":
        data = build_maharashtra_intra_gst_pdf()
        filename = "sample_india_gst_invoice_MH.pdf"
    elif sample_key == "gj":
        data = build_gujarat_inter_gst_pdf()
        filename = "sample_india_gst_invoice_GJ_IGST.pdf"
    else:
        raise HTTPException(status_code=404, detail="Unknown demo sample key. Use 'mh' or 'gj'.")

    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/revalidate", response_model=ExtractedDocument)
async def revalidate_document(doc: ExtractedDocument) -> ExtractedDocument:
    return reconcile_and_score(doc)


@app.post("/api/export/csv")
async def export_csv_endpoint(payload: ExportRequest) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    csv_bytes = export_to_csv(payload.documents, include_line_items=payload.include_line_items)
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="india_gst_tally_export.csv"'},
    )


@app.post("/api/export/xlsx")
async def export_xlsx_endpoint(payload: ExportRequest) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    xlsx_bytes = export_to_xlsx(payload.documents)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="india_gst_tally_export.xlsx"'},
    )


@app.post("/api/export/tally-xml")
async def export_tally_xml_endpoint(payload: ExportRequest) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    xml_bytes = export_to_tally_xml(
        payload.documents,
        purchase_ledger=payload.tally_purchase_ledger or "GST Purchases",
    )
    return Response(
        content=xml_bytes,
        media_type="application/xml; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="tally_purchase_vouchers.xml"'},
    )


@app.post("/api/zoho/push", response_model=ZohoPushResponse)
async def push_to_zoho_books(payload: ZohoPushRequest) -> ZohoPushResponse:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents selected for Zoho Books push.")

    creds = ZohoCredentials(
        org_id=os.getenv("ZOHO_ORG_ID", "").strip(),
        api_domain=os.getenv("ZOHO_API_DOMAIN", "in").strip().lower() or "in",
        access_token=os.getenv("ZOHO_ACCESS_TOKEN", "").strip(),
        refresh_token=os.getenv("ZOHO_REFRESH_TOKEN", "").strip(),
        client_id=os.getenv("ZOHO_CLIENT_ID", "").strip(),
        client_secret=os.getenv("ZOHO_CLIENT_SECRET", "").strip(),
        default_account_id=os.getenv("ZOHO_DEFAULT_ACCOUNT_ID", "").strip(),
        intra_tax_id=os.getenv("ZOHO_INTRA_TAX_ID", "").strip(),
        inter_tax_id=os.getenv("ZOHO_INTER_TAX_ID", "").strip(),
    )

    results = await push_documents_to_zoho(
        payload.documents,
        creds=creds,
        dry_run=payload.dry_run,
    )
    pushed_count = sum(1 for r in results if r.status == "pushed")
    dry_run_count = sum(1 for r in results if r.status == "dry_run")
    failed_count = sum(1 for r in results if r.status == "failed")

    return ZohoPushResponse(
        results=results,
        pushed_count=pushed_count,
        dry_run_count=dry_run_count,
        failed_count=failed_count,
        wiped_from_ram=False,
    )


# ---------------------------------------------------------------------------
# Admin Access Code Management (Protected by X-Admin-Secret)
# ---------------------------------------------------------------------------


@app.get("/api/admin/codes", dependencies=[Depends(require_admin)])
async def admin_list_codes() -> dict[str, list[dict]]:
    return {"codes": access_store.list_codes()}


@app.post("/api/admin/codes", dependencies=[Depends(require_admin)], status_code=201)
async def admin_create_code(payload: CreateAccessCodeRequest) -> dict:
    try:
        return access_store.create_code(
            code=payload.code,
            client_name=payload.client_name,
            plan=payload.plan,
            max_pdfs=payload.max_pdfs,
            expires_at=payload.expires_at,
            allowed_buyer_gstins=payload.allowed_buyer_gstins,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/admin/codes/{code}", dependencies=[Depends(require_admin)])
async def admin_update_code(code: str, payload: UpdateAccessCodeRequest) -> dict:
    updated = access_store.update_code(
        code,
        new_status=payload.status,
        client_name=payload.client_name,
        max_pdfs=payload.max_pdfs,
        expires_at=payload.expires_at,
        allowed_buyer_gstins=payload.allowed_buyer_gstins,
        reset_usage=payload.reset_usage,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Access code not found.")
    return updated


@app.delete("/api/admin/codes/{code}", dependencies=[Depends(require_admin)])
async def admin_delete_code(code: str) -> dict[str, bool]:
    deleted = access_store.delete_code(code)
    if not deleted:
        raise HTTPException(status_code=404, detail="Access code not found.")
    return {"deleted": True}
