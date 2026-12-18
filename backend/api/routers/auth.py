"""Authentication, session lifecycle, profile, password, preferences, and storage endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pymongo.errors import DuplicateKeyError, PyMongoError

from api.auth import (
    SESSION_COOKIE_NAME,
    authenticate_session_request,
    clear_session_cookies,
    create_user_session,
    hash_password,
    invalidate_other_user_sessions,
    normalize_and_validate_email,
    public_user_dict,
    register_user_account,
    set_session_cookies,
    utc_now_iso,
    validate_password_strength,
    verify_password,
)
from api.config import APIConfig
from api.database import MongoDatabaseManager
from api.deps import get_config, get_db, get_rate_limiter, get_store
from api.schemas import (
    AuthSessionResponse,
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    StorageSummaryResponse,
    UpdatePreferencesRequest,
    UpdateProfileRequest,
    UserPublicResponse,
)
from api.security import SlidingWindowRateLimiter, verify_api_token
from api.storage import RepositoryStore

router = APIRouter(prefix="/auth", tags=["auth"])


def _get_user_preferences(db: MongoDatabaseManager, user_id: str) -> dict[str, Any]:
    try:
        doc = db.preferences.find_one({"user_id": user_id})
        if doc and isinstance(doc.get("preferences"), dict):
            return dict(doc["preferences"])
    except PyMongoError:
        pass
    return {}


@router.post("/register", response_model=AuthSessionResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> AuthSessionResponse:
    """Create a new user account with Argon2id password hashing and start an HttpOnly session."""
    verify_api_token(request, config.api_token)
    rate_limiter.check(
        request,
        bucket_prefix="auth_register",
        max_requests=config.rate_limit_auth_per_min,
    )
    user_doc = register_user_account(
        db,
        name=payload.name,
        email=payload.email,
        password=payload.password,
    )
    user_id = str(user_doc["_id"])
    raw_token, csrf_token = create_user_session(db, config, user_id)
    set_session_cookies(response, raw_token=raw_token, csrf_token=csrf_token, config=config)
    return AuthSessionResponse(
        user=UserPublicResponse(**public_user_dict(user_doc)),
        csrf_token=csrf_token,
        preferences={},
    )


@router.post("/login", response_model=AuthSessionResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> AuthSessionResponse:
    """Verify credentials against Argon2id hash and start a secure session."""
    verify_api_token(request, config.api_token)
    rate_limiter.check(
        request,
        bucket_prefix="auth_login",
        max_requests=config.rate_limit_auth_per_min,
    )
    db.require_ready()

    try:
        norm_email = normalize_and_validate_email(payload.email)
    except HTTPException:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        ) from None

    try:
        user_doc = db.users.find_one({"email": norm_email})
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication database is temporarily unavailable.",
        ) from exc

    if not user_doc or not verify_password(payload.password, str(user_doc.get("password_hash", ""))):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    user_id = str(user_doc["_id"])
    raw_token, csrf_token = create_user_session(db, config, user_id)
    set_session_cookies(response, raw_token=raw_token, csrf_token=csrf_token, config=config)
    prefs = _get_user_preferences(db, user_id)
    return AuthSessionResponse(
        user=UserPublicResponse(**public_user_dict(user_doc)),
        csrf_token=csrf_token,
        preferences=prefs,
    )


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
) -> dict[str, str]:
    """Invalidate the current server-side session and clear cookies."""
    raw_token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if raw_token:
        try:
            user_doc, session_doc = authenticate_session_request(request, db, config, verify_csrf=True)
            if user_doc and session_doc:
                db.sessions.delete_one({"_id": session_doc["_id"]})
        except HTTPException as exc:
            if exc.status_code == status.HTTP_403_FORBIDDEN:
                raise
    clear_session_cookies(response, config=config)
    return {"status": "logged_out"}


@router.get("/me", response_model=AuthSessionResponse)
def get_me(
    request: Request,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
) -> AuthSessionResponse:
    """Return the currently authenticated user, CSRF token, and preferences."""
    verify_api_token(request, config.api_token)
    user_doc, session_doc = authenticate_session_request(request, db, config, verify_csrf=False)
    user_id = str(user_doc["_id"])
    prefs = _get_user_preferences(db, user_id)
    return AuthSessionResponse(
        user=UserPublicResponse(**public_user_dict(user_doc)),
        csrf_token=str(session_doc.get("csrf_token", "")),
        preferences=prefs,
    )


@router.patch("/profile", response_model=UserPublicResponse)
def update_profile(
    payload: UpdateProfileRequest,
    request: Request,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
) -> UserPublicResponse:
    """Update authenticated user's display name and/or normalized unique email."""
    verify_api_token(request, config.api_token)
    user_doc, _session = authenticate_session_request(request, db, config, verify_csrf=True)
    user_id = str(user_doc["_id"])

    updates: dict[str, Any] = {}
    if payload.name is not None:
        clean_name = " ".join(payload.name.strip().split())
        if len(clean_name) < 2 or len(clean_name) > 80:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Full name must be between 2 and 80 characters.",
            )
        updates["name"] = clean_name

    if payload.email is not None:
        updates["email"] = normalize_and_validate_email(payload.email)

    if not updates:
        return UserPublicResponse(**public_user_dict(user_doc))

    updates["updated_at"] = utc_now_iso()
    try:
        db.users.update_one({"_id": user_id}, {"$set": updates})
        fresh = db.users.find_one({"_id": user_id}) or {**user_doc, **updates}
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That email address is already registered to another account.",
        ) from exc
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to update profile.",
        ) from exc

    return UserPublicResponse(**public_user_dict(fresh))


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
) -> dict[str, str]:
    """Verify current password, enforce strength, update Argon2id hash, and revoke other sessions."""
    verify_api_token(request, config.api_token)
    user_doc, session_doc = authenticate_session_request(request, db, config, verify_csrf=True)
    user_id = str(user_doc["_id"])

    if not verify_password(payload.current_password, str(user_doc.get("password_hash", ""))):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )
    if payload.current_password == payload.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must differ from your current password.",
        )
    validate_password_strength(payload.new_password)

    try:
        db.users.update_one(
            {"_id": user_id},
            {"$set": {"password_hash": hash_password(payload.new_password), "updated_at": utc_now_iso()}},
        )
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to update password.",
        ) from exc

    invalidate_other_user_sessions(db, user_id, keep_session_id=str(session_doc["_id"]))
    return {"status": "password_updated"}


