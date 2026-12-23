from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


DocumentType = Literal["Tax Invoice", "Purchase Bill", "Credit Note", "Scanned Bill"]
ValidationStatus = Literal["Verified", "Needs Review"]
SupplyType = Literal["Intra-State", "Inter-State", "Unknown"]
IssueSeverity = Literal["red", "amber"]


class LineItem(BaseModel):
    description: str = Field(default="", description="Item or service description")
    hsn_sac: str = Field(default="", description="HSN or SAC code (4-8 digits)")
    qty: float = Field(default=1.0, ge=0.0, description="Quantity")
    unit_price: float = Field(default=0.0, ge=0.0, description="Unit rate (INR)")
    taxable_value: float = Field(default=0.0, ge=0.0, description="Line taxable value (INR)")


class ValidationIssue(BaseModel):
    field: str
    severity: IssueSeverity
    message: str


class AgentTraceStep(BaseModel):
    agent: str
    status: Literal["completed", "warning", "error"]
    detail: str


class ExtractedDocument(BaseModel):
    id: str
    source_filename: str
    file_hash: str = ""
    document_type: DocumentType = "Tax Invoice"
    supplier_name: str = ""
    supplier_gstin: str = ""
    supplier_gstin_valid: bool = False
    buyer_name: str = ""
    buyer_gstin: str = ""
    buyer_gstin_valid: bool = False
    invoice_number: str = ""
    invoice_date: str = ""
    place_of_supply_code: str = ""
    place_of_supply_state: str = ""
    currency: Literal["INR"] = "INR"
    taxable_value: float = 0.0
    cgst_rate: float = 0.0
    cgst_amount: float = 0.0
    sgst_rate: float = 0.0
    sgst_amount: float = 0.0
    igst_rate: float = 0.0
    igst_amount: float = 0.0
    total_amount: float = 0.0
    irn: str = ""
    ack_no: str = ""
    ack_date: str = ""
    supply_type: SupplyType = "Unknown"
    math_valid: bool = False
    tax_logic_valid: bool = False
    line_items: list[LineItem] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    validation_status: ValidationStatus = "Needs Review"
    validation_notes: list[str] = Field(default_factory=list)
    validation_issues: list[ValidationIssue] = Field(default_factory=list)
    agent_trace: list[AgentTraceStep] = Field(default_factory=list)


class BatchExtractionResponse(BaseModel):
    documents: list[ExtractedDocument]
    processing_ms: int
    privacy_mode: str = "zero-retention-local"
    pdfs_processed: int = 0
    pdfs_remaining: int = 10
    quota_limit: int = 10
    quota_exceeded: bool = False


class QuotaStatusResponse(BaseModel):
    client_ip_or_session: str
    pdfs_processed: int
    pdfs_remaining: int
    quota_limit: int = 10
    quota_exceeded: bool
    contact_sales_url: str = "mailto:sales@yourcafirm.in?subject=MicroSaaS%20GST%20Extractor%20Upgrade"



class ExportRequest(BaseModel):
    documents: list[ExtractedDocument]
    include_line_items: bool = True
    tally_purchase_ledger: str = "GST Purchases"
    auto_delete_after_export: bool | None = None


class LoginRequest(BaseModel):
    email: str
    password: str
    ttl_minutes: int | None = None


class RegisterRequest(BaseModel):
    email: str
    password: str
    client_name: str = ""
    ttl_minutes: int | None = None


class SessionSettingsRequest(BaseModel):
    ttl_minutes: int | None = None
    auto_delete_on_export: bool | None = None


class SessionStatusResponse(BaseModel):
    email: str
    client_name: str
    doc_count: int
    ttl_minutes: int
    expires_at: float
    seconds_remaining: int
    auto_delete_on_export: bool
    zoho_configured: bool
    zoho_api_domain: str = "in"
    zoho_org_id_masked: str = ""
    privacy_mode: str = "zero-retention-local"


class ZohoConfigRequest(BaseModel):
    org_id: str = ""
    api_domain: Literal["in", "com", "eu"] = "in"
    access_token: str = ""
    refresh_token: str = ""
    client_id: str = ""
    client_secret: str = ""
    default_account_id: str = ""
    intra_tax_id: str = ""
    inter_tax_id: str = ""


class ZohoPushRequest(BaseModel):
    documents: list[ExtractedDocument]
    dry_run: bool = False
    auto_delete_after_push: bool | None = None


class ZohoPushResult(BaseModel):
    doc_id: str
    invoice_number: str
    supplier_name: str
    status: Literal["pushed", "dry_run", "failed"]
    message: str
    zoho_bill_id: str = ""
    zoho_vendor_id: str = ""
    payload_preview: dict = Field(default_factory=dict)


class ZohoPushResponse(BaseModel):
    results: list[ZohoPushResult]
    pushed_count: int
    dry_run_count: int
    failed_count: int
    wiped_from_ram: bool = False

