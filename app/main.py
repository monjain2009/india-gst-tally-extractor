from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.demo_data import (
    build_gujarat_inter_gst_pdf,
    build_maharashtra_intra_gst_pdf,
    get_demo_pdfs,
)
from app.exporter import export_to_csv, export_to_tally_xml, export_to_xlsx
from app.extractor import extract_batch, reconcile_and_score
from app.models import (
    BatchExtractionResponse,
    ExportRequest,
    ExtractedDocument,
    LoginRequest,
    RegisterRequest,
    SessionSettingsRequest,
    SessionStatusResponse,
    ZohoConfigRequest,
    ZohoPushRequest,
    ZohoPushResponse,
)
from app.security import (
    SESSION_COOKIE_NAME,
    ClientSession,
    auto_delete_sweeper_loop,
    require_auth,
    security_store,
)
from app.zoho_books import push_documents_to_zoho

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    sweeper_task = asyncio.create_task(auto_delete_sweeper_loop(interval_seconds=15))
    try:
        yield
    finally:
        sweeper_task.cancel()
        try:
            await sweeper_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="India GST Invoice & Tally Extractor",
    description="Privacy-first, zero-retention local extraction pipeline for Indian B2B GST invoices with client login, auto-delete security, TallyPrime XML, and Zoho Books API push.",
    version="1.1.0",
    lifespan=lifespan,
)

# Trust proxy headers when deployed behind Nginx / Caddy / Cloudflare
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=["*"])

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _mask_org_id(org_id: str) -> str:
    clean = org_id.strip()
    if len(clean) <= 4:
        return "****" if clean else ""
    return "*" * (len(clean) - 4) + clean[-4:]


def _session_status(session: ClientSession) -> SessionStatusResponse:
    return SessionStatusResponse(
        email=session.email,
        client_name=session.client_name,
        doc_count=len(session.documents),
        ttl_minutes=session.ttl_minutes,
        expires_at=session.expires_at,
        seconds_remaining=session.seconds_remaining(),
        auto_delete_on_export=session.auto_delete_on_export,
        zoho_configured=session.zoho.is_live_configured(),
        zoho_api_domain=session.zoho.api_domain,
        zoho_org_id_masked=_mask_org_id(session.zoho.org_id),
        privacy_mode="zero-retention-local",
    )


def _set_session_cookie(response: Response, session: ClientSession) -> None:
    is_secure = os.getenv("SECURE_COOKIE", "false").lower() in ("true", "1", "yes")
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session.token,
        max_age=session.ttl_minutes * 60,
        httponly=True,
        samesite="lax",
        secure=is_secure,
    )


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health_check() -> dict[str, object]:
    stats = security_store.stats()
    return {
        "status": "ok",
        "service": "India GST Invoice & Tally Extractor",
        "privacy_mode": "zero-retention-local",
        "demo_login_email": os.getenv("DEMO_CLIENT_EMAIL", "demo@ca-firm.local"),
        "total_auto_deleted_docs": stats["total_auto_deleted_docs"],
    }


# ---------------------------------------------------------------------------
# Client Authentication & Auto-Delete Security Endpoints
# ---------------------------------------------------------------------------


