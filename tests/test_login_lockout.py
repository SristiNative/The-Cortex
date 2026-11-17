# tests/test_login_lockout.py — Durable failed-login lockout and auth audit events.
#
# QA repro (R-a) against main: six wrong passwords each return 401, a fresh
# session still shows failed_login_attempts=0 and locked_until NULL, and the
# correct password is accepted. get_db rolls the request transaction back when
# login raises, which drops the counter, the lock, and any audit row written
# there. These tests run with the live rate limiter enabled; the rest of the
# suite turns it off via CORTEX_DISABLE_RATE_LIMIT before import.

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import api.auth as auth_api
from db.session import async_session_factory, database_ready

LOCK_EMAIL = "lock@example.invalid"
LOCK_PASSWORD = "Lockout-Valid-1"
WRONG_PASSWORD = "wrong-password"

_AUTH_ACTIONS = (
    "auth.login.failure",
    "auth.login.success",
    "auth.lockout",
    "auth.unlock",
)


@pytest.fixture(autouse=True)
def rate_limits_enabled(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Re-enable the process-wide limiter for this module only."""
    from api.limits import limiter

    monkeypatch.setattr(limiter, "enabled", True)
    reset = getattr(limiter, "reset", None)
    if callable(reset):
        reset()
    yield limiter
    if callable(reset):
        reset()


async def _db_up() -> None:
    if not await database_ready():
        pytest.skip("database not reachable")


async def _purge_email(email: str) -> None:
    async with async_session_factory() as session:
        await session.execute(text("DELETE FROM users WHERE email = :email"), {"email": email})
        await session.commit()


async def _fresh_user(email: str) -> dict[str, Any]:
    """Read lockout columns on a new connection, after the request session ended."""
    async with async_session_factory() as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id::text AS id,
                           org_id::text AS org_id,
                           failed_login_attempts,
                           locked_until
                    FROM users
                    WHERE email = :email
                    """
                ),
                {"email": email},
            )
        ).mappings().one()
        return dict(row)


async def _auth_events(org_id: str) -> list[dict[str, Any]]:
    async with async_session_factory() as session:
        await session.execute(
            text("SELECT set_config('app.current_org', :org_id, true)"),
            {"org_id": org_id},
        )
        rows = (
            await session.execute(
                text(
                    """
                    SELECT action, org_id::text AS org_id, actor, resource_id
                    FROM audit_log
                    WHERE org_id = :org_id
                      AND action = ANY(:actions)
                    ORDER BY created_at ASC, id ASC
                    """
                ),
                {"org_id": org_id, "actions": list(_AUTH_ACTIONS)},
            )
        ).mappings().all()
        return [dict(row) for row in rows]


def _count(events: list[dict[str, Any]], action: str) -> int:
    return sum(1 for event in events if event["action"] == action)


def _register(client: TestClient, email: str, password: str, company: str) -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "company_name": company,
            "jurisdiction": "EU",
            "industry": "Technology",
            "email": email,
            "password": password,
            "full_name": "Lockout Test",
        },
    )
    if response.status_code == 503:
        pytest.skip("registration unavailable (migrations / DB)")
    assert response.status_code == 200, response.status_code
    return response.json()


def _login(client: TestClient, email: str, password: str) -> Any:
    return client.post(
        "/api/v1/auth/token",
        data={"username": email, "password": password},
    )


