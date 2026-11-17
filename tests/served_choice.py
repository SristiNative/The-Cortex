"""Map a canonical choice id to the opaque id this attempt serves.

Learning API tests used to submit the content id directly. The browser now
receives only the per-attempt HMAC id, and grading still resolves that back
to the canonical choice. These helpers do the same resolution the server does.
"""

from __future__ import annotations

from sqlalchemy import text

from core.agents.option_order import (
    canonical_content_id,
    opaque_choice_id,
    presentation_seed,
)
from core.tenant import set_tenant_context
from db.session import async_session_factory


async def served_choice_id(
    org_id: str,
    session_id: str,
    stage: str,
    canonical: str,
) -> str:
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        seed = (
            await session.execute(
                text(
                    """
                    SELECT option_order_seed
                    FROM scenario_sessions
                    WHERE id = CAST(:id AS uuid)
                    """
                ),
                {"id": session_id},
            )
        ).scalar()
    return opaque_choice_id(
        seed=presentation_seed(None if seed is None else str(seed), session_id),
        stage=stage,
        canonical_id=canonical_content_id(canonical),
    )
