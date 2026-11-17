"""Partial cohort updates must change only the fields the client sent.

An omitted key stays as stored. An explicit null description clears that
NOT NULL column to an empty string. An explicit null name or status is
422. Cross-tenant patches stay 404 (unknown id in the caller's org) or
403 (explicit other org_id).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

_PASSWORD = "pytest-cohort-patch-12"


def _register(client: TestClient, label: str) -> tuple[dict[str, str], str]:
    suffix = uuid.uuid4().hex[:12]
    response = client.post(
        "/api/v1/auth/register",
        json={
            "company_name": f"Cohort Patch {label} {suffix}",
            "jurisdiction": "EU",
            "industry": "Technology",
            "email": f"pytest-cohort-{label}-{suffix}@example.com",
            "password": _PASSWORD,
            "full_name": f"Cohort {label}",
        },
    )
    if response.status_code == 503:
        pytest.skip("registration unavailable (migrations / DB)")
    assert response.status_code == 200, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['access_token']}"}, str(body["org_id"])


def _create_cohort(client: TestClient, headers: dict[str, str]) -> dict[str, object]:
    created = client.post(
        "/api/v1/instruction/cohorts",
        headers=headers,
        json={"name": "c1", "description": "d"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "c1"
    assert body["description"] == "d"
    assert body["status"] == "active"
    return body


def test_name_only_cohort_patch_keeps_description_and_status(
    client: TestClient, postgres_reachable: bool
) -> None:
    if not postgres_reachable:
        pytest.skip("database not reachable")
    headers, _org_id = _register(client, "name")
    created = _create_cohort(client, headers)
    cohort_id = created["id"]

    renamed = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"name": "renamed"},
    )
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert body["id"] == cohort_id
    assert body["name"] == "renamed"
    assert body["description"] == "d"
    assert body["status"] == "active"

    archived = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"status": "archived"},
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"
    assert archived.json()["name"] == "renamed"
    assert archived.json()["description"] == "d"


def test_description_only_cohort_patch_keeps_name(
    client: TestClient, postgres_reachable: bool
) -> None:
    if not postgres_reachable:
        pytest.skip("database not reachable")
    headers, _org_id = _register(client, "desc")
    created = _create_cohort(client, headers)
    cohort_id = created["id"]

    updated = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"description": "only-desc"},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["name"] == "c1"
    assert body["description"] == "only-desc"
    assert body["status"] == "active"

    cleared = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"description": ""},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["description"] == ""
    assert cleared.json()["name"] == "c1"


def test_explicit_null_description_clears_the_field(
    client: TestClient, postgres_reachable: bool
) -> None:
    if not postgres_reachable:
        pytest.skip("database not reachable")
    headers, _org_id = _register(client, "null-desc")
    created = _create_cohort(client, headers)
    cohort_id = created["id"]

    cleared = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"description": None},
    )
    assert cleared.status_code == 200, cleared.text
    body = cleared.json()
    assert body["description"] == ""
    assert body["name"] == "c1"
    assert body["status"] == "active"

    # A full body with an explicit null still clears, and still applies the
    # other fields that were sent.
    renamed = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"name": "renamed", "description": None, "status": "active"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["description"] == ""
    assert renamed.json()["name"] == "renamed"
    assert renamed.json()["status"] == "active"


def test_explicit_null_name_returns_422(
    client: TestClient, postgres_reachable: bool
) -> None:
    if not postgres_reachable:
        pytest.skip("database not reachable")
    headers, _org_id = _register(client, "null-name")
    created = _create_cohort(client, headers)
    cohort_id = created["id"]

    rejected = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"name": None},
    )
    assert rejected.status_code == 422, rejected.text

    rejected_status = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=headers,
        json={"status": None},
    )
    assert rejected_status.status_code == 422, rejected_status.text

    listed = client.get("/api/v1/instruction/cohorts", headers=headers)
    assert listed.status_code == 200, listed.text
    match = next(row for row in listed.json() if row["id"] == cohort_id)
    assert match["name"] == "c1"
    assert match["description"] == "d"
    assert match["status"] == "active"


def test_cross_org_cohort_patch_stays_not_found_or_forbidden(
    client: TestClient, postgres_reachable: bool
) -> None:
    if not postgres_reachable:
        pytest.skip("database not reachable")
    owner_headers, owner_org = _register(client, "owner")
    other_headers, _other_org = _register(client, "other")
    created = _create_cohort(client, owner_headers)
    cohort_id = created["id"]

    stolen = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}",
        headers=other_headers,
        json={"name": "stolen"},
    )
    assert stolen.status_code == 404, stolen.text

    forbidden = client.patch(
        f"/api/v1/instruction/cohorts/{cohort_id}?org_id={owner_org}",
        headers=other_headers,
        json={"name": "stolen"},
    )
    assert forbidden.status_code == 403, forbidden.text

    listed = client.get("/api/v1/instruction/cohorts", headers=owner_headers)
    assert listed.status_code == 200, listed.text
    match = next(row for row in listed.json() if row["id"] == cohort_id)
    assert match["name"] == "c1"
    assert match["description"] == "d"
    assert match["status"] == "active"
