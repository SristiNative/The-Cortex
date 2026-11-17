# api/auth.py — Login (JWT + refresh), registration, lockout, password reset, onboarding, API keys.

from __future__ import annotations

import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_db
from api.limits import authenticated_rate_limit_key, limiter
from core.audit_fabric import append_audit_log
from core.api_key_service import API_KEY_PREFIX
from core.auth_opaque import hash_opaque_token as _hash_opaque
from core.environment import is_production_environment
from core.password_reset import PasswordResetError, complete_password_reset, issue_admin_reset
from core.refresh_tokens import (
    issue_refresh_token,
    load_refresh_token_user_id,
    take_refresh_token,
)
from core.security import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    DEMO_USERS,
    REFRESH_TOKEN_EXPIRE_DAYS,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from core.sessions import revoke_all_sessions
from core.tenant import SYNTHETIC_DEMO_ORG_ID
from core.rbac import Permission, require_permission
from db.session import (
    async_session_factory,
    ensure_org_invitations_schema,
    ensure_org_onboarding_schema,
)

logger = structlog.get_logger()

router = APIRouter(prefix="/auth", tags=["auth"])


def _access_ttl_seconds() -> int:
    return 60 * ACCESS_TOKEN_EXPIRE_MINUTES

_LEGACY_DEMO_USER = os.getenv("CORTEX_LEGACY_DEMO_USER", "admin").strip()
_LEGACY_DEMO_PASSWORD = (
    "" if is_production_environment() else os.getenv("CORTEX_LEGACY_DEMO_PASSWORD", "").strip()
)

# A fixed valid hash makes an unknown account pay the same expensive bcrypt cost
# as a known account without creating another usable credential.
_DUMMY_PASSWORD_HASH = "$2b$12$Dd2gDvE6wOyJHfCXF75f4eY2eUGVtXX7LPS1VkENlmBRcftj2F/XO"

LOGIN_MAX_ATTEMPTS = int(os.getenv("CORTEX_LOGIN_MAX_ATTEMPTS", "5"))
# Cap for the time-boxed lock. The first lock is LOGIN_LOCKOUT_BASE_SECONDS
# and later failures double it, so a guessed email is not pinned for the cap
# on the first threshold (lockout-as-DoS). CORTEX_LOGIN_LOCKOUT_MINUTES keeps
# its name: it is the longest window, not the length of every window.
LOGIN_LOCKOUT_MAX_MINUTES = int(os.getenv("CORTEX_LOGIN_LOCKOUT_MINUTES", "15"))
LOGIN_LOCKOUT_BASE_SECONDS = int(os.getenv("CORTEX_LOGIN_LOCKOUT_BASE_SECONDS", "60"))
_LOCKOUT_DETAIL = "Account temporarily locked — try again later"


class RegisterBody(BaseModel):
    company_name: str = Field(..., min_length=1)
    jurisdiction: str = Field(default="EU")
    industry: str = ""
    email: str = Field(..., min_length=3, max_length=320)
    password: str = Field(..., min_length=8)
    full_name: str = ""


class OnboardingStepBody(BaseModel):
    step: int = Field(..., ge=1, le=3)
    data: dict[str, Any] = Field(default_factory=dict)


class RefreshBody(BaseModel):
    refresh_token: str = Field(..., min_length=10)


class LogoutBody(BaseModel):
    refresh_token: str


class ForgotPasswordBody(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)


class ResetPasswordBody(BaseModel):
    token: str = Field(..., min_length=8)
    new_password: str = Field(..., min_length=8)


class ChangePasswordBody(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8)


class ServiceKeyCreateBody(BaseModel):
    label: str = Field(default="integration", max_length=120)


