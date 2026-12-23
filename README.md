# India GST Invoice & Tally Extractor

A production-ready, privacy-first local web application for Indian CA firms and SMEs to automate B2B GST invoice parsing, GSTIN & tax-split validation, and one-click **TallyPrime XML**, **Excel (.xlsx)**, and **CSV** exports.

Built with **Python (FastAPI)** and a clean **Tailwind CSS** single-page UI, running 100% locally in RAM with **zero data retention**.

---

## Key Features

- **Drag-and-Drop Batch Upload:** Accepts Indian B2B supplier PDFs, purchase bills, and scanned bill images (`.pdf`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.tiff`, `.bmp`).
- **Structured Editable Extraction Table:**
  - Supplier Name & 15-digit GSTIN
  - Buyer Name & GSTIN
  - Invoice Number & Invoice Date (normalized `YYYY-MM-DD`)
  - Place of Supply (2-digit State Code & State Name)
  - Taxable Value, CGST/SGST/IGST Rates & Amounts, Total Invoice Value (INR)
  - e-Invoice fields (`IRN` 64-char hash, `Ack No.`)
  - Expandable Line Items (`Description`, `HSN/SAC Code`, `Qty`, `Unit Price`, `Taxable Value`)
- **Built-in GST Compliance & Math Checks (Red / Amber Flags):**
  - **GSTIN Format Check:** Validates 15-character alphanumeric GSTIN structure & Indian state code prefix.
  - **Math Reconciliation:** Verifies `Taxable Value + CGST + SGST + IGST == Total Invoice Value` (with ₹1.00 rounding tolerance).
  - **Intra-State vs. Inter-State Tax Logic:** Checks Supplier State Code vs. Place of Supply (`CGST + SGST` for Intra-State, `IGST` for Inter-State).
- **1-Click "Demo Sample":** Loads realistic Maharashtra (Intra-State CGST+SGST with IRN) and Gujarat (Inter-State IGST) B2B GST invoices without uploading a file.
- **One-Click Exports:**
  - **Excel (.xlsx):** Formatted `GST_Purchase_Register`, `Line_Items_HSN`, and `HSN_Summary` sheets for TallyPrime / Zoho Books / GSTR-2B reconciliation.
  - **CSV:** UTF-8 with BOM for clean import into Zoho Books or Excel.
  - **TallyPrime XML:** Purchase Voucher XML (`<ENVELOPE>...</ENVELOPE>`) with Party Ledger, `GST Purchases`, `Input CGST`, `Input SGST`, `Input IGST`, and `Round Off` ledgers.
- **Privacy-First / Zero Data Retention:** 100% in-memory RAM processing with zero disk storage and zero external cloud/LLM API calls.
- **Client Login & Auto-Delete Security:**
  - Salted `PBKDF2-HMAC-SHA256` authentication with HttpOnly session cookies and isolated per-client RAM workspaces.
  - Configurable auto-delete session timer (`5 / 15 / 30 / 60` min) with a background sweeper that purges expired invoices and API tokens from RAM.
  - One-click **Wipe Now** button and optional **auto-delete after export / Zoho push** toggle.
- **Zoho Books API Push (India DC + Dry-Run):**
  - Builds Zoho Books India API v3 Vendor Bill payloads (`/bills`) with `gst_no`, `place_of_supply`, `hsn_or_sac`, tax mapping, and round-off adjustment.
  - Auto-matches or creates vendors by GSTIN (`/contacts`), supports OAuth access token or refresh token, and stores credentials strictly in session RAM.
  - Includes a safe **Preview / Dry-Run** mode requiring zero external credentials or network calls.

---

## Quick Setup & Local Launch

### 1. Activate the virtual environment
```powershell
.\.venv\Scripts\Activate.ps1
```
*(If creating fresh: `python -m venv .venv` then `.\.venv\Scripts\Activate.ps1` and `pip install -r requirements.txt`)*

### 2. Run the local web app
```powershell
uvicorn app.main:app --reload --port 8000
```
Open your browser at **http://127.0.0.1:8000**.

### 3. Sign In & Test Immediately
- On the login screen, click **Fill Demo Login** (or use `demo@ca-firm.local` / `IndiaGST@2026`), or create a new client account.
  *(Override defaults via `DEMO_CLIENT_EMAIL`, `DEMO_CLIENT_PASSWORD`, `DEMO_CLIENT_NAME`, and `SESSION_TTL_MINUTES` env vars.)*
- Click **Demo Sample** in the top-right panel, **or** drag and drop `sample_india_gst_invoice.pdf` into the upload zone.
- Click **Push to Zoho Books** → **Preview / Dry-Run Payload** to inspect the exact `/bills` JSON without credentials, or enter your Zoho Books Org ID + OAuth Access Token (or set `ZOHO_ORG_ID`, `ZOHO_ACCESS_TOKEN` / `ZOHO_REFRESH_TOKEN`, `ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET`, `ZOHO_API_DOMAIN`, `ZOHO_DEFAULT_ACCOUNT_ID`, `ZOHO_INTRA_TAX_ID`, `ZOHO_INTER_TAX_ID`) to push live.

### 4. Importing XML into TallyPrime
1. Click **Export Tally XML** to download `tally_purchase_vouchers.xml`.
2. In **TallyPrime**, ensure ledgers `GST Purchases`, `Input CGST`, `Input SGST`, `Input IGST`, and `Round Off` (and the Supplier Party ledger) exist.
3. Go to **Gateway of Tally → Import Data → Vouchers** and select the downloaded XML file.

---

## Run Automated Tests
```powershell
pytest -v
```
