# tests/test_session_revocation.py — S-02: sessions are revocable.
#
# These tests describe the QA repros. On main, logout leaves the access token
# alive, is_demo skips token_version, and a signed token with no tv (or with
# another org) is accepted. They must pass only after those branches are gone.

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text

from core.security import ALGORITHM, SECRET_KEY, create_access_token, get_current_user_stream
from core.tenant import set_tenant_context
from db.session import async_session_factory, database_ready

# Must match core.tenant.SYNTHETIC_DEMO_ORG_ID. Hard-coded so this file imports
# on a tree that does not have the constant yet.
_SANDBOX_ORG = "cortex-sandbox-demo"
_PASSWORD = "pytest-revoke-secure-12"


def _register(client: TestClient, label: str) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:12]
    email = f"pytest-s02-{label}-{suffix}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "company_name": f"S02 {label} {suffix}",
            "jurisdiction": "EU",
            "industry": "Technology",
            "email": email,
            "password": _PASSWORD,
            "full_name": f"S02 {label}",
        },
    )
    if response.status_code == 503:
        pytest.skip("registration unavailable (migrations / DB)")
    assert response.status_code == 200, response.text
    body = response.json()
    body["email"] = email
    body["password"] = _PASSWORD
    return body


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/token",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _claims(token: str) -> dict[str, object]:
    return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])


async def _set_org_demo(org_id: str, is_demo: bool) -> None:
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        await session.execute(
            text("UPDATE organizations SET is_demo = :flag WHERE id = :org_id"),
            {"flag": is_demo, "org_id": org_id},
        )
        await session.commit()


async def _bump_token_version(user_id: str, by: int) -> None:
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE users
                SET token_version = token_version + :by, updated_at = NOW()
                WHERE id = :id
                """
            ),
            {"by": by, "id": user_id},
        )
        await session.commit()


async def _set_active(user_id: str, active: bool) -> None:
    async with async_session_factory() as session:
        await session.execute(
            text("UPDATE users SET is_active = :active, updated_at = NOW() WHERE id = :id"),
            {"active": active, "id": user_id},
        )
        await session.commit()


def _change_password(client: TestClient, token: str, current: str, new: str) -> None:
    response = client.put(
        "/api/v1/auth/password",
        headers=_bearer(token),
        json={"current_password": current, "new_password": new},
    )
    assert response.status_code == 200, response.text


def _request(query: bytes, authorization: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if authorization:
        headers.append((b"authorization", authorization.encode()))
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/assessments/stream",
            "raw_path": b"/api/v1/assessments/stream",
            "query_string": query,
            "headers": headers,
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        }
    )


@pytest.mark.asyncio
async def test_logout_revokes_the_access_token(client: TestClient) -> None:
    """R-b: after logout the same access token is 401, and refresh stays 401."""
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "logout")
    access = registered["access_token"]
    refresh = registered["refresh_token"]
    headers = _bearer(access)

    ended = client.post(
        "/api/v1/auth/logout",
        headers=headers,
        json={"refresh_token": refresh},
    )
    assert ended.status_code == 200
    assert ended.json() == {"message": "Session ended"}

    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": refresh}).status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_a_second_device(client: TestClient) -> None:
    """Logout on device A rejects device B's access token and refresh token."""
    if not await database_ready():
        pytest.skip("database not reachable")

    device_a = _register(client, "device-a")
    device_b = _login(client, device_a["email"], device_a["password"])

    ended = client.post(
        "/api/v1/auth/logout",
        headers=_bearer(device_a["access_token"]),
        json={"refresh_token": device_a["refresh_token"]},
    )
    assert ended.status_code == 200

    assert client.get("/api/v1/auth/me", headers=_bearer(device_a["access_token"])).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(device_b["access_token"])).status_code == 401
    assert (
        client.post("/api/v1/auth/refresh", json={"refresh_token": device_b["refresh_token"]}).status_code
        == 401
    )
    assert (
        client.post("/api/v1/auth/refresh", json={"refresh_token": device_a["refresh_token"]}).status_code
        == 401
    )


