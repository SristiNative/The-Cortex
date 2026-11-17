#!/usr/bin/env python
"""Verify the closed v1 audit chain and the fresh v2 chain, per tenant.

v1 rows keep the legacy preimage and are not extended. The first v2 row of each
organisation uses a genesis prev_hash of

    SHA-256(length_prefix("astra.audit.v2-genesis") || length_prefix(org_id))

and later v2 rows link only to earlier v2 rows of that same organisation.
A v2 prev_hash that equals any non-v2 row hash is a break.

The process is read-only. It exits 0 when every checked chain holds, 1 when
any chain breaks, and 2 when it cannot read.

Connect as a role that can see the rows you want checked. A superuser or
BYPASSRLS role can scan every tenant. The application role is bound by RLS, so
pass --org (the script sets app.current_org for that one tenant and does not
widen it).

    PGHOST=localhost PGUSER=cortex PGPASSWORD=... PGDATABASE=cortex \\
        python scripts/verify_audit_chain.py

    python scripts/verify_audit_chain.py --org demo-org-001
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from urllib.parse import quote, unquote, urlparse

# Allow `python scripts/verify_audit_chain.py` from a checkout without an install.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.audit_verify import render_report, row_from_mapping, verify_rows  # noqa: E402

_SELECT = """
    SELECT id::text AS id,
           org_id,
           actor,
           action,
           resource_type,
           resource_id,
           payload,
           hash,
           prev_hash,
           created_at,
           hash_version
    FROM audit_log
    WHERE ($1::text IS NULL OR org_id = $1)
    ORDER BY org_id, created_at, id
"""


def _dsn_from_libpq() -> str | None:
    user = os.environ.get("PGUSER")
    if not user:
        return None
    host = os.environ.get("PGHOST", "localhost")
    port = os.environ.get("PGPORT", "5432")
    password = os.environ.get("PGPASSWORD", "")
    database = os.environ.get("PGDATABASE", "cortex")
    return (
        f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(database, safe='')}"
    )


def resolve_dsn(explicit: str | None) -> str:
    """Pick a DSN without echoing it. --dsn, then AUDIT_DATABASE_URL, then PG*, then DATABASE_URL."""
    raw = explicit or os.environ.get("AUDIT_DATABASE_URL") or _dsn_from_libpq()
    if not raw:
        raw = os.environ.get("DATABASE_URL", "")
    raw = raw.strip()
    if not raw:
        raise RuntimeError("set --dsn, AUDIT_DATABASE_URL, PGUSER, or DATABASE_URL")
    if raw.startswith("postgresql+asyncpg://"):
        raw = "postgresql://" + raw[len("postgresql+asyncpg://") :]
    # Password stays in the DSN only until _connect_kwargs splits it into
    # keywords. Callers must not log the returned string.
    return raw


def _connect_kwargs(dsn: str) -> dict[str, object]:
    parsed = urlparse(dsn)
    database = (parsed.path or "/cortex").lstrip("/") or "cortex"
    return {
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 5432,
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "database": database,
    }


async def _load_rows(dsn: str, org: str | None) -> list:
    import asyncpg

    conn = await asyncpg.connect(**_connect_kwargs(dsn))
    try:
        # A mistake below must not become a write. Custom GUCs are not writes.
        await conn.execute("SET default_transaction_read_only = on")
        # row_security=off does not reveal other tenants. For a non-bypass role
        # it turns the policy into an error. Superuser and BYPASSRLS already
        # skip RLS; everyone else must pass --org so the policy can match.
        bypass = bool(
            await conn.fetchval(
                """
                SELECT rolsuper OR rolbypassrls
                FROM pg_roles
                WHERE rolname = current_user
                """
            )
        )
        if org is None and not bypass:
            raise PermissionError(
                "this connection is subject to tenant RLS; "
                "pass --org or connect as a superuser or BYPASSRLS role"
            )
        async with conn.transaction(readonly=True):
            if org is not None:
                await conn.execute("SELECT set_config('app.current_org', $1, true)", org)
            records = await conn.fetch(_SELECT, org)
        return [row_from_mapping(record) for record in records]
    finally:
        await conn.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Verify each tenant's closed v1 audit chain and its v2 chain "
            "(which starts at a per-tenant genesis and does not link to v1)."
        )
    )
    parser.add_argument(
        "--org",
        default=None,
        help="Check only this organisation. Required for a role that cannot bypass RLS.",
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="Postgres DSN. Defaults to AUDIT_DATABASE_URL, then libpq PG* vars, then DATABASE_URL.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        dsn = resolve_dsn(args.dsn)
        rows = asyncio.run(_load_rows(dsn, args.org))
    except PermissionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 2
    report = verify_rows(rows, only_org=args.org)
    sys.stdout.write(render_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