class InviteBody(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    role: str = Field(default="ANALYST")
    full_name: str = ""


class AcceptInviteBody(BaseModel):
    token: str = Field(..., min_length=8)
    password: str = Field(..., min_length=8)
    full_name: str = ""
    email: str = Field(default="", max_length=320)


_INVITE_TTL_DAYS = 7
_INVITE_ROLES = frozenset({"ANALYST", "VIEWER"})


def _db_email_for_login(username: str) -> str:
    u = username.strip()
    if u.lower() == "admin":
        return "admin@astralabs.com"
    return u


async def _try_load_db_user(session: AsyncSession, email: str) -> dict[str, Any] | None:
    """
    Load an active user for login.

    Users is not RLS-scoped, but organizations is — so we resolve org_id from the
    user row first, bind app.current_org, then read org onboarding/demo flags.
    """
    from core.tenant import set_tenant_context

    try:
        res = await session.execute(
            text(
                """
                SELECT u.id::text AS id, u.email::text AS email, u.password_hash::text AS password_hash,
                       u.role::text AS role, u.org_id::text AS org_id,
                       COALESCE(u.token_version, 1) AS token_version,
                       COALESCE(u.failed_login_attempts, 0) AS failed_login_attempts,
                       u.locked_until AS locked_until
                FROM users u
                WHERE u.email = :email AND u.is_active = TRUE
                """
            ),
            {"email": email},
        )
        row = res.mappings().one_or_none()
        if row is None:
            return None
        user = dict(row)
        org_id = str(user.get("org_id") or "")
        if org_id:
            await set_tenant_context(session, org_id)
            org_res = await session.execute(
                text(
                    """
                    SELECT COALESCE(is_demo, FALSE) AS is_demo,
                           COALESCE(onboarding_complete, FALSE) AS onboarding_complete,
                           COALESCE(onboarding_step, 0) AS onboarding_step
                    FROM organizations WHERE id = :id
                    """
                ),
                {"id": org_id},
            )
            org = org_res.mappings().one_or_none()
            if org:
                user.update(dict(org))
            else:
                user.update(
                    {
                        "is_demo": False,
                        "onboarding_complete": False,
                        "onboarding_step": 0,
                    }
                )
        else:
            user.update(
                {
                    "is_demo": False,
                    "onboarding_complete": False,
                    "onboarding_step": 0,
                }
            )
        return user
    except Exception as e:
        await session.rollback()
        logger.warning("auth_db_user_lookup_skipped", error=str(e))
        return None


def _token_for_db_user(user_row: dict[str, Any]) -> str:
    return create_access_token(
        {
            "sub": user_row["id"],
            "email": user_row["email"],
            "org_id": user_row["org_id"],
            "role": user_row["role"],
            "is_demo": user_row["is_demo"],
            "onboarding_complete": user_row["onboarding_complete"],
            "onboarding_step": user_row["onboarding_step"],
            "tv": int(user_row.get("token_version", 1)),
        }
    )


def _locked_now(locked_until: Any) -> bool:
    if locked_until is None:
        return False
    if isinstance(locked_until, datetime):
        lu = locked_until
        if lu.tzinfo is None:
            lu = lu.replace(tzinfo=timezone.utc)
        return lu > datetime.now(timezone.utc)
    return False


def _lockout_seconds(failed_attempts: int) -> int:
    """Seconds to apply when this failure count starts a new lock window.

    Zero until LOGIN_MAX_ATTEMPTS. The first lock is LOGIN_LOCKOUT_BASE_SECONDS;
    each further failure doubles it, capped at LOGIN_LOCKOUT_MAX_MINUTES. Callers
    must leave locked_until alone while a window is already active, or a flood
    of wrong passwords would pin the account at the cap.
    """
    if failed_attempts < LOGIN_MAX_ATTEMPTS:
        return 0
    level = min(failed_attempts - LOGIN_MAX_ATTEMPTS, 16)
    base = max(1, int(LOGIN_LOCKOUT_BASE_SECONDS))
    cap = max(base, int(LOGIN_LOCKOUT_MAX_MINUTES) * 60)
    return min(cap, base * (2**level))


def _request_ip(request: Request) -> str:
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if not host:
        return "unknown"
    return str(host)


def _log_unknown_login(*, username: str, client_ip: str) -> None:
    """Record a failed login that has no organisation.

    After S-07, append_audit_log raises ValueError when there is no org id.
    An unknown email must not be written to the tenant audit log, and it must
    not be parked on a sentinel org (that would break RLS and the per-tenant
    v2 chain). The structlog line carries a hash of the normalised email, the
    source IP, and a timestamp. The raw email, the password, and any token
    stay out of it.
    """
    normalised = _db_email_for_login(username).strip().lower()
    logger.warning(
        "auth.login.unknown",
        event_type="auth.login.unknown",
        email_sha256=hashlib.sha256(normalised.encode("utf-8")).hexdigest(),
        client_ip=client_ip,
        logged_at=datetime.now(timezone.utc).isoformat(),
    )


def _retry_after_seconds(locked_until: Any) -> int:
    if not isinstance(locked_until, datetime):
        return max(1, int(LOGIN_LOCKOUT_BASE_SECONDS))
    lu = locked_until if locked_until.tzinfo is not None else locked_until.replace(tzinfo=timezone.utc)
    remaining = int((lu - datetime.now(timezone.utc)).total_seconds())
    return max(1, remaining)


async def _commit_failed_login(user: dict[str, Any], *, client_ip: str) -> None:
    """Persist a wrong-password counter, lock, and audit outside the request transaction.

    Login answers 401 by raising, and get_db then rolls that request session
    back. A savepoint would disappear with the same rollback, so the counter,
    the lock, and the auth audit rows are committed on their own connection
    before the 401 is raised. An active lock is not extended: extra wrong
    passwords still count, but they cannot push the window out.
    """
    user_id = str(user["id"])
    org_id = str(user.get("org_id") or "")
    email = str(user.get("email") or "")
    async with async_session_factory() as security_session:
        prev = (
            await security_session.execute(
                text(
                    """
                    SELECT failed_login_attempts,
                           locked_until,
                           (locked_until IS NOT NULL AND locked_until > NOW()) AS active
                    FROM users
                    WHERE id = :id
                    FOR UPDATE
                    """
                ),
                {"id": user_id},
            )
        ).mappings().one()
        attempts = int(prev["failed_login_attempts"]) + 1
        active = bool(prev["active"])
        lock_seconds = _lockout_seconds(attempts)
        apply_lock = lock_seconds > 0 and not active
        if apply_lock:
            await security_session.execute(
                text(
                    """
                    UPDATE users
                    SET failed_login_attempts = :attempts,
                        locked_until = NOW() + (:secs * INTERVAL '1 second')
                    WHERE id = :id
                    """
                ),
                {"attempts": attempts, "secs": lock_seconds, "id": user_id},
            )
        else:
            await security_session.execute(
                text(
                    """
                    UPDATE users
                    SET failed_login_attempts = :attempts
                    WHERE id = :id
                    """
                ),
                {"attempts": attempts, "id": user_id},
            )
        failure_hash = await _append_login_audit(
            security_session,
            event_type="auth.login.failure",
            entity_type="user",
            entity_id=user_id,
            org_id=org_id,
            actor=email,
            payload={
                "attempts": attempts,
                "locked": apply_lock or active,
                "client_ip": client_ip,
            },
        )
        if apply_lock:
            await _append_login_audit(
                security_session,
                event_type="auth.lockout",
                entity_type="user",
                entity_id=user_id,
                org_id=org_id,
                actor=email,
                payload={
                    "attempts": attempts,
                    "lock_seconds": lock_seconds,
                    "client_ip": client_ip,
                },
                prev_hash_override=failure_hash,
            )
            logger.warning(
                "account_locked",
                email=email,
                attempts=attempts,
                lock_seconds=lock_seconds,
            )
        await security_session.commit()


async def _commit_locked_refusal(user: dict[str, Any], *, client_ip: str) -> None:
    """Audit a correct password refused while the account is locked.

    The 403 is raised from the request session, which get_db rolls back. The
    refusal is committed first. The counter and locked_until are left as they
    are: the right password must not clear the lock early or extend it.
    """
    async with async_session_factory() as security_session:
        await _append_login_audit(
            security_session,
            event_type="auth.login.failure",
            entity_type="user",
            entity_id=str(user["id"]),
            org_id=str(user.get("org_id") or ""),
            actor=str(user.get("email") or ""),
            payload={"reason": "locked", "client_ip": client_ip},
        )
        await security_session.commit()


async def _append_login_audit(session: AsyncSession, **kwargs: Any) -> str:
    """Bind the user's organisation, then append one login audit row.

    Login has no authenticated request, so nothing else has set
    ``app.current_org``. ``append_audit_log`` will only check that binding
    (S-07) and will not set it. An unknown email has no organisation: do not
    call this helper for that case. There is nothing to bind, and an unbound
    or org-less write is refused.
    """
    from core.tenant import set_tenant_context

    org_id = str(kwargs.get("org_id") or "")
    await set_tenant_context(session, org_id)
    return await append_audit_log(session, **kwargs)


def _login_unavailable(exc: Exception) -> HTTPException:
    logger.warning("login_lockout_persist_failed", error=str(exc))
    return HTTPException(status_code=503, detail="Login temporarily unavailable")


@router.get("/csrf-token")
async def get_csrf_token(response: Response) -> dict[str, str]:
    """Double-submit CSRF token (pair with cookie ``cortex_csrf`` when ``CORTEX_CSRF_PROTECT`` is enabled)."""
    tok = secrets.token_urlsafe(32)
    response.set_cookie(
        key="cortex_csrf",
        value=tok,
        httponly=False,
        samesite="lax",
        secure=os.getenv("CORTEX_COOKIE_SECURE", "").lower() in ("1", "true", "yes"),
        path="/",
        max_age=3600,
    )
    return {"csrf_token": tok}


@router.post("/register")
@limiter.limit("5/minute")
async def register(
    request: Request,
    payload: RegisterBody,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Create organisation + admin user; return access + refresh tokens."""
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
    try:
        existing = (
            await session.execute(
                text("SELECT id FROM users WHERE email = :email"),
                {"email": str(payload.email)},
            )
        ).scalar_one_or_none()
        if existing:
            raise HTTPException(status_code=409, detail="Email already registered")

        org_id = f"org-{uuid.uuid4().hex[:12]}"
        # RLS requires app.current_org before any org-scoped INSERT.
        from core.tenant import set_tenant_context

        await set_tenant_context(session, org_id)
        await session.execute(
            text(
                """
                INSERT INTO organizations (
                    id, name, jurisdiction, industry,
                    purpose_tags, region, description, metadata,
                    onboarding_complete, onboarding_step,
                    entity_structure, is_demo, created_by, selected_frameworks
                )
                VALUES (
                    :id, :name, :jurisdiction, :industry,
                    '[]'::jsonb, NULL, '', '{}'::jsonb,
                    FALSE, 1,
                    'single', FALSE, :created_by, ARRAY[]::TEXT[]
                )
                """
            ),
            {
                "id": org_id,
                "name": payload.company_name.strip(),
                "jurisdiction": payload.jurisdiction.strip() or "EU",
                "industry": payload.industry.strip(),
                "created_by": str(payload.email),
            },
        )

        user_id = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO users (id, email, password_hash, full_name, org_id, role)
                VALUES (:id, :email, :password_hash, :full_name, :org_id, 'ADMIN')
                """
            ),
            {
                "id": user_id,
                "email": str(payload.email),
                "password_hash": hash_password(payload.password),
                "full_name": payload.full_name.strip(),
                "org_id": org_id,
            },
        )
    except HTTPException:
        await session.rollback()
        raise
    except SQLAlchemyError as e:
        await session.rollback()
        logger.warning("register_db_error", error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Registration unavailable — database unreachable or migrations not applied",
        ) from e

    user_row = {
        "id": user_id,
        "email": str(payload.email),
        "org_id": org_id,
        "role": "ADMIN",
        "is_demo": False,
        "onboarding_complete": False,
        "onboarding_step": 1,
        "token_version": 1,
    }
    await append_audit_log(
        session,
        event_type="organisation_registered",
        entity_type="organization",
        entity_id=org_id,
        org_id=org_id,
        actor=str(payload.email),
        payload={"company_name": payload.company_name.strip()},
    )
    access = _token_for_db_user(user_row)
    refresh = await issue_refresh_token(
        session,
        user_id=user_id,
        refresh_ttl_days=REFRESH_TOKEN_EXPIRE_DAYS,
    )

    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": _access_ttl_seconds(),
        "org_id": org_id,
        "onboarding_step": 1,
        "message": "Account created. Complete setup.",
    }


