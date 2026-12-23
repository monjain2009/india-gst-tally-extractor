from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from app.models import ExtractedDocument

SESSION_COOKIE_NAME = "gst_session_token"
DEFAULT_TTL_MINUTES = max(1, int(os.getenv("SESSION_TTL_MINUTES", "15")))
PBKDF2_ITERATIONS = 200_000


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256 and a random salt."""
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a password against stored salt:hash."""
    try:
        salt_hex, hash_hex = stored_hash.split(":", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return hmac.compare_digest(actual, expected)


@dataclass
class UserRecord:
    email: str
    client_name: str
    password_hash: str
    role: str = "client"


@dataclass
class ZohoCredentials:
    org_id: str = ""
    api_domain: str = "in"  # "in", "com", "eu"
    access_token: str = ""
    refresh_token: str = ""
    client_id: str = ""
    client_secret: str = ""
    default_account_id: str = ""
    intra_tax_id: str = ""
    inter_tax_id: str = ""

    def is_live_configured(self) -> bool:
        has_org = bool(self.org_id.strip())
        has_token = bool(self.access_token.strip())
        has_refresh = bool(
            self.refresh_token.strip() and self.client_id.strip() and self.client_secret.strip()
        )
        return has_org and (has_token or has_refresh)

    def wipe(self) -> None:
        self.org_id = ""
        self.access_token = ""
        self.refresh_token = ""
        self.client_id = ""
        self.client_secret = ""
        self.default_account_id = ""
        self.intra_tax_id = ""
        self.inter_tax_id = ""


@dataclass
class ClientSession:
    token: str
    email: str
    client_name: str
    created_at: float
    expires_at: float
    ttl_minutes: int
    auto_delete_on_export: bool = False
    documents: dict[str, ExtractedDocument] = field(default_factory=dict)
    zoho: ZohoCredentials = field(default_factory=ZohoCredentials)

    def seconds_remaining(self) -> int:
        return max(0, int(self.expires_at - time.time()))

    def wipe_documents(self) -> int:
        """Remove all extracted invoice payloads from RAM for this session."""
        count = len(self.documents)
        self.documents.clear()
        return count

    def wipe_all(self) -> int:
        """Remove both documents and transient Zoho credentials from RAM."""
        count = self.wipe_documents()
        self.zoho.wipe()
        return count

    def extend_ttl(self, ttl_minutes: int | None = None) -> None:
        if ttl_minutes is not None:
            self.ttl_minutes = max(1, min(240, int(ttl_minutes)))
        self.expires_at = time.time() + (self.ttl_minutes * 60)


class InMemorySecurityStore:
    """
    Zero-retention in-memory user & session store.
    All extracted invoice payloads and transient API tokens live strictly in RAM
    and are automatically purged when a session expires or logs out.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, UserRecord] = {}
        self._sessions: dict[str, ClientSession] = {}
        self.total_auto_deleted_docs: int = 0
        self.seed_default_user()

    def seed_default_user(self) -> None:
        demo_email = os.getenv("DEMO_CLIENT_EMAIL", "demo@ca-firm.local").strip().lower()
        demo_password = os.getenv("DEMO_CLIENT_PASSWORD", "IndiaGST@2026")
        demo_name = os.getenv("DEMO_CLIENT_NAME", "Demo CA Firm (Local)")
        with self._lock:
            if demo_email not in self._users:
                self._users[demo_email] = UserRecord(
                    email=demo_email,
                    client_name=demo_name,
                    password_hash=hash_password(demo_password),
                    role="client",
                )

    def register_user(self, email: str, password: str, client_name: str) -> UserRecord:
        norm_email = email.strip().lower()
        if not norm_email or "@" not in norm_email:
            raise ValueError("Please enter a valid email address.")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters.")
        clean_name = client_name.strip() or norm_email.split("@", 1)[0]
        with self._lock:
            if norm_email in self._users:
                raise ValueError("An account with this email already exists.")
            user = UserRecord(
                email=norm_email,
                client_name=clean_name,
                password_hash=hash_password(password),
                role="client",
            )
            self._users[norm_email] = user
            return user

    def authenticate(self, email: str, password: str) -> UserRecord | None:
        norm_email = email.strip().lower()
        with self._lock:
            user = self._users.get(norm_email)
        if user is None:
            return None
        if not verify_password(password, user.password_hash):
            return None
        return user

    def create_session(self, user: UserRecord, ttl_minutes: int | None = None) -> ClientSession:
        self.purge_expired_sessions()
        ttl = max(1, min(240, int(ttl_minutes or DEFAULT_TTL_MINUTES)))
        now = time.time()
        token = secrets.token_urlsafe(32)

        # Pre-seed Zoho creds from env vars if configured on host
        zoho_creds = ZohoCredentials(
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

        session = ClientSession(
            token=token,
            email=user.email,
            client_name=user.client_name,
            created_at=now,
            expires_at=now + (ttl * 60),
            ttl_minutes=ttl,
            zoho=zoho_creds,
        )
        with self._lock:
            self._sessions[token] = session
        return session

    def get_session(self, token: str | None) -> ClientSession | None:
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if time.time() >= session.expires_at:
                wiped = session.wipe_all()
                self.total_auto_deleted_docs += wiped
                del self._sessions[token]
                return None
            return session

    def destroy_session(self, token: str | None) -> int:
        if not token:
            return 0
        with self._lock:
            session = self._sessions.pop(token, None)
            if session is None:
                return 0
            wiped = session.wipe_all()
            self.total_auto_deleted_docs += wiped
            return wiped

    def purge_expired_sessions(self) -> tuple[int, int]:
        """Delete all expired sessions and wipe their documents/tokens from RAM."""
        now = time.time()
        expired_sessions = 0
        wiped_docs = 0
        with self._lock:
            expired_tokens = [tok for tok, sess in self._sessions.items() if now >= sess.expires_at]
            for tok in expired_tokens:
                sess = self._sessions.pop(tok, None)
                if sess is not None:
                    wiped_docs += sess.wipe_all()
                    expired_sessions += 1
            self.total_auto_deleted_docs += wiped_docs
        return expired_sessions, wiped_docs

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_sessions": len(self._sessions),
                "total_auto_deleted_docs": self.total_auto_deleted_docs,
            }


security_store = InMemorySecurityStore()


def extract_token_from_request(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token.strip()
    return None


async def require_auth(request: Request) -> ClientSession:
    token = extract_token_from_request(request)
    session = security_store.get_session(token)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required or session auto-deleted due to inactivity. Please log in again.",
        )
    return session


async def auto_delete_sweeper_loop(interval_seconds: int = 15) -> None:
    """Background asyncio task that purges expired client sessions from RAM."""
    while True:
        await asyncio.sleep(interval_seconds)
        security_store.purge_expired_sessions()
