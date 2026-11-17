# tests/db_tokens.py — Mint an access token that matches a users row.
#
# Claim-only JWTs (no ``tv``, or an org/role taken from the token) are rejected.
# Tests that used to sign a synthetic principal insert the user and send ``tv``.

from __future__ import annotations

import os

import psycopg2
from psycopg2.errors import UniqueViolation

from core.security import create_access_token


def _connect() -> psycopg2.extensions.connection:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return psycopg2.connect(dsn)


def ensure_access_token(
    *,
    user_id: str,
    org_id: str,
    role: str = "ADMIN",
    email: str | None = None,
    token_version: int = 1,
) -> str:
    """Insert the org and user if needed and return a JWT the API will accept."""
    preferred = email or f"{user_id}@learners.example"
    stored_email = _upsert_user(
        user_id=user_id,
        org_id=org_id,
        role=role,
        email=preferred,
        token_version=token_version,
    )
    return create_access_token(
        {
            "sub": user_id,
            "email": stored_email,
            "org_id": org_id,
            "role": role,
            "tv": token_version,
            "onboarding_complete": True,
            "onboarding_step": 5,
        }
    )


def _upsert_user(
    *,
    user_id: str,
    org_id: str,
    role: str,
    email: str,
    token_version: int,
) -> str:
    candidates = [email, f"{user_id}@learners.example"]
    last_error: Exception | None = None
    conn = _connect()
    try:
        # Autocommit so a unique-email miss does not abort the next insert.
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.current_org', %s, false)", (org_id,))
            cur.fetchone()
            cur.execute(
                """
                INSERT INTO organizations (id, name, jurisdiction, purpose_tags)
                VALUES (%s, %s, 'EU', '[]'::jsonb)
                ON CONFLICT (id) DO NOTHING
                """,
                (org_id, org_id),
            )
            for candidate in candidates:
                try:
                    cur.execute(
                        """
                        INSERT INTO users (
                            id, email, password_hash, full_name, org_id, role,
                            is_active, token_version
                        ) VALUES (%s, %s, %s, '', %s, %s, TRUE, %s)
                        ON CONFLICT (id) DO UPDATE SET
                            email = EXCLUDED.email,
                            org_id = EXCLUDED.org_id,
                            role = EXCLUDED.role,
                            is_active = TRUE,
                            token_version = EXCLUDED.token_version
                        """,
                        (user_id, candidate, "not-used", org_id, role, token_version),
                    )
                    return candidate
                except UniqueViolation as exc:
                    last_error = exc
                    continue
    finally:
        conn.close()
    raise RuntimeError(f"could not insert user {user_id}") from last_error