@router.post("/token")
@limiter.limit("10/minute")
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    username = (form_data.username or "").strip()
    password = form_data.password or ""

    # Demo accounts are opted-in (CORTEX_TESTING / CORTEX_ENABLE_DEMO_USERS) and
    # are the documented CISO→analyst mapping. A leftover users-row with the
    # same email (local register, invite experiments) must not shadow them —
    # otherwise /auth/me reports ADMIN and the role tests lie.
    demo = DEMO_USERS.get(username)
    if demo and verify_password(password, demo["hashed_password"]):
        token = create_access_token(
            {"sub": username, "org_id": SYNTHETIC_DEMO_ORG_ID},
            expires_minutes=15,
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": 15 * 60,
            "org_id": SYNTHETIC_DEMO_ORG_ID,
            "role": demo["role"],
            "is_demo": True,
            "onboarding_complete": True,
            "onboarding_step": 5,
            "user": {
                "name": demo["name"],
                "email": demo["email"],
                "role": demo["role"],
                "entity": demo["entity"],
                "org_id": SYNTHETIC_DEMO_ORG_ID,
                "is_demo": True,
                "onboarding_complete": True,
                "onboarding_step": 5,
            },
        }

    db_user = await _try_load_db_user(session, _db_email_for_login(username))
    record_failure = False
    unknown_login = False
    if db_user:
        # A wrong password stays 401 even after the account is locked, so the
        # counter can record every failure. The distinct lockout response is
        # reserved for a correct password, which is the request that would
        # otherwise have issued tokens.
        if verify_password(password, db_user["password_hash"]):
            if _locked_now(db_user.get("locked_until")):
                try:
                    await _commit_locked_refusal(db_user, client_ip=_request_ip(request))
                except Exception as exc:
                    raise _login_unavailable(exc) from exc
                raise HTTPException(
                    status_code=403,
                    detail=_LOCKOUT_DETAIL,
                    headers={"Retry-After": str(_retry_after_seconds(db_user.get("locked_until")))},
                )
            await session.execute(
                text(
                    """
                    UPDATE users SET failed_login_attempts = 0, locked_until = NULL
                    WHERE id = :id
                    """
                ),
                {"id": db_user["id"]},
            )
            await _append_login_audit(
                session,
                event_type="auth.login.success",
                entity_type="user",
                entity_id=str(db_user["id"]),
                org_id=str(db_user.get("org_id") or "") or None,
                actor=str(db_user.get("email") or ""),
                payload={"client_ip": _request_ip(request)},
            )
            access = _token_for_db_user(db_user)
            refresh = await issue_refresh_token(
                session,
                user_id=str(db_user["id"]),
                refresh_ttl_days=REFRESH_TOKEN_EXPIRE_DAYS,
            )
            return {
                "access_token": access,
                "refresh_token": refresh,
                "token_type": "bearer",
                "expires_in": _access_ttl_seconds(),
                "org_id": db_user["org_id"],
                "role": db_user["role"],
                "is_demo": db_user["is_demo"],
                "onboarding_complete": db_user["onboarding_complete"],
                "onboarding_step": db_user["onboarding_step"],
                "user": {
                    "name": db_user["email"].split("@")[0],
                    "email": db_user["email"],
                    "role": db_user["role"],
                    "entity": db_user["org_id"],
                    "org_id": db_user["org_id"],
                    "is_demo": db_user["is_demo"],
                    "onboarding_complete": db_user["onboarding_complete"],
                    "onboarding_step": db_user["onboarding_step"],
                },
            }
        record_failure = True
    else:
        # Unknown email: pay the bcrypt cost, then fall through. The security
        # log is emitted only if this attempt is actually rejected.
        verify_password(password, _DUMMY_PASSWORD_HASH)
        unknown_login = True

    _uname_ok = username == _LEGACY_DEMO_USER or username.lower() == "admin@astralabs.com"
    if (
        _LEGACY_DEMO_PASSWORD
        and _uname_ok
        and secrets.compare_digest(password, _LEGACY_DEMO_PASSWORD)
    ):
        # demo-user-001 is a users row. A claim-only token would skip token_version
        # and could name any org. Issue the same database-backed session as login.
        legacy_user = db_user if db_user is not None else await _try_load_db_user(
            session, "admin@astralabs.com"
        )
        if legacy_user is None:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        access = _token_for_db_user(legacy_user)
        refresh = await issue_refresh_token(
            session,
            user_id=str(legacy_user["id"]),
            refresh_ttl_days=REFRESH_TOKEN_EXPIRE_DAYS,
        )
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "bearer",
            "expires_in": _access_ttl_seconds(),
            "org_id": legacy_user["org_id"],
            "role": legacy_user["role"],
            "is_demo": legacy_user["is_demo"],
            "onboarding_complete": legacy_user["onboarding_complete"],
            "onboarding_step": legacy_user["onboarding_step"],
            "user": {
                "name": str(legacy_user["email"]).split("@")[0],
                "email": legacy_user["email"],
                "role": legacy_user["role"],
                "entity": legacy_user["org_id"],
                "org_id": legacy_user["org_id"],
                "is_demo": legacy_user["is_demo"],
                "onboarding_complete": legacy_user["onboarding_complete"],
                "onboarding_step": legacy_user["onboarding_step"],
            },
        }

    if record_failure and db_user is not None:
        try:
            await _commit_failed_login(db_user, client_ip=_request_ip(request))
        except Exception as exc:
            raise _login_unavailable(exc) from exc
    elif unknown_login:
        _log_unknown_login(username=username, client_ip=_request_ip(request))

    raise HTTPException(status_code=401, detail="Invalid email or password")


