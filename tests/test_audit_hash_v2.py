# tests/test_audit_hash_v2.py — S-07: v2 covers actor, tenant and timestamp.
#
# v1 stays a closed chain. The first v2 row of a tenant uses a per-tenant genesis
# prev_hash and must not point at a v1 hash. These tests are written so they fail
# on the pre-v2 writer: a v1 hash does not change when actor, org_id or created_at
# changes, and append_audit_log used to set app.current_org itself.

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from core.audit_fabric import append_audit_log, canonical_payload_json, compute_entry_hash
from core.tenant import set_tenant_context
from db.session import async_session_factory, database_ready

ROOT = Path(__file__).resolve().parents[1]
_TEXT = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40)


def _org() -> str:
    return f"org-v2-{uuid.uuid4().hex[:12]}"


def _verify(org_id: str) -> subprocess.CompletedProcess[str]:
    dsn = os.environ.get(
        "DATABASE_URL",
        "postgresql+asyncpg://cortex_app:cortex-dev@127.0.0.1:5432/cortex",
    )
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "verify_audit_chain.py"),
            "--org",
            org_id,
            "--dsn",
            dsn,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )


async def _require_db() -> None:
    if not await database_ready():
        pytest.skip("database not reachable")


async def _insert_v1(org_id: str, *, action: str = "legacy.event") -> str:
    """A closed v1 row, hashed the way rows written before v2 were hashed."""
    payload = {"kind": "legacy"}
    payload_json = canonical_payload_json(payload)
    digest = compute_entry_hash(
        action=action,
        resource_type="legacy",
        resource_id="v1",
        payload_json=payload_json,
        prev_hash=None,
    )
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        await session.execute(
            text(
                """
                INSERT INTO audit_log (
                    org_id, actor, action, resource_type, resource_id,
                    payload, hash, prev_hash, created_at, hash_version
                )
                VALUES (
                    :org_id, 'legacy-actor', :action, 'legacy', 'v1',
                    CAST(:payload AS jsonb), :hash, NULL, NOW(), 1
                )
                """
            ),
            {"org_id": org_id, "action": action, "payload": payload_json, "hash": digest},
        )
        await session.commit()
    return digest


async def _append(org_id: str, *, action: str, actor: str = "auditor", prev: str | None = None) -> str:
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        digest = await append_audit_log(
            session,
            action=action,
            resource_type="audit",
            resource_id="row",
            org_id=org_id,
            actor=actor,
            payload={"action": action},
            prev_hash_override=prev,
        )
        await session.commit()
    return digest


async def _rows(org_id: str) -> list[dict]:
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        result = await session.execute(
            text(
                """
                SELECT id::text AS id, org_id, actor, action, resource_type, resource_id,
                       payload, hash, prev_hash, created_at, hash_version
                FROM audit_log
                WHERE org_id = :org_id
                ORDER BY created_at, id
                """
            ),
            {"org_id": org_id},
        )
        return [dict(row) for row in result.mappings().all()]


def _open_superuser():
    """Migration superuser in CI; local peer superuser via sudo is handled by the caller."""
    import psycopg2

    candidates = []
    if os.environ.get("PGUSER"):
        candidates.append(
            {
                "host": os.environ.get("PGHOST", "127.0.0.1"),
                "port": int(os.environ.get("PGPORT", "5432")),
                "user": os.environ["PGUSER"],
                "password": os.environ.get("PGPASSWORD", ""),
                "dbname": os.environ.get("PGDATABASE", "cortex"),
            }
        )
    for password in ("cortex-dev", "cortex_ci_test"):
        candidates.append(
            {
                "host": os.environ.get("PGHOST", "127.0.0.1"),
                "port": int(os.environ.get("PGPORT", "5432")),
                "user": "cortex",
                "password": password,
                "dbname": os.environ.get("PGDATABASE", "cortex"),
            }
        )
    for kwargs in candidates:
        try:
            conn = psycopg2.connect(**kwargs)
        except Exception:
            continue
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            is_super = bool(cur.fetchone()[0])
        if is_super:
            return conn
        conn.close()
    return None


