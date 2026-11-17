# tests/test_tenant_isolation.py — Org A JWT cannot read org B resources.

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from core.tenant import DEMO_ORG_ID, resolve_writable_org_id
from tests.db_tokens import ensure_access_token


def test_cross_tenant_posture_request_returns_403(client: TestClient) -> None:
    """A real session for org-a must not access /organisations/org-b/posture."""
    user_id = str(uuid.uuid4())
    token = ensure_access_token(
        user_id=user_id,
        org_id="org-tenant-a-pytest",
        role="ADMIN",
        email=f"{user_id}@tenant-a.example",
    )
    r = client.get(
        "/api/v1/organisations/org-tenant-b-other/posture",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403


def test_cross_tenant_org_profile_returns_403(client: TestClient) -> None:
    user_id = str(uuid.uuid4())
    token = ensure_access_token(
        user_id=user_id,
        org_id="org-tenant-a-pytest",
        role="ADMIN",
        email=f"{user_id}@tenant-a.example",
    )
    r = client.get(
        "/api/v1/organisations/org-tenant-b-other",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403


def test_non_demo_tenant_cannot_mutate_shared_demo_org() -> None:
    with pytest.raises(HTTPException) as exc:
        resolve_writable_org_id({"org_id": "org-tenant-a"}, DEMO_ORG_ID)
    assert exc.value.status_code == 403


def test_demo_principal_can_mutate_own_demo_org() -> None:
    assert (
        resolve_writable_org_id({"org_id": DEMO_ORG_ID}, DEMO_ORG_ID)
        == DEMO_ORG_ID
    )