@router.post("/refresh")
@limiter.limit("30/minute")
async def refresh_session(
    request: Request,
    body: RefreshBody,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Rotate refresh token and issue new access token."""
    uid = await load_refresh_token_user_id(session, body.refresh_token)
    if uid is None:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    user = (
        await session.execute(
            text(
                """
                SELECT u.id::text AS id, u.email::text AS email, u.password_hash,
                       u.role::text AS role, u.org_id::text AS org_id,
                       COALESCE(u.token_version, 1) AS token_version
                FROM users u
                WHERE u.id = :id AND u.is_active = TRUE
                """
            ),
            {"id": uid},
        )
    ).mappings().one_or_none()
    if user is None:
        raise HTTPException(status_code=401, detail="User no longer valid")

    user_row = dict(user)
    org_id = str(user_row.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=401, detail="User no longer valid")

    from core.tenant import set_tenant_context

    await set_tenant_context(session, org_id)
    org = (
        await session.execute(
            text(
                """
                SELECT COALESCE(is_demo, FALSE) AS is_demo,
                       COALESCE(onboarding_complete, FALSE) AS onboarding_complete,
                       COALESCE(onboarding_step, 0) AS onboarding_step
                FROM organizations
                WHERE id = :id
                """
            ),
            {"id": org_id},
        )
    ).mappings().one_or_none()
    if org is None:
        raise HTTPException(status_code=401, detail="User no longer valid")
    user_row.update(dict(org))

    consumed_uid = await take_refresh_token(session, body.refresh_token, user_id=uid)
    if consumed_uid is None:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    access = _token_for_db_user(user_row)
    new_refresh = await issue_refresh_token(
        session,
        user_id=uid,
        refresh_ttl_days=REFRESH_TOKEN_EXPIRE_DAYS,
    )
    return {
        "access_token": access,
        "refresh_token": new_refresh,
        "token_type": "bearer",
        "expires_in": _access_ttl_seconds(),
    }


@router.post("/logout")
async def logout_session(
    body: LogoutBody,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """
    End every session for this user.

    Bumps token_version and revokes every refresh token, so another device
    cannot keep the old access token or mint a new one. The body is accepted
    for existing clients; it does not select a single device. In-memory demo
    principals and API keys have no users-row session and stay audited no-ops.
    """
    uid = str(current_user.get("user_id") or current_user.get("sub") or "")
    org_id = str(current_user.get("org_id") or "") or None
    actor = str(current_user.get("email") or uid or "authenticated")
    auth_kind = str(current_user.get("auth_kind") or "bearer")
    # Touch the body so the field stays required, without scoping revocation to it.
    _ = body.refresh_token
    ends_db_sessions = bool(uid) and auth_kind != "api_key" and uid not in DEMO_USERS

    start_hash = await append_audit_log(
        session,
        event_type="auth.logout.start",
        entity_type="user",
        entity_id=uid or None,
        org_id=org_id,
        actor=actor,
        payload={"auth_kind": auth_kind, "all_sessions": ends_db_sessions},
    )
    if ends_db_sessions:
        await revoke_all_sessions(session, uid)
    await append_audit_log(
        session,
        event_type="auth.logout.complete",
        entity_type="user",
        entity_id=uid or None,
        org_id=org_id,
        actor=actor,
        payload={"auth_kind": auth_kind},
        prev_hash_override=start_hash,
    )
    return {"message": "Session ended"}


@router.post("/users/{user_id}/password-reset")
@limiter.limit("10/minute", key_func=authenticated_rate_limit_key)
async def issue_password_reset(
    request: Request,
    user_id: str,
    current_user: dict[str, Any] = Depends(require_permission(Permission.access_settings)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Mint a single-use reset link for a user in the caller's organisation.

    The raw link is returned once. Nothing is emailed; SMTP is deferred to 1.2.
    """
    org_id = str(current_user.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=400, detail="Organisation required")
    try:
        issued = await issue_admin_reset(
            session,
            actor_org_id=org_id,
            actor=str(current_user.get("email") or current_user.get("sub") or ""),
            target_user_id=user_id,
        )
    except PasswordResetError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "user_id": issued.user_id,
        "expires_at": issued.expires_at.isoformat(),
        "ttl_minutes": issued.ttl_minutes,
        "reset_path": issued.reset_path,
        "message": (
            "Share this link once. It expires and will not be shown again. "
            "Email delivery is not available."
        ),
    }


