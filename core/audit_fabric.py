# core/audit_fabric.py — Durable append-only audit_log with hash chain (same-txn writes).

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from datetime import datetime, timezone
from typing import Any, Sequence

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import database_ready, engine

logger = structlog.get_logger()

# Advisory lock key — serialises hash-chain tail reads across connections.
_AUDIT_CHAIN_LOCK_KEY = 872_014_01

# v1 rows stay on the preimage compute_entry_hash has always used. v2 rows are a
# new chain: the first one for a tenant does not point at the v1 head.
HASH_VERSION_V1 = 1
HASH_VERSION_V2 = 2

# Domain tag mixed into the per-tenant v2 genesis prev_hash. Keeping it outside
# the row preimage means a v1 hash cannot be reused as the start of a v2 chain
# by rearranging fields.
V2_GENESIS_DOMAIN = "astra.audit.v2-genesis"


class AuditOrgContextError(RuntimeError):
    """The caller's transaction is not bound to the audit row's organisation.

    append_audit_log does not set app.current_org. The caller already has to
    bind the transaction (set_tenant_context / bind_writable_org). Setting the
    GUC here would let one write replace the tenant the rest of the transaction
    is judged against.
    """


class AuditChainLinkError(ValueError):
    """A v2 row refused to continue anything other than this tenant's v2 chain."""


# Open v2 tail only. v1 rows are a closed chain and must not become a predecessor.
# Index is (org_id, hash_version, created_at, id).
_ORG_TAIL_SQL = """
    SELECT head.hash, count(*) OVER () AS head_count
    FROM audit_log AS head
    WHERE head.org_id IS NOT DISTINCT FROM :org_id
      AND head.hash_version = 2
      AND NOT EXISTS (
        SELECT 1
        FROM audit_log AS child
        WHERE child.org_id IS NOT DISTINCT FROM head.org_id
          AND child.hash_version = 2
          AND child.prev_hash = head.hash
      )
    ORDER BY head.created_at DESC, head.id DESC
    LIMIT 1
"""


def canonical_payload_json(payload: dict[str, Any] | None) -> str:
    """
    The one canonical serialisation of an audit payload.

    Public because api/audit.py has to rebuild the exact preimage a row was hashed
    over. A second implementation of this would eventually disagree with this one
    and make untampered rows look tampered.
    """
    return json.dumps(payload or {}, default=str, sort_keys=True)


