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
                    last_used_at TEXT
                )
                """
            )
            self._conn.commit()

    def seed_from_env(self) -> None:
        raw = os.getenv("APP_PASSCODE", "DEMO123")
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
    ) -> dict:
        clean_code = (code or "").strip().upper()
        if not clean_code:
            prefix = "DEMO" if plan == "demo" else "PRO"
            clean_code = f"{prefix}-{secrets.token_hex(3).upper()}"
        if plan == "demo" and max_pdfs is None:
            max_pdfs = 10
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM access_codes WHERE code = ?", (clean_code,)
            ).fetchone()
            if existing:
                raise ValueError(f"Access code '{clean_code}' already exists.")
            self._conn.execute(
                """
                INSERT INTO access_codes (code, client_name, plan, status, max_pdfs, pdfs_used, expires_at, created_at)
                VALUES (?, ?, ?, 'active', ?, 0, ?, ?)
                """,
                (clean_code, client_name.strip(), plan, max_pdfs, expires_at, now),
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
            self._conn.execute(
                """
                UPDATE access_codes
                SET status = ?, expires_at = ?, max_pdfs = ?, client_name = ?
                WHERE code = ?
                """,
                (updated_status, updated_exp, updated_max, updated_name, clean),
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
            return record

    def validate_and_consume(self, raw_code: str, num_files: int) -> dict:
        """
        Validate an access code and atomically record PDF usage.
        - Demo codes: allow 1 to 10 PDFs in a single onboarding run, then mark 'used' permanently.
        - Paid codes: allow unlimited PDFs (or up to max_pdfs if set) while active & unexpired.
        """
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
                new_used = pdfs_used + num_files
                new_status = "used" if new_used >= limit else "active"
            else:
                if max_pdfs is not None and (pdfs_used + num_files) > max_pdfs:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"Plan quota of {max_pdfs} PDFs reached. Please upgrade your plan.",
                    )
                new_used = pdfs_used + num_files
                new_status = "active"

            now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                """
                UPDATE access_codes
                SET pdfs_used = ?, status = ?, last_used_at = ?
                WHERE code = ?
                """,
                (new_used, new_status, now, clean),
            )
            self._conn.commit()
            return self.get_code(clean)  # type: ignore[return-value]


access_store = AccessCodeStore()
