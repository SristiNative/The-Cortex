# core/sessions.py — Revoke every session for one user.
#
# Logout and password reset (S-04) must share this helper. A second copy of the
# token_version bump will drift, and an access token that skips the bump stays
# valid until it expires.

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.refresh_tokens import revoke_all_refresh_for_user


async def revoke_all_sessions(session: AsyncSession, user_id: str) -> int | None:
    """End every session for ``user_id``.

    Increments ``users.token_version`` so previously issued access tokens fail
    the ``tv`` check, and revokes every refresh token so another device cannot
    mint a replacement. Does not commit; the caller owns the transaction.

    Returns the new token version, or ``None`` when no users row matches.
    """
    new_version = (
        await session.execute(
            text(
                """
                UPDATE users
                SET token_version = token_version + 1,
                    updated_at = NOW()
                WHERE id = :id
                RETURNING token_version
                """
            ),
            {"id": user_id},
        )
    ).scalar_one_or_none()
    # Refresh rows are not RLS-scoped. Revoke them even when the users update
    # matched nothing so a stale id cannot keep minting tokens.
    await revoke_all_refresh_for_user(session, user_id)
    if new_version is None:
        return None
    return int(new_version)
