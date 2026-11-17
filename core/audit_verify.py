# core/audit_verify.py — Read-only check of the closed v1 chain and the open v2 chain.
#
# v1 and v2 are not one chain. v1 is whatever was hashed before hash_version 2
# existed. v2 starts at a per-tenant genesis (see v2_genesis_prev_hash) and must
# not use a v1 row's hash as prev_hash. This module only looks at rows it is
# given; the CLI is what reads them.

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Sequence

from core.audit_fabric import (
    HASH_VERSION_V1,
    HASH_VERSION_V2,
    canonical_payload_json,
    canonical_timestamp,
    compute_entry_hash,
    compute_entry_hash_v2,
    v2_genesis_prev_hash,
)


@dataclass(frozen=True)
class AuditRow:
    """One audit_log row, already loaded. Timestamps stay as datetimes."""

    id: str
    org_id: str | None
    actor: str | None
    action: str
    resource_type: str | None
    resource_id: str | None
    payload: dict[str, Any]
    hash: str
    prev_hash: str | None
    created_at: datetime | None
    hash_version: int


@dataclass
class ChainStatus:
    org_id: str | None
    version: int
    ok: bool
    row_count: int
    head: str | None = None
    genesis: str | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def org_label(self) -> str:
        return self.org_id if self.org_id is not None else "<none>"


@dataclass
class VerifyReport:
    chains: list[ChainStatus]

    @property
    def ok(self) -> bool:
        return all(chain.ok for chain in self.chains)