def compute_entry_hash(
    *,
    action: str,
    resource_type: str | None,
    resource_id: str | None,
    payload_json: str,
    prev_hash: str | None,
) -> str:
    """Legacy v1 preimage. Kept byte-for-byte so existing rows still verify.

    actor, org_id and created_at are deliberately absent: that is the gap v2
    closes. Do not add them here — a v1 row was not hashed over them.
    """
    material = "|".join(
        [
            action or "",
            resource_type or "",
            resource_id or "",
            payload_json,
            prev_hash or "",
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def length_prefixed(value: str) -> bytes:
    """One field: ASCII byte-count, a colon, then the UTF-8 bytes.

    The count is bytes, not characters, so a multi-byte code point cannot be
    re-cut into a neighbour field. ``a|b`` + ``c`` and ``a`` + ``b|c`` therefore
    cannot share a preimage the way a pipe join can.
    """
    raw = value.encode("utf-8")
    return str(len(raw)).encode("ascii") + b":" + raw


def length_prefixed_join(fields: Sequence[str]) -> bytes:
    """Concatenate length-prefixed fields. The encoding is injective."""
    return b"".join(length_prefixed(field) for field in fields)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def canonical_timestamp(moment: datetime) -> str:
    """UTC timestamp with a fixed 6-digit fraction.

    timestamptz stores microseconds. ``isoformat()`` omits the fraction when it
    is zero, so a value hashed as ``T00:00:00+00:00`` would not match the
    ``T00:00:00.000000+00:00`` a later read would produce. This form is what v2
    hashes and what a read back of that same instant canonicalises to.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def freeze_created_at(moment: datetime | None = None) -> tuple[datetime, str]:
    """Fix the instant that will be stored and the exact text that will be hashed.

    The driver binds a datetime (asyncpg rejects a timestamp string). The text
    is what goes into the preimage, and it is the canonical form of that same
    instant, so a later read hashes back to the same bytes.
    """
    moment = moment or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    moment = datetime(
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
        moment.microsecond,
        tzinfo=timezone.utc,
    )
    return moment, canonical_timestamp(moment)


def v2_genesis_prev_hash(org_id: str) -> str:
    """Prev-hash of the first v2 row for one organisation.

    SHA-256 over the length-prefixed pair (domain tag, org_id). It is not a row
    hash, and it is different for every tenant, so the new chain cannot be
    joined onto a v1 head or onto another tenant's v2 chain.
    """
    material = length_prefixed(V2_GENESIS_DOMAIN) + length_prefixed(org_id)
    return hashlib.sha256(material).hexdigest()


def canonical_v2_preimage(
    *,
    org_id: str,
    actor: str,
    created_at: str,
    action: str,
    resource_type: str | None,
    resource_id: str | None,
    payload_json: str,
    prev_hash: str,
) -> bytes:
    """v2 preimage. Field order is part of the chain contract.

    org_id, actor, created_at, action, resource_type, resource_id, payload, prev_hash.
    Missing resource fields encode as empty, matching the v1 treatment of NULL.
    ``created_at`` is the canonical timestamp text, not a datetime.
    """
    return length_prefixed_join(
        (
            org_id,
            actor,
            created_at,
            action or "",
            resource_type or "",
            resource_id or "",
            payload_json,
            prev_hash,
        )
    )


def v2_preimage_text(**kwargs: Any) -> str:
    """UTF-8 text of the v2 preimage, so a browser can hash the same bytes."""
    return canonical_v2_preimage(**kwargs).decode("utf-8")


def compute_entry_hash_v2(
    *,
    org_id: str,
    actor: str,
    created_at: str,
    action: str,
    resource_type: str | None,
    resource_id: str | None,
    payload_json: str,
    prev_hash: str,
) -> str:
    return hashlib.sha256(
        canonical_v2_preimage(
            org_id=org_id,
            actor=actor,
            created_at=created_at,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            payload_json=payload_json,
            prev_hash=prev_hash,
        )
    ).hexdigest()


async def _result_first(result: Any) -> Any:
    """Compat helper: real Result.first() vs AsyncMock returning awaitables."""
    first = getattr(result, "first", None)
    if first is None:
        return None
    row = first() if callable(first) else first
    if inspect.isawaitable(row):
        row = await row
    return row


async def _org_tail_hash(session: Any, org_id: str | None) -> str | None:
    """Return the canonical chain head and surface any immutable historic fork."""
    row = await _result_first(
        await session.execute(text(_ORG_TAIL_SQL), {"org_id": org_id})
    )
    if not row:
        return None
    try:
        head_count = int(row[1])
    except (IndexError, KeyError, TypeError):
        # Compatibility for lightweight test doubles that only return the hash.
        head_count = 1
    if head_count != 1:
        # Existing forks cannot be rewritten without violating append-only history.
        # The advisory lock prevents new forks; continue the newest deterministic
        # branch while preserving the orphaned branches for forensic inspection.
        logger.error(
            "audit_chain_multiple_heads",
            org_id=org_id,
            head_count=head_count,
        )
    return str(row[0]) if row[0] else None


class AuditFabric:
    """
    Append-only audit fabric backed by Postgres.

    Tail hash is loaded from the table on startup (not an empty in-memory deque)
    so the chain continues across process restarts. Never UPDATE or DELETE.
    """

    def __init__(self) -> None:
        self._tail_hash: str | None = None
        self._tail_loaded: bool = False
        self._lock = asyncio.Lock()

    async def load_tail(self, org_id: str | None = None) -> None:
        """Load one tenant's latest hash; fail-closed RLS forbids a global tail."""
        if not await database_ready():
            self._tail_hash = None
            self._tail_loaded = True
            logger.warning("audit_fabric_tail_skipped_db_unreachable")
            return
        if not org_id:
            self._tail_hash = None
            self._tail_loaded = True
            logger.info("audit_fabric_tail_deferred_until_tenant_bound")
            return
        try:
            async with engine.connect() as conn:
                await conn.execute(
                    text("SELECT set_config('app.current_org', :org_id, true)"),
                    {"org_id": org_id},
                )
                row = (
                    await conn.execute(
                        text(
                            """
                            SELECT hash FROM audit_log
                            WHERE org_id = :org_id
                              AND hash_version = 2
                            ORDER BY created_at DESC, id DESC
                            LIMIT 1
                            """
                        ),
                        {"org_id": org_id},
                    )
                ).first()
                self._tail_hash = str(row[0]) if row and row[0] else None
            self._tail_loaded = True
            logger.info(
                "audit_fabric_tail_loaded",
                has_tail=bool(self._tail_hash),
            )
        except Exception as e:
            self._tail_hash = None
            self._tail_loaded = True
            logger.warning("audit_fabric_tail_load_failed", error=str(e))

    def log(
        self,
        event_type: str,
        entity_type: str | None = None,
        entity_id: str | None = None,
        payload: dict[str, Any] | None = None,
        *,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        org_id: str | None = None,
        actor: str | None = None,
    ) -> None:
        """Standalone audit insert in its own transaction (reads/connectors without an open session)."""
        resolved_action = action or event_type
        resolved_type = resource_type if resource_type is not None else entity_type
        resolved_id = resource_id if resource_id is not None else entity_id
        entry = {
            "action": resolved_action,
            "resource_type": resolved_type,
            "resource_id": resolved_id,
            "payload": payload or {},
            "org_id": org_id or (payload or {}).get("org_id"),
            "actor": actor or (payload or {}).get("actor") or "system",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        logger.info("audit_fabric_log", action=resolved_action, resource_id=resolved_id)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("audit_fabric_no_event_loop", action=resolved_action)
            return
        loop.create_task(_persist_audit_entry_standalone(entry))

    async def total_events_async(self, org_id: str | None = None) -> int:
        if not await database_ready():
            return 0
        async with engine.connect() as conn:
            if org_id is None:
                result = await conn.execute(text("SELECT COUNT(*) FROM audit_log"))
            else:
                await conn.execute(
                    text("SELECT set_config('app.current_org', :org_id, true)"),
                    {"org_id": org_id},
                )
                result = await conn.execute(
                    text("SELECT COUNT(*) FROM audit_log WHERE org_id = :org_id"),
                    {"org_id": org_id},
                )
            n_db = result.scalar_one()
        return int(n_db)

    async def last_event_at_async(self, org_id: str | None = None) -> str | None:
        if not await database_ready():
            return None
        async with engine.connect() as conn:
            if org_id is None:
                result = await conn.execute(
                    text("SELECT created_at FROM audit_log ORDER BY created_at DESC, id DESC LIMIT 1")
                )
            else:
                await conn.execute(
                    text("SELECT set_config('app.current_org', :org_id, true)"),
                    {"org_id": org_id},
                )
                result = await conn.execute(
                    text(
                        "SELECT created_at FROM audit_log "
                        "WHERE org_id = :org_id ORDER BY created_at DESC, id DESC LIMIT 1"
                    ),
                    {"org_id": org_id},
                )
            row = result.first()
            if row is None:
                return None
            ts = row[0]
            return ts.isoformat() if hasattr(ts, "isoformat") else str(ts)


audit_fabric = AuditFabric()


async def _setting_value(result: Any) -> Any:
    scalar = getattr(result, "scalar", None)
    if scalar is None:
        return None
    value = scalar() if callable(scalar) else scalar
    if inspect.isawaitable(value):
        value = await value
    return value


async def _assert_org_context(session: Any, org_id: str) -> None:
    """Refuse the write unless this transaction is already bound to org_id."""
    result = await session.execute(text("SELECT current_setting('app.current_org', true)"))
    bound = str(await _setting_value(result) or "").strip()
    if bound != org_id:
        logger.warning(
            "audit_org_context_mismatch",
            bound_org=bound or None,
            audit_org=org_id,
        )
        raise AuditOrgContextError(
            f"app.current_org {bound!r} does not match audit organisation {org_id!r}"
        )


async def _assert_v2_predecessor(session: Any, org_id: str, prev_hash: str) -> None:
    """A pinned predecessor is the tenant genesis or a v2 row of this tenant."""
    if prev_hash == v2_genesis_prev_hash(org_id):
        return
    row = await _result_first(
        await session.execute(
            text(
                """
                SELECT hash_version
                FROM audit_log
                WHERE org_id IS NOT DISTINCT FROM :org_id
                  AND hash = :hash
                LIMIT 1
                """
            ),
            {"org_id": org_id, "hash": prev_hash},
        )
    )
    version: int | None = None
    if row is not None:
        try:
            version = int(row[0])
        except (TypeError, ValueError, IndexError):
            version = None
    if version != HASH_VERSION_V2:
        raise AuditChainLinkError(
            "v2 audit rows cannot link to a predecessor that is not a v2 row of this organisation"
        )


async def append_audit_log(
    session: AsyncSession,
    *,
    event_type: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    payload: dict[str, Any] | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    org_id: str | None = None,
    actor: str | None = None,
    prev_hash_override: str | None = None,
) -> str:
    """
    Insert one v2 audit row on the caller's session (same transaction as the mutation).

    The caller must already have bound ``app.current_org`` to ``org_id``. This
    function checks that binding and does not set it.

    Each organisation's v2 chain starts at ``v2_genesis_prev_hash(org_id)`` and
    never continues a v1 hash. ``created_at`` is fixed before the hash is
    computed and stored as that same instant. Returns the new hash.

    prev_hash_override pins the predecessor when the caller already has it (the
    .start hash of a start/complete pair). It must itself be a v2 hash of this
    organisation, or that organisation's v2 genesis. The tail query orders by
    created_at then UUID id; two inserts in one transaction share a timestamp,
    so the "latest" row is whichever UUID sorts higher — not the row just written.
    """
    resolved_action = action or event_type
    if not resolved_action:
        raise ValueError("action or event_type is required")
    resolved_type = resource_type if resource_type is not None else entity_type
    resolved_id = resource_id if resource_id is not None else entity_id
    payload_dict = payload or {}
    resolved_org = org_id or payload_dict.get("org_id") or payload_dict.get("organization_id")
    resolved_actor = actor or payload_dict.get("actor") or "system"
    payload_json = canonical_payload_json(payload_dict)
    if not resolved_org:
        raise ValueError("Audit events require an organisation id")
    resolved_org = str(resolved_org).strip()
    if not resolved_org:
        raise ValueError("Audit events require an organisation id")
    resolved_actor = str(resolved_actor)
    await _assert_org_context(session, resolved_org)

    # Serialise chain extension for this transaction (SELECT FOR UPDATE needs UPDATE priv).
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"),
        {"k": _AUDIT_CHAIN_LOCK_KEY},
    )
    if prev_hash_override:
        prev_hash = prev_hash_override
        await _assert_v2_predecessor(session, resolved_org, prev_hash)
    else:
        # No v2 row yet: start a fresh chain. Do not continue the v1 head.
        prev_hash = await _org_tail_hash(session, resolved_org)
        if prev_hash is None:
            prev_hash = v2_genesis_prev_hash(resolved_org)

    # Fixed before hashing. The row stores this instant, not a database now(),
    # so the clock cannot move between the hash and the insert.
    created_at, created_at_text = freeze_created_at()
    row_hash = compute_entry_hash_v2(
        org_id=resolved_org,
        actor=resolved_actor,
        created_at=created_at_text,
        action=resolved_action,
        resource_type=resolved_type,
        resource_id=resolved_id,
        payload_json=payload_json,
        prev_hash=prev_hash,
    )

    await session.execute(
        text(
            """
            INSERT INTO audit_log (
                org_id, actor, action, resource_type, resource_id,
                payload, hash, prev_hash, created_at, hash_version
            )
            VALUES (
                :org_id, :actor, :action, :resource_type, :resource_id,
                CAST(:payload AS jsonb), :hash, :prev_hash,
                :created_at, :hash_version
            )
            """
        ),
        {
            "org_id": resolved_org,
            "actor": resolved_actor,
            "action": resolved_action,
            "resource_type": resolved_type,
            "resource_id": resolved_id,
            "payload": payload_json,
            "hash": row_hash,
            "prev_hash": prev_hash,
            "created_at": created_at,
            "hash_version": HASH_VERSION_V2,
        },
    )
    audit_fabric._tail_hash = row_hash
    audit_fabric._tail_loaded = True
    return row_hash


async def _persist_audit_entry_standalone(entry: dict[str, Any]) -> None:
    """Own a transaction, bind its tenant, then append. The append asserts the bind."""
    if not await database_ready():
        logger.warning("audit_fabric_db_unreachable", action=entry.get("action"))
        return
    try:
        from db.session import async_session_factory

        org_id = str(entry.get("org_id") or "").strip()
        if not org_id:
            raise ValueError("Standalone audit events require an organisation id")
        payload = entry.get("payload")
        resource_type = entry.get("resource_type")
        resource_id = entry.get("resource_id")
        async with async_session_factory() as session:
            # This transaction has no caller to bind it. The GUC is set here,
            # and append_audit_log only checks that the bind matches the row.
            await session.execute(
                text("SELECT set_config('app.current_org', :org_id, true)"),
                {"org_id": org_id},
            )
            await append_audit_log(
                session,
                action=str(entry.get("action") or ""),
                resource_type=str(resource_type) if resource_type is not None else None,
                resource_id=str(resource_id) if resource_id is not None else None,
                payload=payload if isinstance(payload, dict) else {},
                org_id=org_id,
                actor=str(entry.get("actor") or "system"),
            )
            await session.commit()
    except Exception as e:
        logger.warning(
            "audit_fabric_persist_failed",
            error=str(e),
            action=entry.get("action"),
        )
