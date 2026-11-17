# core/security.py — JWT auth, token versioning, async principal resolution, API keys.

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import bcrypt
import jwt
import structlog
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import InvalidTokenError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.burned_dev_secrets import BURNED_DEV_SECRETS, DEV_JWT_PLACEHOLDER
from core.canonical_roles import normalize_canonical_role
from core.environment import is_production_environment, non_production_flag_enabled
from core.tenant import SYNTHETIC_DEMO_ORG_ID, set_tenant_context
from db.deps import get_db

logger = structlog.get_logger()

# The literal lives in the denylist module so this file does not repeat a burned value.
_DEV_SECRET_DEFAULT = DEV_JWT_PLACEHOLDER  # nosec B105


def _dev_secret_opt_in() -> bool:
    return os.getenv("CORTEX_TESTING", "").lower() in ("1", "true", "yes") or os.getenv(
        "CORTEX_ALLOW_DEV_JWT_SECRET", ""
    ).lower() in ("1", "true", "yes")


_configured_secret = (os.getenv("JWT_SECRET") or os.getenv("CORTEX_SECRET_KEY") or "").strip()
if is_production_environment() and (
    not _configured_secret or _configured_secret in BURNED_DEV_SECRETS
):
    # A published dev key in production lets anyone mint a token for any org_id.
    # RLS binds app.current_org from that claim, so the same key defeats tenant
    # isolation. Opt-in flags do not apply here: production has no dev key.
    raise RuntimeError(
        "Refusing to start in production: JWT_SECRET (or CORTEX_SECRET_KEY) "
        "is missing or matches a known development value."
    )
if not _configured_secret and not _dev_secret_opt_in():
    # Fail closed rather than fall back to a key that ships in this repo. That key
    # lets anyone mint a token for any org_id, and because RLS binds app.current_org
    # from that claim, forged tokens defeat tenant isolation as well as authentication.
    raise RuntimeError(
        "JWT_SECRET (or CORTEX_SECRET_KEY) must be set. "
        "For local development only, set CORTEX_ALLOW_DEV_JWT_SECRET=1 to accept the "
        "insecure built-in key."
    )

SECRET_KEY = _configured_secret or _DEV_SECRET_DEFAULT
ALGORITHM = "HS256"
# Stolen access tokens should die quickly. Refresh is the renewal path, so the
# default stays at or under 15 minutes unless an operator sets a shorter TTL.
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15"))
REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))

if SECRET_KEY == _DEV_SECRET_DEFAULT:
    logger.warning(
        "jwt_secret_default",
        message="Using the built-in dev JWT key — tokens are forgeable. Never enable this outside local dev.",
    )


http_bearer_optional = HTTPBearer(auto_error=False)


def _demo_users_enabled() -> bool:
    return non_production_flag_enabled("CORTEX_ENABLE_DEMO_USERS", allow_testing=True)


# These accounts authenticate against password hashes committed to this repo, and the
# plaintext is published in README/tests — so they are a standing credential unless
# explicitly opted in. Off by default; DEMO_USERS is empty in a default deployment.
_DEMO_USER_SEED: dict[str, dict[str, Any]] = {
    "ciso@astralabs.com": {
        "name": "Group CISO",
        "email": "ciso@astralabs.com",
        "role": "ciso",
        "hashed_password": "$2b$12$Dd2gDvE6wOyJHfCXF75f4eY2eUGVtXX7LPS1VkENlmBRcftj2F/XO",  # nosemgrep
        "entity": "AstraLabs Group",
    },
    "dpo@astralabs.com": {
        "name": "Group DPO",
        "email": "dpo@astralabs.com",
        "role": "dpo",
        "hashed_password": "$2b$12$fFcbjpxlNEYBmZQDpauZ5eDSGyM59Ns3MjPR5qChIKuTCG/TAU3r6",  # nosemgrep
        "entity": "AstraLabs Group",
    },
    "auditor@astralabs.com": {
        "name": "External Auditor",
        "email": "auditor@astralabs.com",
        "role": "auditor",
        "hashed_password": "$2b$12$LQRVBphdxYL4M72FGLHBj.1FmlYRh9E55avcD8icbCWiGo6tgEiWK",  # nosemgrep
        "entity": "External",
    },
}

DEMO_USERS: dict[str, dict[str, Any]] = _DEMO_USER_SEED if _demo_users_enabled() else {}


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


def create_access_token(data: dict[str, Any], expires_minutes: int | None = None) -> str:
    minutes = expires_minutes if expires_minutes is not None else ACCESS_TOKEN_EXPIRE_MINUTES
    expire = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return str(jwt.encode({**data, "exp": expire}, SECRET_KEY, algorithm=ALGORITHM))


def _unauthorized(detail: str = "Invalid or expired token") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def _reject_query_credentials(request: Request) -> None:
    """Query-string tokens leak through access logs, browser history, and Referer."""
    if "token" in request.query_params:
        raise _unauthorized()


def _synthetic_demo_principal(sub: str) -> dict[str, Any]:
    """Opt-in in-memory account. Org is the sandbox, never a claim and never a real tenant."""
    user = DEMO_USERS[sub]
    demo_role = normalize_canonical_role(user["role"])
    return {
        "sub": sub,
        "user_id": sub,
        "email": sub,
        "role": demo_role.value,
        "canonical_role": demo_role.value,
        "org_id": SYNTHETIC_DEMO_ORG_ID,
        "name": user["name"],
        "entity": user["entity"],
        "is_demo": True,
        "onboarding_complete": True,
        "onboarding_step": 5,
    }


