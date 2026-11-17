#!/usr/bin/env python3
# Issue a single-use password reset link for a user in an administrator's organisation.
#
# No email is sent. SMTP delivery is deferred to 1.2. The link is printed to
# stdout and nowhere else — do not redirect stdout into a log.

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        description=(
            "Issue a single-use password reset link. No email is sent; "
            "SMTP is deferred to 1.2. The link is printed to stdout only."
        )
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = _parser()
    parser.add_argument("--admin-email", required=True, help="Active administrator in the user's organisation")
    parser.add_argument("--user-email", required=True, help="User who will redeem the link")
    return parser


async def _issue(admin_email: str, user_email: str) -> int:
    import structlog
    from sqlalchemy import text

    from core.password_reset import PasswordResetError, issue_admin_reset
    from core.rbac import Permission, user_has_permission
    from db.session import async_session_factory

    # Keep the secret on stdout. Application logs go to stderr.
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))

    async with async_session_factory() as session:
        try:
            admin = (
                await session.execute(
                    text(
                        """
                        SELECT id::text AS id, email::text AS email, org_id::text AS org_id,
                               role::text AS role, COALESCE(is_active, TRUE) AS is_active
                        FROM users
                        WHERE lower(email) = lower(:email)
                        """
                    ),
                    {"email": admin_email.strip()},
                )
            ).mappings().first()
            if admin is None or not bool(admin["is_active"]) or not admin["org_id"]:
                print("Administrator access is required.", file=sys.stderr)
                await session.rollback()
                return 1
            if not user_has_permission({"role": admin["role"]}, Permission.access_settings):
                print("Administrator access is required.", file=sys.stderr)
                await session.rollback()
                return 1

            target_id = (
                await session.execute(
                    text(
                        """
                        SELECT id::text
                        FROM users
                        WHERE lower(email) = lower(:email)
                          AND org_id = :org_id
                          AND is_active = TRUE
                        """
                    ),
                    {"email": user_email.strip(), "org_id": admin["org_id"]},
                )
            ).scalar_one_or_none()
            if target_id is None:
                print("User not found.", file=sys.stderr)
                await session.rollback()
                return 1

            issued = await issue_admin_reset(
                session,
                actor_org_id=str(admin["org_id"]),
                actor=str(admin["email"]),
                target_user_id=str(target_id),
            )
            await session.commit()
        except PasswordResetError as exc:
            await session.rollback()
            print(str(exc), file=sys.stderr)
            return 1
        except Exception:
            await session.rollback()
            print("Password reset link could not be issued.", file=sys.stderr)
            return 1

    print(f"reset_path={issued.reset_path}")
    print(f"expires_at={issued.expires_at.isoformat()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if not os.getenv("DATABASE_URL"):
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 1
    return asyncio.run(_issue(args.admin_email, args.user_email))


if __name__ == "__main__":
    sys.exit(main())
