from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile, status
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
    QuotaStatusResponse,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}
MAX_FREE_PDFS = 10


class DemoQuotaTracker:
    """
    In-memory quota tracker for the 10-PDF Freemium Demo MicroSaaS.
    Tracks processed document counts per client IP or session key.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._counts: dict[str, int] = {}
        self._documents: dict[str, list[ExtractedDocument]] = {}

    def _get_client_key(self, request: Request) -> str:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            ip = forwarded.split(",")[0].strip()
        else:
            ip = request.client.host if request.client else "127.0.0.1"
        return f"ip:{ip}"

    def get_quota_info(self, request: Request) -> tuple[str, int, int, bool]:
        key = self._get_client_key(request)
        with self._lock:
            count = self._counts.get(key, 0)
        remaining = max(0, MAX_FREE_PDFS - count)
        exceeded = count >= MAX_FREE_PDFS
        return key, count, remaining, exceeded

    def record_usage(self, request: Request, num_files: int) -> tuple[int, int, bool]:
        key = self._get_client_key(request)
        with self._lock:
            current = self._counts.get(key, 0)
            if current >= MAX_FREE_PDFS:
                return current, 0, True
            allowed = min(num_files, MAX_FREE_PDFS - current)
            new_count = current + allowed
            self._counts[key] = new_count
            remaining = max(0, MAX_FREE_PDFS - new_count)
            exceeded = new_count >= MAX_FREE_PDFS
            return new_count, remaining, exceeded

    def store_docs(self, request: Request, docs: list[ExtractedDocument]) -> None:
        key = self._get_client_key(request)
        with self._lock:
            existing = self._documents.get(key, [])
            self._documents[key] = existing + docs

    def get_docs(self, request: Request) -> list[ExtractedDocument]:
        key = self._get_client_key(request)
        with self._lock:
            return list(self._documents.get(key, []))

    def reset(self, request: Request) -> None:
        key = self._get_client_key(request)
        with self._lock:
            self._counts.pop(key, None)
            self._documents.pop(key, None)


quota_tracker = DemoQuotaTracker()

app = FastAPI(
    title="India GST Invoice & Tally Extractor — 10-PDF Demo",
    description="Freemium Demo MicroSaaS app with a strict 10-PDF evaluation quota per client.",
    version="1.0-demo",
)

app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=["*"])
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def serve_demo_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "demo.html")


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "India GST Extractor 10-PDF Demo",
        "mode": "freemium-demo-10-limit",
    }


@app.get("/api/quota", response_model=QuotaStatusResponse)
async def get_quota_status(request: Request) -> QuotaStatusResponse:
    key, count, remaining, exceeded = quota_tracker.get_quota_info(request)
    sales_email = os.getenv("CONTACT_SALES_EMAIL", "sales@yourcafirm.in")
    return QuotaStatusResponse(
        client_ip_or_session=key,
        pdfs_processed=count,
        pdfs_remaining=remaining,
        quota_limit=MAX_FREE_PDFS,
        quota_exceeded=exceeded,
        contact_sales_url=f"mailto:{sales_email}?subject=Upgrade%20MicroSaaS%20GST%20Extractor%20Pro",
    )


@app.post("/api/extract", response_model=BatchExtractionResponse)
async def extract_documents_demo(
    request: Request,
    response: Response,
    files: list[UploadFile] = File(...),
) -> BatchExtractionResponse:
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    key, current_count, remaining_allowance, exceeded = quota_tracker.get_quota_info(request)
    if exceeded:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Demo Quota Reached! You have processed {current_count}/{MAX_FREE_PDFS} free PDFs. Please upgrade to the Pro version for unlimited extractions.",
        )

    # Allow processing only up to remaining allowance
    files_to_process = files[:remaining_allowance]
    rejected_count = len(files) - len(files_to_process)

    in_memory_files: list[tuple[str, bytes]] = []
    for upload in files_to_process:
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
    new_count, new_remaining, now_exceeded = quota_tracker.record_usage(request, len(in_memory_files))
    quota_tracker.store_docs(request, batch.documents)

    batch.pdfs_processed = new_count
    batch.pdfs_remaining = new_remaining
    batch.quota_limit = MAX_FREE_PDFS
    batch.quota_exceeded = now_exceeded

    # Set cookie for session persistence if not already set
    if "demo_client_id" not in request.cookies:
        response.set_cookie(
            key="demo_client_id",
            value=f"client_{int(time.time()*1000)}",
            max_age=86400 * 30,
            httponly=True,
            samesite="lax",
        )

    return batch


@app.post("/api/demo", response_model=BatchExtractionResponse)
async def load_demo_samples(
    request: Request,
    response: Response,
) -> BatchExtractionResponse:
    """Load sample PDFs into the 10-PDF demo quota."""
    key, current_count, remaining_allowance, exceeded = quota_tracker.get_quota_info(request)
    if exceeded:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Demo Quota Reached! You have processed {current_count}/{MAX_FREE_PDFS} free PDFs. Upgrade to Pro for unlimited extractions.",
        )

    demo_pdfs = get_demo_pdfs()[:remaining_allowance]
    batch = extract_batch(demo_pdfs)
    new_count, new_remaining, now_exceeded = quota_tracker.record_usage(request, len(demo_pdfs))
    quota_tracker.store_docs(request, batch.documents)

    batch.pdfs_processed = new_count
    batch.pdfs_remaining = new_remaining
    batch.quota_limit = MAX_FREE_PDFS
    batch.quota_exceeded = now_exceeded

    if "demo_client_id" not in request.cookies:
        response.set_cookie(
            key="demo_client_id",
            value=f"client_{int(time.time()*1000)}",
            max_age=86400 * 30,
            httponly=True,
            samesite="lax",
        )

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
    """Re-run validation checks without consuming additional quota."""
    return reconcile_and_score(doc)


@app.post("/api/export/csv")
async def export_csv_endpoint(payload: ExportRequest) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    csv_bytes = export_to_csv(payload.documents, include_line_items=payload.include_line_items)
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="india_gst_demo_export.csv"'},
    )


@app.post("/api/export/xlsx")
async def export_xlsx_endpoint(payload: ExportRequest) -> Response:
    if not payload.documents:
        raise HTTPException(status_code=400, detail="No documents to export.")
    xlsx_bytes = export_to_xlsx(payload.documents)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="india_gst_demo_export.xlsx"'},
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
        headers={"Content-Disposition": 'attachment; filename="tally_demo_purchase_vouchers.xml"'},
    )