@pytest.mark.asyncio
async def test_demo_org_password_change_revokes_old_access_token(client: TestClient) -> None:
    """R-c: a demo-org user's old token dies when password change bumps token_version.

    The non-demo control is first: that path already returned 401, and it must keep doing so.
    """
    if not await database_ready():
        pytest.skip("database not reachable")

    control = _register(client, "control")
    control_token = control["access_token"]
    _change_password(client, control_token, control["password"], control["password"] + "-next")
    assert client.get("/api/v1/auth/me", headers=_bearer(control_token)).status_code == 401

    demo = _register(client, "demo")
    await _set_org_demo(demo["org_id"], True)
    session = _login(client, demo["email"], demo["password"])
    claims = _claims(session["access_token"])
    assert claims["is_demo"] is True
    assert claims["tv"] == 1
    assert client.get("/api/v1/auth/me", headers=_bearer(session["access_token"])).status_code == 200

    _change_password(client, session["access_token"], demo["password"], demo["password"] + "-next")
    assert client.get("/api/v1/auth/me", headers=_bearer(session["access_token"])).status_code == 401


@pytest.mark.asyncio
async def test_demo_org_token_version_bump_revokes_old_access_token(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    demo = _register(client, "bump")
    await _set_org_demo(demo["org_id"], True)
    session = _login(client, demo["email"], demo["password"])
    assert _claims(session["access_token"])["is_demo"] is True
    assert client.get("/api/v1/auth/me", headers=_bearer(session["access_token"])).status_code == 200

    await _bump_token_version(str(_claims(session["access_token"])["sub"]), 10)
    assert client.get("/api/v1/auth/me", headers=_bearer(session["access_token"])).status_code == 401


@pytest.mark.asyncio
async def test_demo_org_deactivation_revokes_old_access_token(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    demo = _register(client, "inactive")
    await _set_org_demo(demo["org_id"], True)
    session = _login(client, demo["email"], demo["password"])
    assert _claims(session["access_token"])["is_demo"] is True
    assert client.get("/api/v1/auth/me", headers=_bearer(session["access_token"])).status_code == 200

    await _set_active(str(_claims(session["access_token"])["sub"]), False)
    assert client.get("/api/v1/auth/me", headers=_bearer(session["access_token"])).status_code == 401


@pytest.mark.asyncio
async def test_forged_is_demo_stale_tv_is_rejected(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "stale")
    claims = _claims(registered["access_token"])
    forged = create_access_token(
        {
            "sub": claims["sub"],
            "email": claims["email"],
            "org_id": claims["org_id"],
            "role": claims["role"],
            "is_demo": True,
            "tv": int(claims["tv"]) - 1,  # type: ignore[arg-type]
        }
    )
    assert client.get("/api/v1/auth/me", headers=_bearer(forged)).status_code == 401


@pytest.mark.asyncio
async def test_forged_token_without_tv_is_rejected(client: TestClient) -> None:
    """Legacy branch: a signed JWT with org_id and no tv claim is not a session."""
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "notv")
    claims = _claims(registered["access_token"])
    without_tv = create_access_token(
        {
            "sub": claims["sub"],
            "email": claims["email"],
            "org_id": claims["org_id"],
            "role": claims["role"],
        }
    )
    demo_without_tv = create_access_token(
        {
            "sub": claims["sub"],
            "email": claims["email"],
            "org_id": claims["org_id"],
            "role": claims["role"],
            "is_demo": True,
        }
    )
    assert client.get("/api/v1/auth/me", headers=_bearer(without_tv)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(demo_without_tv)).status_code == 401


@pytest.mark.asyncio
async def test_forged_is_demo_other_org_is_rejected(client: TestClient) -> None:
    """is_demo must not make /auth/me report an organisation the user does not belong to."""
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "other-org")
    claims = _claims(registered["access_token"])
    other_org = f"org-other-{uuid.uuid4().hex[:12]}"
    copied = create_access_token(
        {
            "sub": claims["sub"],
            "email": claims["email"],
            "org_id": other_org,
            "role": claims["role"],
            "is_demo": True,
            "tv": claims["tv"],
        }
    )
    copied_me = client.get("/api/v1/auth/me", headers=_bearer(copied))
    assert copied_me.status_code == 401

    stranger = create_access_token(
        {
            "sub": "synthetic-not-a-user",
            "org_id": other_org,
            "role": "ADMIN",
            "is_demo": True,
        }
    )
    stranger_me = client.get("/api/v1/auth/me", headers=_bearer(stranger))
    assert stranger_me.status_code == 401