@router.post("/forgot-password")
@limiter.limit("5/minute")
async def forgot_password(request: Request, body: ForgotPasswordBody) -> dict[str, str]:
    """Tell the caller to contact an administrator.

    SMTP is deferred to 1.2. This route used to mint a token and, when
    ``CORTEX_DEBUG_RESET_LINK`` was set, log a prefix of it. It no longer
    creates a token or writes a preview.
    """
    _ = (request, body.email)
    return {
        "message": (
            "Password reset email is not available. Contact your organisation administrator."
        )
    }


@router.post("/reset-password")
async def reset_password(body: ResetPasswordBody, session: AsyncSession = Depends(get_db)) -> dict[str, str]:
    """Redeem a single-use reset link. Ends every session for that user."""
    try:
        await complete_password_reset(session, body.token, body.new_password)
    except PasswordResetError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"message": "Password updated. Sign in with your new password."}


@router.put("/password")
async def change_password(
    body: ChangePasswordBody,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Change password and end every session for this user (``revoke_all_sessions``)."""
    if current_user.get("auth_kind") == "api_key":
        raise HTTPException(status_code=403, detail="Not available for API key principal")
    uid = str(current_user.get("user_id") or current_user.get("sub") or "")
    if not uid or uid.startswith("apikey:"):
        raise HTTPException(status_code=400, detail="Unsupported account")

    row = (
        await session.execute(
            text(
                "SELECT password_hash::text FROM users WHERE id = :id AND is_active = TRUE"
            ),
            {"id": uid},
        )
    ).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not verify_password(body.current_password, str(row["password_hash"])):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    await session.execute(
        text("UPDATE users SET password_hash = :ph, updated_at = NOW() WHERE id = :id"),
        {"ph": hash_password(body.new_password), "id": uid},
    )
    await revoke_all_sessions(session, uid)
    await append_audit_log(
        session,
        event_type="password_changed",
        entity_type="user",
        entity_id=uid,
        org_id=str(current_user.get("org_id") or "") or None,
        actor=uid,
        payload={},
    )
    return {"message": "Password updated. Obtain a new access token by signing in again or using refresh."}


@router.post("/service-keys")
async def create_service_key(
    body: ServiceKeyCreateBody,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Create a service API key for the caller's organisation (admin only). Raw key is shown once."""
    from core.rbac import Permission, user_has_permission

    if not user_has_permission(current_user, Permission.manage_api_keys):
        raise HTTPException(status_code=403, detail="Permission denied: manage_api_keys")
    org_id = str(current_user.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=400, detail="Missing organisation")
    from core.tenant import bind_writable_org

    await bind_writable_org(session, current_user, org_id)

    raw = f"{API_KEY_PREFIX}{secrets.token_hex(32)}"
    digest = _hash_opaque(raw)
    prefix = raw[:16]
    kid = str(uuid.uuid4())
    await session.execute(
        text(
            """
            INSERT INTO service_api_keys (id, org_id, key_prefix, key_hash, label)
            VALUES (CAST(:id AS uuid), :org, :prefix, :kh, :label)
            """
        ),
        {"id": kid, "org": org_id, "prefix": prefix, "kh": digest, "label": body.label.strip() or "integration"},
    )
    await append_audit_log(
        session,
        event_type="service_api_key_created",
        entity_type="service_api_key",
        entity_id=kid,
        org_id=org_id,
        actor=str(current_user.get("email") or current_user.get("sub") or "user"),
        payload={"org_id": org_id, "label": body.label},
    )
    logger.info("service_api_key_issued", org_id=org_id, key_id=kid)
    return {
        "api_key": raw,
        "key_prefix": prefix,
        "id": kid,
        "message": "Store this key securely; it cannot be retrieved again.",
    }


@router.put("/onboarding/step")
async def update_onboarding_step(
    payload: OnboardingStepBody,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Persist onboarding wizard progress for the caller's organisation."""
    org_id = str(current_user.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=400, detail="Missing organisation")
    from core.tenant import bind_writable_org

    await bind_writable_org(session, current_user, org_id)

    step = payload.step
    data = payload.data or {}
    updates: dict[str, Any] = {"onboarding_step": step}

    if step == 1 and data:
        updates["entity_structure"] = str(data.get("entity_structure", "single"))

    if step == 2 and data:
        fw = data.get("frameworks") or []
        if isinstance(fw, list):
            updates["selected_frameworks"] = [str(x) for x in fw]

    # Step three records wizard progress only. Completion is controlled by the
    # persisted diagnostic result (or its explicitly audited skip endpoint).

    # Single static statement; NULL binds skip columns via COALESCE (Bandit B608 / injection-safe).
    stmt = text(
        """
        UPDATE organizations SET
          updated_at = NOW(),
          onboarding_step = COALESCE(:onboarding_step, onboarding_step),
          entity_structure = COALESCE(:entity_structure, entity_structure),
          selected_frameworks = COALESCE(:selected_frameworks, selected_frameworks),
          onboarding_complete = COALESCE(:onboarding_complete, onboarding_complete)
        WHERE id = :org_id
        """
    )
    params = {
        "org_id": org_id,
        "onboarding_step": updates["onboarding_step"],
        "entity_structure": updates.get("entity_structure"),
        "selected_frameworks": updates.get("selected_frameworks"),
        "onboarding_complete": updates.get("onboarding_complete"),
    }

    async def _execute_update() -> None:
        await session.execute(stmt, params)

    try:
        await _execute_update()
    except SQLAlchemyError as first:
        await session.rollback()
        logger.warning("onboarding_update_retry_schema", org_id=org_id, error=str(first))
        await ensure_org_onboarding_schema()
        try:
            await _execute_update()
        except SQLAlchemyError as e:
            await session.rollback()
            logger.warning("onboarding_update_db_failed", org_id=org_id, error=str(e))
            raise HTTPException(
                status_code=503,
                detail="Onboarding update unavailable — database unreachable or schema mismatch",
            ) from e

    return {"step": step, "org_id": org_id, "updated": updates}


@router.get("/me")
async def get_me(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return current_user


@router.get("/users")
async def list_org_users(
    current_user: dict[str, Any] = Depends(require_permission(Permission.access_settings)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Members of the caller's organisation. Admin-only — this is the team list."""
    org_id = str(current_user.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=400, detail="Organisation required")
    from core.tenant import set_tenant_context

    await set_tenant_context(session, org_id)
    rows = (
        await session.execute(
            text(
                """
                SELECT id::text AS id, email::text AS email,
                       COALESCE(full_name, '') AS full_name,
                       role::text AS role,
                       COALESCE(is_active, TRUE) AS is_active,
                       created_at
                FROM users
                WHERE org_id = :org_id
                ORDER BY created_at ASC
                """
            ),
            {"org_id": org_id},
        )
    ).mappings().all()
    return {
        "org_id": org_id,
        "users": [
            {
                "id": row["id"],
                "email": row["email"],
                "full_name": row["full_name"],
                "role": row["role"],
                "is_active": bool(row["is_active"]),
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            }
            for row in rows
        ],
    }


@router.post("/users/{user_id}/unlock")
async def unlock_org_user(
    user_id: str,
    current_user: dict[str, Any] = Depends(require_permission(Permission.access_settings)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Clear a login lock for a member of the caller's organisation.

    The lock expires on its own so a guessed email is not a permanent denial
    of service. An admin of the same org can clear it sooner. A user in
    another org gets the same 404 as a missing id.
    """
    org_id = str(current_user.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=400, detail="Organisation required")
    from core.tenant import set_tenant_context

    await set_tenant_context(session, org_id)
    row = (
        await session.execute(
            text(
                """
                UPDATE users
                SET failed_login_attempts = 0,
                    locked_until = NULL,
                    updated_at = NOW()
                WHERE id = :id AND org_id = :org_id
                RETURNING id::text AS id, email::text AS email
                """
            ),
            {"id": user_id, "org_id": org_id},
        )
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    await append_audit_log(
        session,
        event_type="auth.unlock",
        entity_type="user",
        entity_id=str(row["id"]),
        org_id=org_id,
        actor=str(current_user.get("email") or current_user.get("sub") or "admin"),
        payload={"target_email": row["email"]},
    )
    return {"user_id": str(row["id"]), "unlocked": True}


@router.post("/invite")
@limiter.limit("10/minute", key_func=authenticated_rate_limit_key)
async def invite_org_user(
    request: Request,
    payload: InviteBody,
    current_user: dict[str, Any] = Depends(require_permission(Permission.access_settings)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    Invite a learner into the caller's organisation.

    Registration creates a new org. This is the only path that puts a second
    person in an existing one. The raw token is returned once; we do not send
    email in Community Edition.
    """
    org_id = str(current_user.get("org_id") or "")
    if not org_id:
        raise HTTPException(status_code=400, detail="Organisation required")
    role = payload.role.strip().upper()
    if role not in _INVITE_ROLES:
        raise HTTPException(status_code=400, detail="Invite role must be ANALYST or VIEWER")
    email = payload.email.strip().lower()
    await ensure_org_invitations_schema()
    from core.tenant import bind_writable_org

    await bind_writable_org(session, current_user, org_id)

    existing = (
        await session.execute(
            text("SELECT id FROM users WHERE email = :email"),
            {"email": email},
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    raw_token = secrets.token_urlsafe(32)
    invite_id = f"inv-{uuid.uuid4().hex[:12]}"
    expires_at = datetime.now(timezone.utc) + timedelta(days=_INVITE_TTL_DAYS)
    try:
        await session.execute(
            text(
                """
                INSERT INTO org_invitations (
                    id, org_id, email, role, full_name, token_hash,
                    invited_by, expires_at, jurisdiction, purpose_tags
                )
                VALUES (
                    :id, :org_id, :email, :role, :full_name, :token_hash,
                    :invited_by, :expires_at, 'EU', '["org-invite"]'::jsonb
                )
                """
            ),
            {
                "id": invite_id,
                "org_id": org_id,
                "email": email,
                "role": role,
                "full_name": payload.full_name.strip(),
                "token_hash": _hash_opaque(raw_token),
                "invited_by": str(current_user.get("email") or current_user.get("sub") or ""),
                "expires_at": expires_at,
            },
        )
    except SQLAlchemyError as e:
        await session.rollback()
        logger.warning("invite_db_error", error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Invite unavailable — database unreachable or migrations not applied",
        ) from e

    await append_audit_log(
        session,
        event_type="org.invite.issued",
        entity_type="org_invitation",
        entity_id=invite_id,
        org_id=org_id,
        actor=str(current_user.get("email") or current_user.get("sub") or ""),
        payload={"email": email, "role": role},
    )
    return {
        "invite_id": invite_id,
        "email": email,
        "role": role,
        "token": raw_token,
        "expires_at": expires_at.isoformat(),
        "message": "Share this token once. It will not be shown again.",
    }


@router.post("/accept-invite")
@limiter.limit("5/minute")
async def accept_org_invite(
    request: Request,
    payload: AcceptInviteBody,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Join an existing organisation. Does not create a new org."""
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
    await ensure_org_invitations_schema()
    token_hash = _hash_opaque(payload.token.strip())
    try:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, org_id, email, role, full_name, expires_at, accepted_at
                    FROM org_invitations
                    WHERE token_hash = :token_hash
                    """
                ),
                {"token_hash": token_hash},
            )
        ).mappings().one_or_none()
    except SQLAlchemyError as e:
        await session.rollback()
        logger.warning("accept_invite_lookup_failed", error=str(e))
        raise HTTPException(status_code=503, detail="Invite unavailable") from e

    if row is None:
        raise HTTPException(status_code=404, detail="Invite not found")
    if row["accepted_at"] is not None:
        raise HTTPException(status_code=409, detail="Invite already accepted")
    expires_at = row["expires_at"]
    if isinstance(expires_at, datetime):
        exp = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="Invite expired")

    email = (payload.email.strip().lower() or str(row["email"])).strip()
    if email != str(row["email"]).strip().lower():
        raise HTTPException(status_code=400, detail="Email does not match the invitation")

    existing = (
        await session.execute(
            text("SELECT id FROM users WHERE email = :email"),
            {"email": email},
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    org_id = str(row["org_id"])
    from core.tenant import set_tenant_context

    await set_tenant_context(session, org_id)
    user_id = str(uuid.uuid4())
    full_name = payload.full_name.strip() or str(row["full_name"] or "")
    try:
        await session.execute(
            text(
                """
                INSERT INTO users (id, email, password_hash, full_name, org_id, role)
                VALUES (:id, :email, :password_hash, :full_name, :org_id, :role)
                """
            ),
            {
                "id": user_id,
                "email": email,
                "password_hash": hash_password(payload.password),
                "full_name": full_name,
                "org_id": org_id,
                "role": str(row["role"]),
            },
        )
        await session.execute(
            text(
                """
                UPDATE org_invitations
                SET accepted_at = NOW()
                WHERE id = :id
                """
            ),
            {"id": row["id"]},
        )
    except SQLAlchemyError as e:
        await session.rollback()
        logger.warning("accept_invite_db_error", error=str(e))
        raise HTTPException(status_code=503, detail="Could not accept invite") from e

    await append_audit_log(
        session,
        event_type="org.invite.accepted",
        entity_type="user",
        entity_id=user_id,
        org_id=org_id,
        actor=email,
        payload={"invite_id": row["id"], "role": row["role"]},
    )

    org_res = await session.execute(
        text(
            """
            SELECT COALESCE(is_demo, FALSE) AS is_demo,
                   COALESCE(onboarding_complete, FALSE) AS onboarding_complete,
                   COALESCE(onboarding_step, 0) AS onboarding_step
            FROM organizations WHERE id = :id
            """
        ),
        {"id": org_id},
    )
    org = org_res.mappings().one_or_none() or {}
    user_row = {
        "id": user_id,
        "email": email,
        "org_id": org_id,
        "role": str(row["role"]),
        "is_demo": bool(org.get("is_demo", False)),
        "onboarding_complete": bool(org.get("onboarding_complete", False)),
        "onboarding_step": int(org.get("onboarding_step") or 0),
        "token_version": 1,
    }
    access = _token_for_db_user(user_row)
    refresh = await issue_refresh_token(
        session,
        user_id=user_id,
        refresh_ttl_days=REFRESH_TOKEN_EXPIRE_DAYS,
    )
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": _access_ttl_seconds(),
        "org_id": org_id,
        "role": str(row["role"]),
        "message": "Joined organisation.",
    }