@app.post("/api/auth/register", response_model=SessionStatusResponse, status_code=201)
async def register_client(payload: RegisterRequest, response: Response) -> SessionStatusResponse:
    try:
        user = security_store.register_user(payload.email, payload.password, payload.client_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session = security_store.create_session(user, ttl_minutes=payload.ttl_minutes)
    _set_session_cookie(response, session)
    return _session_status(session)


@app.post("/api/auth/login", response_model=SessionStatusResponse)
async def login_client(payload: LoginRequest, response: Response) -> SessionStatusResponse:
    user = security_store.authenticate(payload.email, payload.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    session = security_store.create_session(user, ttl_minutes=payload.ttl_minutes)
    _set_session_cookie(response, session)
    return _session_status(session)


@app.post("/api/auth/logout")
async def logout_client(
    response: Response,
    session: ClientSession = Depends(require_auth),
) -> dict[str, object]:
    wiped_docs = security_store.destroy_session(session.token)
    response.delete_cookie(key=SESSION_COOKIE_NAME)
    return {
        "status": "logged_out",
        "wiped_documents": wiped_docs,
        "message": f"Session terminated and {wiped_docs} document(s) wiped from RAM.",
    }


@app.get("/api/session/status", response_model=SessionStatusResponse)
async def get_session_status(session: ClientSession = Depends(require_auth)) -> SessionStatusResponse:
    return _session_status(session)


@app.get("/api/session/documents")
async def get_session_documents(session: ClientSession = Depends(require_auth)) -> dict[str, object]:
    return {
        "documents": [d.model_dump() for d in session.documents.values()],
        "seconds_remaining": session.seconds_remaining(),
    }


@app.post("/api/session/settings", response_model=SessionStatusResponse)
async def update_session_settings(
    payload: SessionSettingsRequest,
    response: Response,
    session: ClientSession = Depends(require_auth),
) -> SessionStatusResponse:
    if payload.ttl_minutes is not None:
        session.extend_ttl(payload.ttl_minutes)
        _set_session_cookie(response, session)
    if payload.auto_delete_on_export is not None:
        session.auto_delete_on_export = payload.auto_delete_on_export
    return _session_status(session)


@app.post("/api/session/wipe")
async def wipe_session_data(session: ClientSession = Depends(require_auth)) -> dict[str, object]:
    wiped = session.wipe_documents()
    security_store.total_auto_deleted_docs += wiped
    return {
        "status": "wiped",
        "wiped_documents": wiped,
        "message": f"Immediately wiped {wiped} document(s) from RAM.",
    }


# ---------------------------------------------------------------------------
# Extraction, Demo & Validation (Client-Isolated & Protected)
# ---------------------------------------------------------------------------


@app.post("/api/extract", response_model=BatchExtractionResponse)
async def extract_documents(
    files: list[UploadFile] = File(...),
    session: ClientSession = Depends(require_auth),
) -> BatchExtractionResponse:
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    in_memory_files: list[tuple[str, bytes]] = []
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
        in_memory_files.append((filename, content))

    batch = extract_batch(in_memory_files)
    for doc in batch.documents:
        session.documents[doc.id] = doc
    return batch


@app.post("/api/demo", response_model=BatchExtractionResponse)
async def load_demo_samples(
    session: ClientSession = Depends(require_auth),
) -> BatchExtractionResponse:
    """
    Generate realistic Maharashtra (Intra-State CGST+SGST) and Gujarat (Inter-State IGST)
    B2B GST invoice PDFs in-memory and pass them through the extraction & audit pipeline.
    """
    batch = extract_batch(get_demo_pdfs())
    session.wipe_documents()
    for doc in batch.documents:
        session.documents[doc.id] = doc
    return batch


@app.get("/api/demo-pdf/{sample_key}")
async def download_demo_pdf(
    sample_key: str,
    _session: ClientSession = Depends(require_auth),
) -> Response:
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
async def revalidate_document(
    doc: ExtractedDocument,
    session: ClientSession = Depends(require_auth),
) -> ExtractedDocument:
    """Re-run GSTIN format, math reconciliation, and Intra/Inter-state tax logic checks after manual edits."""
    updated = reconcile_and_score(doc)
    session.documents[updated.id] = updated
    return updated


# ---------------------------------------------------------------------------
# Exports (CSV / XLSX / TallyPrime XML)
# ---------------------------------------------------------------------------


def _maybe_wipe_after_export(session: ClientSession, override: bool | None) -> bool:
    should_wipe = session.auto_delete_on_export if override is None else override
    if should_wipe:
        wiped = session.wipe_documents()
        security_store.total_auto_deleted_docs += wiped
        return True
    return False


@app.post("/api/export/csv")
async def export_csv_endpoint(
    payload: ExportRequest,
    session: ClientSession = Depends(require_auth),
) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    csv_bytes = export_to_csv(payload.documents, include_line_items=payload.include_line_items)
    wiped = _maybe_wipe_after_export(session, payload.auto_delete_after_export)
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="india_gst_tally_export.csv"',
            "X-Auto-Deleted": "true" if wiped else "false",
        },
    )