def _assignment(column: str, prev_hash: str | None) -> str:
    if column == "actor":
        return "actor = actor || '-tampered'"
    if column == "org_id":
        return "org_id = org_id || '-moved'"
    if column == "created_at":
        return "created_at = created_at + interval '1 hour'"
    if column == "prev_hash":
        if not prev_hash or not re.fullmatch(r"[0-9a-f]{64}", prev_hash):
            raise AssertionError("prev_hash tamper needs a 64-hex hash")
        return f"prev_hash = '{prev_hash}'"
    raise AssertionError(column)


def _tamper(row_id: str, column: str, *, prev_hash: str | None = None) -> None:
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", row_id):
        raise AssertionError(f"unexpected audit id {row_id!r}")
    assignment = _assignment(column, prev_hash)
    conn = _open_superuser()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                # The append-only trigger is what stops this in production.
                # A superuser who disables it is the threat the hash has to catch.
                cur.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
                cur.execute(f"UPDATE audit_log SET {assignment} WHERE id = %s", (row_id,))
                if cur.rowcount != 1:
                    raise RuntimeError(f"superuser update touched {cur.rowcount} rows")
                cur.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
            conn.commit()
            return
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    sql = (
        "ALTER TABLE audit_log DISABLE TRIGGER USER; "
        f"UPDATE audit_log SET {assignment} WHERE id = '{row_id}'; "
        "ALTER TABLE audit_log ENABLE TRIGGER USER;"
    )
    completed = subprocess.run(
        ["sudo", "-u", "postgres", "psql", "-d", "cortex", "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.fail(f"superuser tamper failed: {completed.stderr}")


@given(blob=_TEXT, cut_a=st.integers(min_value=0, max_value=40), cut_b=st.integers(min_value=0, max_value=40))
@settings(max_examples=200, deadline=None)
def test_different_field_splits_never_share_a_preimage(blob: str, cut_a: int, cut_b: int) -> None:
    """Two ways of cutting the same text must not encode to the same bytes.

    A pipe join fails this: ``a|b`` + ``c`` and ``a`` + ``b|c`` are identical.
    The length prefix is what makes the v2 preimage unambiguous.
    """
    from core.audit_fabric import length_prefixed_join

    left_at = cut_a % (len(blob) + 1)
    right_at = cut_b % (len(blob) + 1)
    left = (blob[:left_at], blob[left_at:])
    right = (blob[:right_at], blob[right_at:])
    same_fields = left == right
    same_bytes = length_prefixed_join(left) == length_prefixed_join(right)
    assert same_fields is same_bytes


def test_pipe_join_collides_where_the_length_prefix_does_not() -> None:
    from core.audit_fabric import length_prefixed_join

    assert "|".join(("a|b", "c")) == "|".join(("a", "b|c"))
    assert length_prefixed_join(("a|b", "c")) != length_prefixed_join(("a", "b|c"))


@pytest.mark.asyncio
async def test_mismatched_org_context_is_rejected() -> None:
    await _require_db()
    org_a = _org()
    org_b = _org()
    async with async_session_factory() as session:
        await set_tenant_context(session, org_a)
        with pytest.raises(Exception) as exc_info:
            await append_audit_log(
                session,
                action="context.probe",
                org_id=org_b,
                actor="auditor",
                payload={"org_id": org_b},
            )
        await session.rollback()
    assert type(exc_info.value).__name__ == "AuditOrgContextError"


@pytest.mark.asyncio
async def test_v2_chain_starts_at_genesis_and_not_at_v1() -> None:
    await _require_db()
    org_id = _org()
    legacy_hash = await _insert_v1(org_id)
    await _append(org_id, action="v2.first", actor="auditor")
    rows = await _rows(org_id)
    v2_rows = [row for row in rows if int(row["hash_version"]) == 2]
    assert v2_rows, "rows written after the upgrade must be hash_version 2"
    assert v2_rows[0]["prev_hash"] != legacy_hash
    from core.audit_fabric import v2_genesis_prev_hash

    assert v2_rows[0]["prev_hash"] == v2_genesis_prev_hash(org_id)
    proc = _verify(org_id)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v1 OK" in proc.stdout
    assert "v2 OK rows=1" in proc.stdout
    assert proc.stdout.strip().endswith("OK")


@pytest.mark.asyncio
async def test_prev_hash_override_cannot_link_v2_to_v1() -> None:
    await _require_db()
    org_id = _org()
    legacy_hash = await _insert_v1(org_id)
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        with pytest.raises(Exception) as exc_info:
            await append_audit_log(
                session,
                action="v2.forced",
                org_id=org_id,
                actor="auditor",
                payload={},
                prev_hash_override=legacy_hash,
            )
        await session.rollback()
    assert type(exc_info.value).__name__ == "AuditChainLinkError"


@pytest.mark.asyncio
async def test_verifier_reports_a_v2_row_whose_prev_hash_was_pointed_at_v1() -> None:
    await _require_db()
    org_id = _org()
    legacy_hash = await _insert_v1(org_id)
    await _append(org_id, action="v2.first", actor="auditor")
    rows = await _rows(org_id)
    v2_rows = [row for row in rows if int(row["hash_version"]) == 2]
    assert v2_rows
    _tamper(v2_rows[0]["id"], "prev_hash", prev_hash=legacy_hash)
    proc = _verify(org_id)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "links to a v1 hash" in proc.stdout
    assert "v1 OK" in proc.stdout
    assert "FAIL" in proc.stdout


@pytest.mark.asyncio
async def test_created_at_is_the_value_that_was_hashed() -> None:
    await _require_db()
    fixed = datetime(2024, 6, 1, 12, 0, 0, 0, tzinfo=timezone.utc)
    # core/__init__.py binds the name audit_fabric to the instance, which hides
    # the submodule. Patch the module object the writer actually calls.
    writer = importlib.import_module("core.audit_fabric")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(writer, "_utcnow", lambda: fixed)
    try:
        org_id = _org()
        await _append(org_id, action="v2.clock", actor="auditor")
    finally:
        monkeypatch.undo()
    rows = await _rows(org_id)
    assert rows and int(rows[0]["hash_version"]) == 2
    from core.audit_fabric import canonical_timestamp, compute_entry_hash_v2

    stored = canonical_timestamp(rows[0]["created_at"])
    assert stored == "2024-06-01T12:00:00.000000+00:00"
    payload_json = canonical_payload_json({"action": "v2.clock"})
    assert (
        compute_entry_hash_v2(
            org_id=org_id,
            actor="auditor",
            created_at=stored,
            action="v2.clock",
            resource_type="audit",
            resource_id="row",
            payload_json=payload_json,
            prev_hash=rows[0]["prev_hash"],
        )
        == rows[0]["hash"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("column", ["actor", "org_id", "created_at"])
async def test_editing_actor_org_or_timestamp_breaks_the_verifier(column: str) -> None:
    """A superuser who disables the append-only trigger must still be caught."""
    await _require_db()
    org_id = _org()
    await _append(org_id, action="v2.only", actor="auditor")
    rows = await _rows(org_id)
    assert len(rows) == 1
    _tamper(rows[0]["id"], column)
    checked = f"{org_id}-moved" if column == "org_id" else org_id
    proc = _verify(checked)
    # Exit 1 with a v2 hash mismatch. Exit 0 means the field was not covered
    # (the v1 bug). Exit 2 means the verifier could not read the chain.
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "version=2" in proc.stdout
    assert "BREAK" in proc.stdout
    assert proc.stdout.strip().endswith("FAIL")


def test_verifier_cli_is_read_only() -> None:
    source = (ROOT / "scripts" / "verify_audit_chain.py").read_text(encoding="utf-8")
    lowered = source.lower()
    for verb in ("insert ", "update ", "delete ", "truncate "):
        assert verb not in lowered
    assert "default_transaction_read_only" in source