@pytest.mark.asyncio
async def test_org_claim_that_disagrees_with_the_database_is_rejected(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "org-claim")
    claims = _claims(registered["access_token"])
    forged = create_access_token(
        {
            "sub": claims["sub"],
            "email": claims["email"],
            "org_id": f"org-mismatch-{uuid.uuid4().hex[:12]}",
            "role": claims["role"],
            "tv": claims["tv"],
        }
    )
    assert client.get("/api/v1/auth/me", headers=_bearer(forged)).status_code == 401

    # A matching session still works, and is_demo is the org flag, not the claim.
    assert client.get("/api/v1/auth/me", headers=_bearer(registered["access_token"])).status_code == 200
    flipped = create_access_token(
        {
            "sub": claims["sub"],
            "email": "forged@example.com",
            "org_id": claims["org_id"],
            "role": claims["role"],
            "tv": claims["tv"],
            "is_demo": True,
        }
    )
    me = client.get("/api/v1/auth/me", headers=_bearer(flipped))
    assert me.status_code == 200, me.text
    assert me.json()["org_id"] == claims["org_id"]
    assert me.json()["is_demo"] is False
    assert me.json()["email"] != "forged@example.com"


@pytest.mark.asyncio
async def test_forged_role_claim_is_rejected(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "role")
    claims = _claims(registered["access_token"])
    forged = create_access_token(
        {
            "sub": claims["sub"],
            "email": claims["email"],
            "org_id": claims["org_id"],
            "role": "VIEWER",
            "tv": claims["tv"],
        }
    )
    assert client.get("/api/v1/auth/me", headers=_bearer(forged)).status_code == 401


@pytest.mark.asyncio
async def test_query_token_is_rejected_and_sse_bearer_works(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "query")
    access = registered["access_token"]
    headers = _bearer(access)

    with_query = client.get("/api/v1/auth/me", headers=headers, params={"token": access})
    assert with_query.status_code == 401
    assert client.get("/api/v1/auth/me", params={"token": access}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200

    async with async_session_factory() as session:
        with pytest.raises(HTTPException) as rejected:
            await get_current_user_stream(
                _request(f"token={access}&org_id=x&frameworks=iso27001-2022".encode()),
                session,
            )
        assert rejected.value.status_code == 401

        principal = await get_current_user_stream(
            _request(b"org_id=x&frameworks=iso27001-2022", authorization=f"Bearer {access}"),
            session,
        )
        assert principal["org_id"] == registered["org_id"]
        assert principal["sub"] == _claims(access)["sub"]


@pytest.mark.asyncio
async def test_access_token_ttl_is_at_most_15_minutes_and_refresh_works(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    registered = _register(client, "ttl")
    assert int(registered["expires_in"]) <= 15 * 60
    issued = _claims(registered["access_token"])
    assert 0 < float(issued["exp"]) - time.time() <= 15 * 60 + 5

    refreshed = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": registered["refresh_token"]},
    )
    assert refreshed.status_code == 200, refreshed.text
    body = refreshed.json()
    assert int(body["expires_in"]) <= 15 * 60
    renewed = _claims(body["access_token"])
    assert 0 < float(renewed["exp"]) - time.time() <= 15 * 60 + 5
    assert client.get("/api/v1/auth/me", headers=_bearer(body["access_token"])).status_code == 200
    # The presented refresh token was rotated.
    assert (
        client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": registered["refresh_token"]},
        ).status_code
        == 401
    )


def test_synthetic_demo_principal_is_sandboxed_and_read_only(client: TestClient) -> None:
    login = client.post(
        "/api/v1/auth/token",
        data={"username": "ciso@astralabs.com", "password": "cortex-ciso-2026"},
    )
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["org_id"] == _SANDBOX_ORG
    me = client.get("/api/v1/auth/me", headers=_bearer(body["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["org_id"] == _SANDBOX_ORG

    forged = create_access_token(
        {
            "sub": "ciso@astralabs.com",
            "org_id": "org-victim-not-sandbox",
            "role": "ADMIN",
            "is_demo": True,
        }
    )
    assert client.get("/api/v1/auth/me", headers=_bearer(forged)).status_code == 401

    write = client.post(
        "/api/v1/learning/sessions",
        headers=_bearer(body["access_token"]),
        json={"org_id": _SANDBOX_ORG},
    )
    assert write.status_code == 403