@router.put("/preferences")
def update_preferences(
    payload: UpdatePreferencesRequest,
    request: Request,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
) -> dict[str, Any]:
    """Persist supported per-user workspace preferences in MongoDB."""
    verify_api_token(request, config.api_token)
    user_doc, _session = authenticate_session_request(request, db, config, verify_csrf=True)
    user_id = str(user_doc["_id"])

    allowed_keys = {"active_project_id", "default_graph_view"}
    clean_prefs = {
        k: v for k, v in (payload.preferences or {}).items() if k in allowed_keys
    }
    now_iso = utc_now_iso()
    try:
        db.preferences.update_one(
            {"user_id": user_id},
            {"$set": {"preferences": clean_prefs, "updated_at": now_iso}},
            upsert=True,
        )
    except PyMongoError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to save preferences.",
        ) from exc
    return {"preferences": clean_prefs}


@router.get("/storage-summary", response_model=StorageSummaryResponse)
def get_storage_summary(
    request: Request,
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
    store: RepositoryStore = Depends(get_store),
) -> StorageSummaryResponse:
    """Compute real project count, analyzed files, and isolated disk usage for the user."""
    verify_api_token(request, config.api_token)
    user_doc, _session = authenticate_session_request(request, db, config, verify_csrf=False)
    user_id = str(user_doc["_id"])
    return store.get_user_storage_summary(user_id)