@app.post("/api/export/xlsx")
async def export_xlsx_endpoint(
    payload: ExportRequest,
    session: ClientSession = Depends(require_auth),
) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    xlsx_bytes = export_to_xlsx(payload.documents)
    wiped = _maybe_wipe_after_export(session, payload.auto_delete_after_export)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="india_gst_tally_export.xlsx"',
            "X-Auto-Deleted": "true" if wiped else "false",
        },
    )


@app.post("/api/export/tally-xml")
async def export_tally_xml_endpoint(
    payload: ExportRequest,
    session: ClientSession = Depends(require_auth),
) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    xml_bytes = export_to_tally_xml(
        payload.documents,
        purchase_ledger=payload.tally_purchase_ledger or "GST Purchases",
    )
    wiped = _maybe_wipe_after_export(session, payload.auto_delete_after_export)
    return Response(
        content=xml_bytes,
        media_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="tally_purchase_vouchers.xml"',
            "X-Auto-Deleted": "true" if wiped else "false",
        },
    )


# ---------------------------------------------------------------------------
# Zoho Books API Push (India DC + Dry-Run Payload Preview)
# ---------------------------------------------------------------------------


@app.post("/api/zoho/config", response_model=SessionStatusResponse)
async def configure_zoho_books(
    payload: ZohoConfigRequest,
    session: ClientSession = Depends(require_auth),
) -> SessionStatusResponse:
    """
    Store Zoho Books API credentials strictly in the authenticated client's
    RAM session. Credentials are wiped automatically on expiry or logout.
    """
    if payload.org_id.strip():
        session.zoho.org_id = payload.org_id.strip()
    session.zoho.api_domain = payload.api_domain
    if payload.access_token.strip():
        session.zoho.access_token = payload.access_token.strip()
    if payload.refresh_token.strip():
        session.zoho.refresh_token = payload.refresh_token.strip()
    if payload.client_id.strip():
        session.zoho.client_id = payload.client_id.strip()
    if payload.client_secret.strip():
        session.zoho.client_secret = payload.client_secret.strip()
    session.zoho.default_account_id = payload.default_account_id.strip()
    session.zoho.intra_tax_id = payload.intra_tax_id.strip()
    session.zoho.inter_tax_id = payload.inter_tax_id.strip()
    return _session_status(session)


@app.post("/api/zoho/clear-config", response_model=SessionStatusResponse)
async def clear_zoho_config(
    session: ClientSession = Depends(require_auth),
) -> SessionStatusResponse:
    session.zoho.wipe()
    return _session_status(session)


@app.post("/api/zoho/push", response_model=ZohoPushResponse)
async def push_to_zoho_books(
    payload: ZohoPushRequest,
    session: ClientSession = Depends(require_auth),
) -> ZohoPushResponse:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents selected for Zoho Books push.")

    results = await push_documents_to_zoho(
        payload.documents,
        creds=session.zoho,
        dry_run=payload.dry_run,
    )
    pushed_count = sum(1 for r in results if r.status == "pushed")
    dry_run_count = sum(1 for r in results if r.status == "dry_run")
    failed_count = sum(1 for r in results if r.status == "failed")

    wiped_from_ram = False
    should_wipe = (
        session.auto_delete_on_export
        if payload.auto_delete_after_push is None
        else payload.auto_delete_after_push
    )
    if should_wipe and failed_count == 0 and (pushed_count > 0 or dry_run_count > 0):
        wiped = session.wipe_documents()
        security_store.total_auto_deleted_docs += wiped
        wiped_from_ram = True

    return ZohoPushResponse(
        results=results,
        pushed_count=pushed_count,
        dry_run_count=dry_run_count,
        failed_count=failed_count,
        wiped_from_ram=wiped_from_ram,
    )
