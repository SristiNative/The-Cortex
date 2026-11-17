# core/password_reset.py — Admin-issued, single-use password reset tokens.
#
# Delivery is the link itself (Settings, or scripts/issue_password_reset.py).
# SMTP is deferred to 1.2, so this module never sends mail and never logs the
# token, a prefix, or the link. Only the SHA-256 hash is stored.

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.audit_fabric import append_audit_log
from core.auth_opaque import hash_opaque_token
from core.security import hash_password
from core.sessions import revoke_all_sessions

logger = structlog.get_logger()

_DEFAULT_TTL_MINUTES = 60
_MAX_TTL_MINUTES = 24 * 60


class PasswordResetError(Exception):
    """A reset could not be issued or redeemed. ``status_code`` is the HTTP mapping."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, repr=False)
class IssuedResetLink:
    """Hand the ``reset_path`` to the admin once. ``repr`` omits it so a log of the object is safe."""

    user_id: str
    org_id: str
    reset_path: str
    expires_at: datetime
    ttl_minutes: int

    def __repr__(self) -> str:
        return (
            f"IssuedResetLink(user_id={self.user_id!r}, org_id={self.org_id!r}, "
            f"ttl_minutes={self.ttl_minutes!r})"
        )


def password_reset_ttl() -> tuple[int, timedelta]:
    """Minutes until a new link expires. Invalid values fall back to 60."""
    raw = os.getenv("CORTEX_PASSWORD_RESET_TTL_MINUTES", str(_DEFAULT_TTL_MINUTES)).strip()
    try:
        minutes = int(raw)
    except ValueError:
        minutes = _DEFAULT_TTL_MINUTES
    if minutes < 1 or minutes > _MAX_TTL_MINUTES:
        minutes = _DEFAULT_TTL_MINUTES
    return minutes, timedelta(minutes=minutes)


def _reset_path(raw: str) -> str:
    # Fragment, not a query string: proxies log the request target, and the
    # fragment is never sent to the API.
    return f"/reset-password#token={raw}"


async def issue_reset_token(
    session: AsyncSession, user_id: str
) -> tuple[str, datetime, int]:
    """Invalidate unused links for ``user_id`` and store a new hash.

    Returns the raw secret, the stored expiry, and the TTL in minutes.
    The secret is not logged.
    """
    await session.execute(
        text("SELECT id FROM users WHERE id = :uid FOR UPDATE"),
        {"uid": user_id},
    )
    await session.execute(
        text("DELETE FROM password_reset_tokens WHERE user_id = :uid AND used_at IS NULL"),
        {"uid": user_id},
    )
    raw = secrets.token_urlsafe(32)
    minutes, ttl = password_reset_ttl()
    expires_at = datetime.now(timezone.utc) + ttl
    await session.execute(
        text(
            """
            INSERT INTO password_reset_tokens (user_id, token_hash, expires_at)
            VALUES (:uid, :th, :exp)
            """
        ),
        {"uid": user_id, "th": hash_opaque_token(raw), "exp": expires_at},
    )
    return raw, expires_at, minutes


async def consume_reset_token(session: AsyncSession, raw: str) -> str | None:
    """Mark one unused, unexpired token used and return its user id."""
    token_hash = hash_opaque_token(raw.strip())
    row = (
        await session.execute(
            text(
                """
                SELECT id, user_id::text AS user_id, expires_at, used_at
                FROM password_reset_tokens
                WHERE token_hash = :th
                FOR UPDATE
                """
            ),
            {"th": token_hash},
        )
    ).mappings().first()
    if row is None or row["used_at"] is not None:
        return None
    expires_at: datetime = row["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < datetime.now(timezone.utc):
        return None
    await session.execute(
        text("UPDATE password_reset_tokens SET used_at = NOW() WHERE id = :id"),
        {"id": row["id"]},
    )
    return str(row["user_id"])


async def _write_reset_audit(
    session: AsyncSession,
    *,
    org_id: str,
    actor: str,
    user_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """Bind the target user's organisation on this session, then append.

    Same rule as login audit (``_append_login_audit``): the write has no
    authenticated tenant of its own on the redeem path, and the admin-issue
    path must record the target user's org even if the caller was bound to
    something else. ``append_audit_log`` will only check ``app.current_org``
    (S-07) and will not set it. The import is local so the bind is the
    ``core.tenant.set_tenant_context`` used by the rest of auth.
    """
    from core.tenant import set_tenant_context

    await set_tenant_context(session, org_id)
    await append_audit_log(
        session,
        event_type=event_type,
        entity_type="user",
        entity_id=user_id,
        org_id=org_id,
        actor=actor,
        payload=payload,
    )


async def issue_admin_reset(
    session: AsyncSession,
    *,
    actor_org_id: str,
    actor: str,
    target_user_id: str,
) -> IssuedResetLink:
    """Issue a link for an active user in ``actor_org_id``. Other orgs are not found."""
    org_id = actor_org_id.strip()
    user_id = target_user_id.strip()
    if not org_id or not user_id:
        raise PasswordResetError("User not found", 404)
    target = (
        await session.execute(
            text(
                """
                SELECT id::text AS id, email::text AS email
                FROM users
                WHERE id = :id AND org_id = :org_id AND is_active = TRUE
                """
            ),
            {"id": user_id, "org_id": org_id},
        )
    ).mappings().first()
    if target is None:
        raise PasswordResetError("User not found", 404)

    raw, expires_at, minutes = await issue_reset_token(session, user_id)
    await _write_reset_audit(
        session,
        org_id=org_id,
        actor=actor or user_id,
        user_id=user_id,
        event_type="auth.password_reset.issued",
        payload={"delivery": "admin_link", "ttl_minutes": minutes},
    )
    logger.info(
        "password_reset_issued",
        user_id=user_id,
        org_id=org_id,
        ttl_minutes=minutes,
    )
    return IssuedResetLink(
        user_id=user_id,
        org_id=org_id,
        reset_path=_reset_path(raw),
        expires_at=expires_at,
        ttl_minutes=minutes,
    )


async def complete_password_reset(
    session: AsyncSession,
    raw_token: str,
    new_password: str,
) -> str:
    """Set the password and end every session. Returns the user id.

    ``token_version`` moves only inside ``revoke_all_sessions``. The same
    update clears ``failed_login_attempts`` and ``locked_until``: a reset is
    how a locked account gets back in, and the new password must not still
    be refused for the rest of the lock window.
    """
    if len(new_password) < 8:
        raise PasswordResetError("Password must be at least 8 characters", 400)
    user_id = await consume_reset_token(session, raw_token)
    if user_id is None:
        raise PasswordResetError("Invalid or expired reset token", 400)

    await session.execute(
        text("SELECT id FROM users WHERE id = :id FOR UPDATE"),
        {"id": user_id},
    )
    org_id = (
        await session.execute(
            text(
                """
                UPDATE users
                SET password_hash = :ph,
                    failed_login_attempts = 0,
                    locked_until = NULL,
                    updated_at = NOW()
                WHERE id = :id AND is_active = TRUE
                RETURNING org_id::text
                """
            ),
            {"ph": hash_password(new_password), "id": user_id},
        )
    ).scalar_one_or_none()
    if not org_id:
        raise PasswordResetError("Invalid or expired reset token", 400)

    new_version = await revoke_all_sessions(session, user_id)
    if new_version is None:
        raise PasswordResetError("Invalid or expired reset token", 400)

    email = (
        await session.execute(
            text("SELECT email::text FROM users WHERE id = :id"),
            {"id": user_id},
        )
    ).scalar_one_or_none()
    await _write_reset_audit(
        session,
        org_id=str(org_id),
        actor=str(email or user_id),
        user_id=user_id,
        event_type="auth.password_reset",
        payload={"delivery": "admin_link"},
    )
    logger.info("password_reset_completed", user_id=user_id, org_id=str(org_id))
    return user_id