@pytest.mark.asyncio
async def test_qa_repro_lockout_survives_401_and_refuses_correct_password(
    client: TestClient,
    rate_limits_enabled: Any,
) -> None:
    """R-a: six wrong passwords, then the correct one, observed in a fresh session."""
    await _db_up()
    assert rate_limits_enabled.enabled is True
    assert auth_api.LOGIN_MAX_ATTEMPTS == 5

    await _purge_email(LOCK_EMAIL)
    try:
        registered = _register(client, LOCK_EMAIL, LOCK_PASSWORD, "Lockout QA")
        org_id = str(registered["org_id"])
        wrong_attempts = auth_api.LOGIN_MAX_ATTEMPTS + 1

        observed: list[tuple[int, bool]] = []
        locked_until_values: list[Any] = []
        statuses: list[int] = []
        for _ in range(wrong_attempts):
            failed = _login(client, LOCK_EMAIL, WRONG_PASSWORD)
            statuses.append(failed.status_code)
            row = await _fresh_user(LOCK_EMAIL)
            observed.append((int(row["failed_login_attempts"]), row["locked_until"] is not None))
            locked_until_values.append(row["locked_until"])

        correct = _login(client, LOCK_EMAIL, LOCK_PASSWORD)
        after_correct = await _fresh_user(LOCK_EMAIL)
        events = await _auth_events(org_id)

        expected = [
            (n, n >= auth_api.LOGIN_MAX_ATTEMPTS) for n in range(1, wrong_attempts + 1)
        ]
        problems: list[str] = []
        if statuses != [401] * wrong_attempts:
            problems.append(f"wrong-password statuses {statuses}, expected six 401s")
        if observed != expected:
            problems.append(f"fresh-session counters {observed}, expected {expected}")
        if locked_until_values[4] is None or locked_until_values[5] != locked_until_values[4]:
            problems.append("sixth failure extended or failed to keep the active lock")
        if correct.status_code != 403:
            problems.append(
                f"correct password returned {correct.status_code}, expected 403 while locked"
            )
        else:
            message = str(correct.json().get("error", {}).get("message", ""))
            if "Account temporarily locked" not in message:
                problems.append(f"lockout message missing: {message}")
            retry_after = correct.headers.get("retry-after")
            if retry_after is None or int(retry_after) < 1:
                problems.append(f"Retry-After missing or invalid: {retry_after}")
        if int(after_correct["failed_login_attempts"]) != wrong_attempts:
            problems.append(
                "correct password changed failed_login_attempts while the account was locked"
            )
        if after_correct["locked_until"] is None:
            problems.append("correct password cleared locked_until")
        if _count(events, "auth.login.failure") < wrong_attempts:
            problems.append(
                f"auth.login.failure count {_count(events, 'auth.login.failure')}"
            )
        if _count(events, "auth.lockout") < 1:
            problems.append("auth.lockout row missing")
        if any(event["org_id"] != org_id for event in events):
            problems.append("auth event org_id does not match the user")
        assert not problems, "; ".join(problems)
    finally:
        await _purge_email(LOCK_EMAIL)