async def decode_access_token_async(session: AsyncSession, token: str) -> dict[str, Any]:
    """Validate a JWT.

    For a row in ``users``, organisation, role, active flag and token version
    come from the database. A demo-flagged organisation sets ``is_demo`` on the
    token, but that claim must not skip the version or active-user check, and
    it must not let the token name a different organisation. Tokens with no
    ``tv`` claim are rejected. In-memory ``DEMO_USERS`` (explicit opt-in, no
    users row) are pinned to the read-only sandbox org.
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except InvalidTokenError:
        raise _unauthorized() from None

    sub = payload.get("sub")
    if isinstance(sub, str) and sub in DEMO_USERS:
        claimed_org = payload.get("org_id")
        if claimed_org is not None and str(claimed_org) != SYNTHETIC_DEMO_ORG_ID:
            raise _unauthorized()
        return _synthetic_demo_principal(sub)

    if not isinstance(sub, str) or not sub:
        raise _unauthorized()

    row = (
        await session.execute(
            text(
                """
                SELECT id::text AS id,
                       email::text AS email,
                       role::text AS role,
                       org_id::text AS org_id,
                       COALESCE(full_name, '') AS full_name,
                       COALESCE(token_version, 1) AS token_version,
                       COALESCE(is_active, TRUE) AS is_active
                FROM users
                WHERE id = :id
                """
            ),
            {"id": sub},
        )
    ).mappings().one_or_none()
    if row is None or not bool(row["is_active"]):
        raise _unauthorized()

    tv = payload.get("tv")
    if tv is None:
        raise _unauthorized()
    try:
        presented = int(tv)
    except (TypeError, ValueError):
        raise _unauthorized() from None
    if presented != int(row["token_version"]):
        raise _unauthorized("Session invalidated — sign in again")

    db_org = str(row["org_id"] or "")
    claimed_org = payload.get("org_id")
    if not db_org or claimed_org is None or str(claimed_org) != db_org:
        raise _unauthorized()

    db_role = normalize_canonical_role(str(row["role"]) if row["role"] is not None else None)
    claimed_role = payload.get("role")
    if claimed_role is not None and normalize_canonical_role(str(claimed_role)) != db_role:
        raise _unauthorized()

    await set_tenant_context(session, db_org)
    org = (
        await session.execute(
            text(
                """
                SELECT COALESCE(is_demo, FALSE) AS is_demo,
                       COALESCE(onboarding_complete, FALSE) AS onboarding_complete,
                       COALESCE(onboarding_step, 0) AS onboarding_step,
                       COALESCE(name, '') AS name
                FROM organizations
                WHERE id = :id
                """
            ),
            {"id": db_org},
        )
    ).mappings().one_or_none()
    org_flags = dict(org) if org is not None else {}
    full_name = str(row["full_name"] or "").strip()
    return {
        "sub": str(row["id"]),
        "user_id": str(row["id"]),
        "email": str(row["email"] or ""),
        "role": db_role.value,
        "canonical_role": db_role.value,
        "org_id": db_org,
        "name": full_name or str(row["email"] or ""),
        "entity": str(org_flags.get("name") or db_org),
        "is_demo": bool(org_flags.get("is_demo", False)),
        "onboarding_complete": bool(org_flags.get("onboarding_complete", False)),
        "onboarding_step": int(org_flags.get("onboarding_step") or 0),
    }


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_db),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(http_bearer_optional),
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
) -> dict[str, Any]:
    """Bearer JWT (with token_version) or ``X-API-Key`` for service-to-service calls."""
    _reject_query_credentials(request)
    if x_api_key:
        from core.api_key_service import resolve_api_key_principal

        principal = await resolve_api_key_principal(session, x_api_key)
    elif not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    else:
        principal = await decode_access_token_async(session, credentials.credentials)

    # Bind RLS to JWT/API-key org for this transaction (demo re-bind happens via bind_scoped_org).
    org_id = str(principal.get("org_id") or "").strip()
    if org_id:
        await set_tenant_context(session, org_id)
    request.state.rate_limit_principal = principal
    return principal


def _bearer_header(request: Request) -> str:
    _reject_query_credentials(request)
    auth = request.headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        token = auth[7:].strip()
        if token:
            return token
    raise _unauthorized()


async def _principal_from_bearer(request: Request, session: AsyncSession) -> dict[str, Any]:
    principal = await decode_access_token_async(session, _bearer_header(request))
    org_id = str(principal.get("org_id") or "").strip()
    if org_id:
        await set_tenant_context(session, org_id)
    request.state.rate_limit_principal = principal
    return principal


async def get_current_user_query_or_header(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Header-only auth. The historical ``token`` query argument is not accepted."""
    return await _principal_from_bearer(request, session)


async def get_current_user_stream(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """SSE auth via ``Authorization: Bearer``. ``?token=`` is rejected."""
    return await _principal_from_bearer(request, session)


async def get_current_user_optional(
    request: Request,
    session: AsyncSession = Depends(get_db),
    token_header: Optional[str] = Header(None, alias="Authorization"),
) -> dict[str, Any]:
    _reject_query_credentials(request)
    token: Optional[str] = None
    if token_header and token_header.startswith("Bearer "):
        token = token_header.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    principal = await decode_access_token_async(session, token)
    org_id = str(principal.get("org_id") or "").strip()
    if org_id:
        await set_tenant_context(session, org_id)
    request.state.rate_limit_principal = principal
    return principal
