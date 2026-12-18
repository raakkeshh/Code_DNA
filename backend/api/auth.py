"""Argon2id password security, email validation, HttpOnly sessions, and CSRF verification."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException, Request, Response, status
from pymongo.errors import DuplicateKeyError, PyMongoError

from api.config import APIConfig
from api.database import MongoDatabaseManager

SESSION_COOKIE_NAME = "codedna_session"
CSRF_COOKIE_NAME = "codedna_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"

_PASSWORD_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
)
_DIGIT_OR_SYMBOL_RE = re.compile(r"[0-9!@#$%^&*()_\-+=\[\]{};:'\",.<>?/\\|`~]")
_LETTER_RE = re.compile(r"[A-Za-z]")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def normalize_and_validate_email(raw_email: str) -> str:
    """Validate and normalize email to canonical lowercase ASCII/Unicode form."""
    cleaned = (raw_email or "").strip().lower()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email address is required.",
        )
    try:
        info = validate_email(cleaned, check_deliverability=False)
        return info.normalized.lower()
    except EmailNotValidError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a valid email address.",
        ) from exc


def validate_password_strength(password: str) -> None:
    """Enforce minimum complexity for user passwords without leaking user input."""
    if not isinstance(password, str) or len(password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )
    if len(password) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be 128 characters or fewer.",
        )
    if not _LETTER_RE.search(password) or not _DIGIT_OR_SYMBOL_RE.search(password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must include at least one letter and one number or symbol.",
        )


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against an Argon2id hash in constant time."""
    try:
        return bool(_PASSWORD_HASHER.verify(stored_hash, password))
    except (VerifyMismatchError, InvalidHashError, Exception):
        return False


def hash_session_token(raw_token: str, secret: str) -> str:
    """Compute HMAC-SHA256 digest of a raw opaque session token for safe storage."""
    return hmac.new(
        secret.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _parse_utc(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=timezone.utc)
        return val.astimezone(timezone.utc)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val)
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def set_session_cookies(
    response: Response,
    *,
    raw_token: str,
    csrf_token: str,
    config: APIConfig,
) -> None:
    """Attach HttpOnly session cookie and CSRF cookie safely."""
    max_age = config.session_ttl_hours * 3600
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=max_age,
        httponly=True,
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,  # type: ignore[arg-type]
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=max_age,
        httponly=False,
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,  # type: ignore[arg-type]
        path="/",
    )


def clear_session_cookies(response: Response, *, config: APIConfig) -> None:
    """Expire authentication cookies cleanly."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,  # type: ignore[arg-type]
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,  # type: ignore[arg-type]
    )


def create_user_session(
    db: MongoDatabaseManager,
    config: APIConfig,
    user_id: str,
) -> tuple[str, str]:
    """Create a persistent MongoDB session and return ``(raw_token, csrf_token)``."""
    db.require_ready()
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    now = utc_now()
    expires_at = now + timedelta(hours=config.session_ttl_hours)
    session_doc = {
        "_id": f"sess-{uuid.uuid4().hex}",
        "token_hash": hash_session_token(raw_token, config.session_secret),
        "user_id": user_id,
        "csrf_token": csrf_token,
        "created_at": now,
        "expires_at": expires_at,
    }
    try:
        db.sessions.insert_one(session_doc)
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to create login session.",
        ) from exc
    return raw_token, csrf_token


def authenticate_session_request(
    request: Request,
    db: MongoDatabaseManager,
    config: APIConfig,
    *,
    verify_csrf: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate HttpOnly session cookie, expiry, CSRF on mutations, and return ``(user, session)``."""
    db.require_ready()
    raw_token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Sign in to continue.",
        )

    token_hash = hash_session_token(raw_token, config.session_secret)
    try:
        session_doc = db.sessions.find_one({"token_hash": token_hash})
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to verify session.",
        ) from exc

    if not session_doc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your session has expired or is invalid. Please sign in again.",
        )

    expires_at = _parse_utc(session_doc.get("expires_at"))
    if expires_at is None or expires_at <= utc_now():
        try:
            db.sessions.delete_one({"_id": session_doc["_id"]})
        except PyMongoError:
            pass
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your session has expired. Please sign in again.",
        )

    if verify_csrf and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        header_csrf = (request.headers.get(CSRF_HEADER_NAME) or "").strip()
        expected_csrf = str(session_doc.get("csrf_token") or "")
        if not header_csrf or not expected_csrf or not hmac.compare_digest(header_csrf, expected_csrf):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid or missing CSRF verification token.",
            )

    try:
        user_doc = db.users.find_one({"_id": session_doc["user_id"]})
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to load authenticated user.",
        ) from exc

    if not user_doc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found.",
        )

    return user_doc, session_doc


def invalidate_other_user_sessions(
    db: MongoDatabaseManager,
    user_id: str,
    keep_session_id: str,
) -> int:
    """Delete all other active sessions for ``user_id`` after sensitive changes."""
    try:
        res = db.sessions.delete_many(
            {"user_id": user_id, "_id": {"$ne": keep_session_id}}
        )
        return int(res.deleted_count)
    except PyMongoError:
        return 0


def public_user_dict(user_doc: dict[str, Any]) -> dict[str, Any]:
    """Strip password hashes and internal DB keys before returning user data."""
    return {
        "user_id": str(user_doc["_id"]),
        "name": str(user_doc.get("name", "")),
        "email": str(user_doc.get("email", "")),
        "created_at": str(user_doc.get("created_at", "")),
        "updated_at": str(user_doc.get("updated_at", "")),
    }


def register_user_account(
    db: MongoDatabaseManager,
    *,
    name: str,
    email: str,
    password: str,
) -> dict[str, Any]:
    """Validate and insert a new user + default preferences into MongoDB."""
    db.require_ready()
    clean_name = " ".join((name or "").strip().split())
    if len(clean_name) < 2 or len(clean_name) > 80:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Full name must be between 2 and 80 characters.",
        )

    norm_email = normalize_and_validate_email(email)
    validate_password_strength(password)

    now_iso = utc_now_iso()
    user_id = f"usr-{uuid.uuid4().hex[:16]}"
    user_doc = {
        "_id": user_id,
        "name": clean_name,
        "email": norm_email,
        "password_hash": hash_password(password),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    try:
        db.users.insert_one(user_doc)
        db.preferences.update_one(
            {"user_id": user_id},
            {"$setOnInsert": {"user_id": user_id, "preferences": {}, "updated_at": now_iso}},
            upsert=True,
        )
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email address already exists.",
        ) from exc
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to register user account.",
        ) from exc
    return user_doc
