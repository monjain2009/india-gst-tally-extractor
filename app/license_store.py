from __future__ import annotations

import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, status

PlanType = Literal["demo", "paid"]
CodeStatus = Literal["active", "used", "revoked"]


class AccessCodeStore:
    """
    Lightweight SQLite-backed Access Code & License Key store.
    Stores ONLY access codes and usage counters — invoice PDFs are never persisted.
    """

    def __init__(self, db_path: str | None = None) -> None:
        self._lock = threading.RLock()
        resolved = db_path or os.getenv("ACCESS_DB_PATH", "access_codes.db")
        self.db_path = resolved
        if resolved != ":memory:":
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(resolved, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self.seed_from_env()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS access_codes (
                    code TEXT PRIMARY KEY,
                    client_name TEXT NOT NULL DEFAULT '',
                    plan TEXT NOT NULL CHECK(plan IN ('demo', 'paid')),
                    status TEXT NOT NULL CHECK(status IN ('active', 'used', 'revoked')),
                    max_pdfs INTEGER,
                    pdfs_used INTEGER NOT NULL DEFAULT 0,
                    expires_at TEXT,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT,
                    allowed_buyer_gstins TEXT NOT NULL DEFAULT '',
                    usage_period TEXT NOT NULL DEFAULT ''
                )
                """
            )
            # In-place migration for existing SQLite databases
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(access_codes)").fetchall()
            }
            if "allowed_buyer_gstins" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE access_codes ADD COLUMN allowed_buyer_gstins TEXT NOT NULL DEFAULT ''"
                )
            if "usage_period" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE access_codes ADD COLUMN usage_period TEXT NOT NULL DEFAULT ''"
                )
            self._conn.commit()

    @staticmethod
    def _normalize_gstin_list(raw: str | None) -> str:
        if not raw:
            return ""
        items = []
        for part in raw.split(","):
            cleaned = part.strip().upper()
            if cleaned and cleaned not in items:
                items.append(cleaned)
        return ",".join(items)

    @staticmethod
    def _current_period() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def _maybe_reset_monthly_usage(self, record: dict) -> dict:
        """Auto-reset monthly pdfs_used counter for paid codes when a new UTC month begins."""
        if record["plan"] != "paid":
            return record
        current = self._current_period()
        if record.get("usage_period") != current:
            self._conn.execute(
                "UPDATE access_codes SET pdfs_used = 0, usage_period = ? WHERE code = ?",
                (current, record["code"]),
            )
            self._conn.commit()
            return self.get_code(record["code"]) or record
        return record

    def seed_from_env(self) -> None:
        raw = os.getenv("APP_PASSCODE", "")
        if not raw.strip():
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            for item in raw.split(","):
                code = item.strip().upper()
                if not code:
                    continue
                exists = self._conn.execute(
                    "SELECT 1 FROM access_codes WHERE code = ?", (code,)
                ).fetchone()
                if not exists:
                    plan: PlanType = "demo" if code.startswith("DEMO") else "paid"
                    max_pdfs = 10 if plan == "demo" else None
                    self._conn.execute(
                        """
                        INSERT INTO access_codes (code, client_name, plan, status, max_pdfs, pdfs_used, created_at)
                        VALUES (?, ?, ?, 'active', ?, 0, ?)
                        """,
                        (code, "Seeded Default" if plan == "demo" else "Env Client", plan, max_pdfs, now),
                    )
            self._conn.commit()

    def create_code(
        self,
        *,
        code: str | None = None,
        client_name: str = "",
        plan: PlanType = "demo",
        max_pdfs: int | None = None,
        expires_at: str | None = None,
        allowed_buyer_gstins: str = "",
    ) -> dict:
        clean_code = (code or "").strip().upper()
        if not clean_code:
            prefix = "DEMO" if plan == "demo" else "PRO"
            clean_code = f"{prefix}-{secrets.token_hex(3).upper()}"
        if plan == "demo" and max_pdfs is None:
            max_pdfs = 10
        norm_gstins = self._normalize_gstin_list(allowed_buyer_gstins)
        period = self._current_period() if plan == "paid" else ""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM access_codes WHERE code = ?", (clean_code,)
            ).fetchone()
            if existing:
                raise ValueError(f"Access code '{clean_code}' already exists.")
            self._conn.execute(
                """
                INSERT INTO access_codes (
                    code, client_name, plan, status, max_pdfs, pdfs_used,
                    expires_at, created_at, allowed_buyer_gstins, usage_period
                )
                VALUES (?, ?, ?, 'active', ?, 0, ?, ?, ?, ?)
                """,
                (clean_code, client_name.strip(), plan, max_pdfs, expires_at, now, norm_gstins, period),
            )
            self._conn.commit()
            return self.get_code(clean_code)  # type: ignore[return-value]

    def get_code(self, code: str) -> dict | None:
        clean = code.strip().upper()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM access_codes WHERE code = ?", (clean,)
            ).fetchone()
            return dict(row) if row else None

    def list_codes(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM access_codes ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def update_code(
        self,
        code: str,
        *,
        new_status: CodeStatus | None = None,
        expires_at: str | None = None,
        max_pdfs: int | None = None,
        client_name: str | None = None,
        allowed_buyer_gstins: str | None = None,
        reset_usage: bool = False,
    ) -> dict | None:
        clean = code.strip().upper()
        with self._lock:
            row = self.get_code(clean)
            if not row:
                return None
            updated_status = new_status or row["status"]
            updated_exp = expires_at if expires_at is not None else row["expires_at"]
            updated_max = max_pdfs if max_pdfs is not None else row["max_pdfs"]
            updated_name = client_name.strip() if client_name is not None else row["client_name"]
            updated_gstins = (
                self._normalize_gstin_list(allowed_buyer_gstins)
                if allowed_buyer_gstins is not None
                else row.get("allowed_buyer_gstins", "")
            )
            updated_used = 0 if reset_usage else int(row["pdfs_used"])
            updated_period = (
                self._current_period()
                if (reset_usage and row["plan"] == "paid")
                else row.get("usage_period", "")
            )
            self._conn.execute(
                """
                UPDATE access_codes
                SET status = ?, expires_at = ?, max_pdfs = ?, client_name = ?,
                    allowed_buyer_gstins = ?, pdfs_used = ?, usage_period = ?
                WHERE code = ?
                """,
                (
                    updated_status,
                    updated_exp,
                    updated_max,
                    updated_name,
                    updated_gstins,
                    updated_used,
                    updated_period,
                    clean,
                ),
            )
            self._conn.commit()
            return self.get_code(clean)

    def delete_code(self, code: str) -> bool:
        clean = code.strip().upper()
        with self._lock:
            cur = self._conn.execute("DELETE FROM access_codes WHERE code = ?", (clean,))
            self._conn.commit()
            return cur.rowcount > 0

    def validate_only(self, raw_code: str) -> dict:
        """Check that a code exists, is active, and is not expired without consuming PDF quota."""
        clean = (raw_code or "").strip().upper()
        if not clean:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid access code. Please contact us.",
            )
        with self._lock:
            record = self.get_code(clean)
            if not record:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid access code. Please contact us.",
                )
            if record["status"] == "revoked":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access code has been revoked. Please renew your plan or contact us.",
                )
            if record["status"] == "used":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This one-time demo access code has already been used. Upgrade to a paid plan to continue.",
                )
            if record["expires_at"]:
                today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if today_iso > record["expires_at"]:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"Access code expired on {record['expires_at']}. Please renew your subscription.",
                    )
            return self._maybe_reset_monthly_usage(record)

    def check_quota_available(self, raw_code: str, num_files: int) -> dict:
        """Check validity and remaining quota without deducting yet (used before extraction)."""
        record = self.validate_only(raw_code)
        plan = record["plan"]
        max_pdfs = record["max_pdfs"]
        pdfs_used = int(record["pdfs_used"])

        if plan == "demo":
            limit = max_pdfs or 10
            remaining = limit - pdfs_used
            if num_files < 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Please attach at least 1 PDF.",
                )
            if num_files > remaining:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Demo limit is {limit} PDFs total ({remaining} remaining). Upgrade for higher batch limits.",
                )
        else:
            if max_pdfs is not None and (pdfs_used + num_files) > max_pdfs:
                remaining = max(0, max_pdfs - pdfs_used)
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Monthly plan quota of {max_pdfs} PDFs reached ({remaining} remaining for {record.get('usage_period') or self._current_period()}). Please upgrade or renew your plan.",
                )
        return record

    def validate_buyer_gstins(self, record: dict, buyer_gstins: list[str]) -> None:
        """Enforce Buyer GSTIN lock when allowed_buyer_gstins is configured on the code."""
        allowed_raw = (record.get("allowed_buyer_gstins") or "").strip()
        if not allowed_raw:
            return
        allowed = {g.strip().upper() for g in allowed_raw.split(",") if g.strip()}
        if not allowed:
            return
        for gstin in buyer_gstins:
            cleaned = (gstin or "").strip().upper()
            if cleaned and cleaned not in allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        f"This access code is locked to Buyer GSTIN(s): {', '.join(sorted(allowed))}. "
                        f"Invoice belongs to '{cleaned}'. Contact us to add this GSTIN or purchase a separate license."
                    ),
                )

    def validate_and_consume(self, raw_code: str, num_files: int) -> dict:
        """
        Validate an access code and atomically record PDF usage.
        - Demo codes: allow 1 to 10 PDFs total, then mark 'used' permanently.
        - Paid codes: enforce optional monthly max_pdfs while active & unexpired.
        """
        clean = (raw_code or "").strip().upper()
        with self._lock:
            record = self.check_quota_available(clean, num_files)
            plan = record["plan"]
            max_pdfs = record["max_pdfs"]
            pdfs_used = int(record["pdfs_used"])

            if plan == "demo":
                limit = max_pdfs or 10
                new_used = pdfs_used + num_files
                new_status = "used" if new_used >= limit else "active"
                period = ""
            else:
                new_used = pdfs_used + num_files
                new_status = "active"
                period = record.get("usage_period") or self._current_period()

            now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                """
                UPDATE access_codes
                SET pdfs_used = ?, status = ?, last_used_at = ?, usage_period = ?
                WHERE code = ?
                """,
                (new_used, new_status, now, period, clean),
            )
            self._conn.commit()
            return self.get_code(clean)  # type: ignore[return-value]


access_store = AccessCodeStore()