@pytest.mark.asyncio
async def test_known_login_failure_binds_user_org(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An existing account's failure is audited in that account's organisation."""
    await _db_up()
    import core.tenant as tenant_mod

    email = f"lock-bind-{uuid.uuid4().hex[:12]}@example.invalid"
    registered = _register(client, email, LOCK_PASSWORD, "Lockout Bind")
    org_id = str(registered["org_id"])
    bound: list[str] = []
    real_bind = tenant_mod.set_tenant_context

    async def spy(session: object, bound_org: str) -> None:
        bound.append(bound_org)
        await real_bind(session, bound_org)  # type: ignore[arg-type]

    monkeypatch.setattr(tenant_mod, "set_tenant_context", spy)
    failed = _login(client, email, WRONG_PASSWORD)
    assert failed.status_code == 401, failed.status_code
    assert org_id in bound
    failures = [
        event for event in await _auth_events(org_id) if event["action"] == "auth.login.failure"
    ]
    assert len(failures) == 1
    assert failures[0]["org_id"] == org_id
    await _purge_email(email)


@pytest.mark.asyncio
async def test_lockout_audit_reads_org_on_the_writer_connection(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """app.current_org is set on the lockout connection, in the audit transaction.

    set_config(..., true) is per connection and per transaction. Binding the
    request's get_db session would not satisfy S-07, which checks the session
    that runs the INSERT. This reads current_setting on that session before
    append_audit_log can set the GUC itself.
    """
    await _db_up()
    email = f"lock-conn-{uuid.uuid4().hex[:12]}@example.invalid"
    registered = _register(client, email, LOCK_PASSWORD, "Lockout Connection")
    org_id = str(registered["org_id"])

    security_session_ids: set[int] = set()
    real_factory = auth_api.async_session_factory

    class _TrackFactory:
        def __init__(self) -> None:
            self._cm = real_factory()

        async def __aenter__(self) -> Any:
            session = await self._cm.__aenter__()
            security_session_ids.add(id(session))
            return session

        async def __aexit__(self, *exc: object) -> None:
            await self._cm.__aexit__(*exc)

    monkeypatch.setattr(auth_api, "async_session_factory", lambda: _TrackFactory())

    observed: list[tuple[int, str, str]] = []
    real_append = auth_api.append_audit_log

    async def spy(session: Any, **kwargs: Any) -> str:
        current = (
            await session.execute(text("SELECT current_setting('app.current_org', true)"))
        ).scalar_one()
        observed.append(
            (
                id(session),
                "" if current is None else str(current),
                str(kwargs.get("event_type") or kwargs.get("action") or ""),
            )
        )
        return await real_append(session, **kwargs)

    monkeypatch.setattr(auth_api, "append_audit_log", spy)

    for _ in range(auth_api.LOGIN_MAX_ATTEMPTS):
        failed = _login(client, email, WRONG_PASSWORD)
        assert failed.status_code == 401, failed.status_code

    login_events = [
        row for row in observed if row[2] in {"auth.login.failure", "auth.lockout"}
    ]
    assert any(row[2] == "auth.login.failure" for row in login_events)
    assert any(row[2] == "auth.lockout" for row in login_events)
    assert security_session_ids, "lockout did not open its own connection"
    for session_id, current_org, _event in login_events:
        assert session_id in security_session_ids
        assert current_org == org_id
    await _purge_email(email)


@pytest.mark.asyncio
async def test_login_succeeds_after_lock_expires_and_audits_success(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _db_up()
    if hasattr(auth_api, "LOGIN_LOCKOUT_BASE_SECONDS"):
        monkeypatch.setattr(auth_api, "LOGIN_LOCKOUT_BASE_SECONDS", 1)
    email = f"lock-expiry-{uuid.uuid4().hex[:12]}@example.invalid"
    password = LOCK_PASSWORD
    registered = _register(client, email, password, "Lockout Expiry")
    org_id = str(registered["org_id"])

    for _ in range(auth_api.LOGIN_MAX_ATTEMPTS):
        failed = _login(client, email, WRONG_PASSWORD)
        assert failed.status_code == 401

    row = await _fresh_user(email)
    assert row["failed_login_attempts"] == auth_api.LOGIN_MAX_ATTEMPTS
    locked_until = row["locked_until"]
    assert locked_until is not None
    if locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)
    remaining = (locked_until - datetime.now(timezone.utc)).total_seconds()
    assert remaining < 10, "expiry test expected a short lock window"
    await asyncio.sleep(max(0.0, remaining) + 1.0)

    success = _login(client, email, password)
    assert success.status_code == 200, success.status_code
    assert success.json().get("access_token")
    cleared = await _fresh_user(email)
    assert int(cleared["failed_login_attempts"]) == 0
    assert cleared["locked_until"] is None
    events = await _auth_events(org_id)
    assert _count(events, "auth.login.success") == 1
    assert events[-1]["org_id"] == org_id
    await _purge_email(email)


def test_lockout_backoff_is_time_boxed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert hasattr(auth_api, "_lockout_seconds")
    monkeypatch.setattr(auth_api, "LOGIN_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(auth_api, "LOGIN_LOCKOUT_BASE_SECONDS", 60)
    monkeypatch.setattr(auth_api, "LOGIN_LOCKOUT_MAX_MINUTES", 15)
    assert auth_api._lockout_seconds(4) == 0
    assert auth_api._lockout_seconds(5) == 60
    assert auth_api._lockout_seconds(6) == 120
    assert auth_api._lockout_seconds(7) == 240
    assert auth_api._lockout_seconds(40) == 15 * 60


@pytest.mark.asyncio
async def test_admin_unlock_clears_lock_for_same_org_only(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _db_up()
    if hasattr(auth_api, "LOGIN_LOCKOUT_BASE_SECONDS"):
        monkeypatch.setattr(auth_api, "LOGIN_LOCKOUT_BASE_SECONDS", 3600)
        monkeypatch.setattr(auth_api, "LOGIN_LOCKOUT_MAX_MINUTES", 120)

    suffix = uuid.uuid4().hex[:12]
    admin_email = f"unlock-admin-{suffix}@example.invalid"
    learner_email = f"unlock-learner-{suffix}@example.invalid"
    other_email = f"unlock-other-{suffix}@example.invalid"
    password = LOCK_PASSWORD

    admin = _register(client, admin_email, password, f"Unlock Org {suffix}")
    org_id = str(admin["org_id"])
    admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
    invite = client.post(
        "/api/v1/auth/invite",
        headers=admin_headers,
        json={"email": learner_email, "role": "ANALYST", "full_name": "Locked Learner"},
    )
    assert invite.status_code == 200, invite.status_code
    accepted = client.post(
        "/api/v1/auth/accept-invite",
        json={
            "token": invite.json()["token"],
            "password": password,
            "email": learner_email,
            "full_name": "Locked Learner",
        },
    )
    assert accepted.status_code == 200, accepted.status_code
    listed = client.get("/api/v1/auth/users", headers=admin_headers)
    assert listed.status_code == 200, listed.status_code
    learner_id = next(
        user["id"] for user in listed.json()["users"] if user["email"] == learner_email
    )

    for _ in range(auth_api.LOGIN_MAX_ATTEMPTS):
        failed = _login(client, learner_email, WRONG_PASSWORD)
        assert failed.status_code == 401
    locked = await _fresh_user(learner_email)
    assert int(locked["failed_login_attempts"]) == auth_api.LOGIN_MAX_ATTEMPTS
    assert locked["locked_until"] is not None

    learner_headers = {"Authorization": f"Bearer {accepted.json()['access_token']}"}
    denied = client.post(f"/api/v1/auth/users/{learner_id}/unlock", headers=learner_headers)
    assert denied.status_code == 403

    other = _register(client, other_email, password, f"Other Org {suffix}")
    other_headers = {"Authorization": f"Bearer {other['access_token']}"}
    cross = client.post(f"/api/v1/auth/users/{learner_id}/unlock", headers=other_headers)
    assert cross.status_code == 404
    still_locked = await _fresh_user(learner_email)
    assert still_locked["locked_until"] is not None

    unlocked = client.post(f"/api/v1/auth/users/{learner_id}/unlock", headers=admin_headers)
    assert unlocked.status_code == 200, unlocked.status_code
    assert unlocked.json()["unlocked"] is True
    cleared = await _fresh_user(learner_email)
    assert int(cleared["failed_login_attempts"]) == 0
    assert cleared["locked_until"] is None

    success = _login(client, learner_email, password)
    assert success.status_code == 200, success.status_code
    events = await _auth_events(org_id)
    assert _count(events, "auth.unlock") == 1
    assert all(event["org_id"] == org_id for event in events if event["action"] == "auth.unlock")


@pytest.mark.asyncio
async def test_wrong_password_is_503_when_lockout_write_fails(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _db_up()
    assert hasattr(auth_api, "_commit_failed_login")

    async def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("lockout store unavailable")

    monkeypatch.setattr(auth_api, "_commit_failed_login", boom)
    email = f"lock-write-{uuid.uuid4().hex[:12]}@example.invalid"
    _register(client, email, LOCK_PASSWORD, "Lockout Write")
    failed = _login(client, email, WRONG_PASSWORD)
    assert failed.status_code == 503, failed.status_code
    row = await _fresh_user(email)
    assert int(row["failed_login_attempts"]) == 0
    assert row["locked_until"] is None
    await _purge_email(email)