def payload_dict(value: Any) -> dict[str, Any]:
    """jsonb arrives as a dict or as text, depending on the driver."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def row_from_mapping(record: Mapping[str, Any]) -> AuditRow:
    created = record["created_at"]
    if created is not None and not isinstance(created, datetime):
        created = None
    return AuditRow(
        id=str(record["id"]),
        org_id=None if record["org_id"] is None else str(record["org_id"]),
        actor=None if record["actor"] is None else str(record["actor"]),
        action=str(record["action"] or ""),
        resource_type=record["resource_type"],
        resource_id=record["resource_id"],
        payload=payload_dict(record["payload"]),
        hash=str(record["hash"]),
        prev_hash=None if record["prev_hash"] is None else str(record["prev_hash"]),
        created_at=created,
        hash_version=int(record["hash_version"]),
    )


def _expected_hash(row: AuditRow) -> str:
    payload_json = canonical_payload_json(row.payload)
    if row.hash_version == HASH_VERSION_V2:
        if row.created_at is None:
            raise ValueError(f"v2 row {row.id} has no created_at")
        return compute_entry_hash_v2(
            org_id=row.org_id or "",
            actor="" if row.actor is None else row.actor,
            created_at=canonical_timestamp(row.created_at),
            action=row.action,
            resource_type=row.resource_type,
            resource_id=row.resource_id,
            payload_json=payload_json,
            prev_hash=row.prev_hash or "",
        )
    return compute_entry_hash(
        action=row.action,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        payload_json=payload_json,
        prev_hash=row.prev_hash,
    )


def _link_errors(
    rows: Sequence[AuditRow],
    *,
    version: int,
    genesis_prev: str | None,
) -> tuple[list[str], str | None]:
    """Walk one version as its own chain. Returns errors and the head hash."""
    errors: list[str] = []
    by_hash: dict[str, AuditRow] = {}
    for row in rows:
        if row.hash in by_hash:
            errors.append(f"duplicate hash id={row.id} version={version}")
        else:
            by_hash[row.hash] = row

    next_of: dict[str, str] = {}
    genesis_ids: list[str] = []
    for row in rows:
        prev = row.prev_hash or ""
        is_genesis = (version == HASH_VERSION_V1 and prev == "") or (
            version == HASH_VERSION_V2 and genesis_prev is not None and prev == genesis_prev
        )
        if is_genesis:
            genesis_ids.append(row.id)
            continue
        if prev not in by_hash:
            errors.append(f"broken link id={row.id} version={version}")
            continue
        if prev in next_of:
            errors.append(f"fork after {prev} version={version}")
        else:
            next_of[prev] = row.hash

    if rows and len(genesis_ids) != 1:
        errors.append(f"expected one v{version} genesis, found {len(genesis_ids)}")

    head: str | None = None
    if len(genesis_ids) == 1:
        start = next(row for row in rows if row.id == genesis_ids[0])
        seen = {start.hash}
        cursor = start.hash
        while cursor in next_of:
            cursor = next_of[cursor]
            if cursor in seen:
                errors.append(f"cycle in v{version}")
                break
            seen.add(cursor)
        if len(seen) != len({row.hash for row in rows}):
            errors.append(f"v{version} rows are not all on the genesis chain")
        heads = [row.hash for row in rows if row.hash not in next_of and row.hash in seen]
        if len(heads) == 1:
            head = heads[0]
    return errors, head


def verify_rows(rows: Sequence[AuditRow], *, only_org: str | None = None) -> VerifyReport:
    """Verify each tenant's v1 chain and v2 chain independently."""
    grouped: dict[str | None, list[AuditRow]] = {}
    for row in rows:
        grouped.setdefault(row.org_id, []).append(row)
    if only_org is not None and only_org not in grouped:
        grouped[only_org] = []

    non_v2_hashes = {row.hash for row in rows if row.hash_version != HASH_VERSION_V2}
    chains: list[ChainStatus] = []
    for org_id in sorted(grouped, key=lambda value: value or ""):
        org_rows = grouped[org_id]
        unknown = [row for row in org_rows if row.hash_version not in (HASH_VERSION_V1, HASH_VERSION_V2)]
        if unknown:
            chains.append(
                ChainStatus(
                    org_id=org_id,
                    version=0,
                    ok=False,
                    row_count=len(unknown),
                    errors=[f"unsupported hash_version on id={row.id}" for row in unknown],
                )
            )

        v1_rows = [row for row in org_rows if row.hash_version == HASH_VERSION_V1]
        v1_errors: list[str] = []
        for row in v1_rows:
            if _expected_hash(row) != row.hash:
                v1_errors.append(f"hash mismatch id={row.id} version=1")
        link_errors, v1_head = _link_errors(v1_rows, version=HASH_VERSION_V1, genesis_prev=None)
        v1_errors.extend(link_errors)
        chains.append(
            ChainStatus(
                org_id=org_id,
                version=HASH_VERSION_V1,
                ok=not v1_errors,
                row_count=len(v1_rows),
                head=v1_head,
                errors=v1_errors,
            )
        )

        v2_rows = [row for row in org_rows if row.hash_version == HASH_VERSION_V2]
        genesis = v2_genesis_prev_hash(org_id) if org_id else None
        v2_errors: list[str] = []
        if v2_rows and not org_id:
            v2_errors.append("v2 rows require an organisation id")
        for row in v2_rows:
            if row.prev_hash and row.prev_hash in non_v2_hashes:
                v2_errors.append(f"v2 row {row.id} links to a v1 hash")
            try:
                expected = _expected_hash(row)
            except ValueError as exc:
                v2_errors.append(str(exc))
                continue
            if expected != row.hash:
                v2_errors.append(f"hash mismatch id={row.id} version=2")
        link_errors, v2_head = _link_errors(
            v2_rows, version=HASH_VERSION_V2, genesis_prev=genesis
        )
        v2_errors.extend(link_errors)
        chains.append(
            ChainStatus(
                org_id=org_id,
                version=HASH_VERSION_V2,
                ok=not v2_errors,
                row_count=len(v2_rows),
                head=v2_head,
                genesis=genesis,
                errors=v2_errors,
            )
        )
    return VerifyReport(chains=chains)


def render_report(report: VerifyReport) -> str:
    """Text report. One block per tenant, then a single OK or FAIL line."""
    lines: list[str] = []
    by_org: dict[str, list[ChainStatus]] = {}
    order: list[str] = []
    for chain in report.chains:
        label = chain.org_label
        if label not in by_org:
            order.append(label)
            by_org[label] = []
        by_org[label].append(chain)
    for label in order:
        lines.append(f"org={label}")
        for chain in by_org[label]:
            state = "OK" if chain.ok else "BREAK"
            extras = ""
            if chain.genesis:
                extras += f" genesis={chain.genesis}"
            if chain.head:
                extras += f" head={chain.head}"
            lines.append(f"v{chain.version} {state} rows={chain.row_count}{extras}")
            for error in chain.errors:
                lines.append(f"  {error}")
    lines.append("OK" if report.ok else "FAIL")
    return "\n".join(lines) + "\n"
