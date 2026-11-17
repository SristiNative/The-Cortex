# tests/test_password_reset.py — Admin-issued reset links [S-04].

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from structlog.testing import capture_logs

import core.password_reset as password_reset
from core.audit_fabric import append_audit_log as real_append_audit_log
from db.session import database_ready

_ROOT = Path(__file__).resolve().parents[1]
_CLI = _ROOT / "scripts" / "issue_password_reset.py"


async def _require_db() -> None:
    if not await database_ready():
        pytest.skip("database not reachable")


def _password() -> str:
    return f"pw-{uuid.uuid4().hex}-A1"


def _connect():
    import psycopg2

    raw = os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql", 1)
    parsed = urlsplit(raw)
    return psycopg2.connect(
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 5432,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        dbname=parsed.path.lstrip("/"),
    )


def _user_id(email: str) -> str:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE lower(email) = lower(%s)", (email,))
            row = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    assert row is not None
    return str(row[0])


def _token_version(user_id: str) -> int:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT token_version FROM users WHERE id = %s", (user_id,))
            row = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    assert row is not None
    return int(row[0])


def _reset_rows(user_id: str) -> list[tuple[str, bool, datetime]]:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT token_hash, used_at IS NOT NULL, expires_at
                FROM password_reset_tokens
                WHERE user_id = %s
                ORDER BY created_at ASC
                """,
                (user_id,),
            )
            rows = [(str(r[0]), bool(r[1]), r[2]) for r in cur.fetchall()]
        conn.commit()
    finally:
        conn.close()
    return rows


def _audit_rows(org_id: str, user_id: str) -> list[tuple[str, str, str]]:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.current_org', %s, false)", (org_id,))
            cur.execute(
                """
                SELECT action, org_id, payload::text
                FROM audit_log
                WHERE org_id = %s
                  AND resource_id = %s
                  AND action IN ('auth.password_reset', 'auth.password_reset.issued')
                ORDER BY created_at ASC
                """,
                (org_id, user_id),
            )
            rows = [(str(r[0]), str(r[1]), str(r[2])) for r in cur.fetchall()]
        conn.commit()
    finally:
        conn.close()
    return rows


def _register(client: TestClient, label: str) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:12]
    email = f"s04-{label}-{suffix}@example.invalid"
    password = _password()
    response = client.post(
        "/api/v1/auth/register",
        json={
            "company_name": f"S04 {label} {suffix}",
            "jurisdiction": "EU",
            "industry": "Technology",
            "email": email,
            "password": password,
            "full_name": f"S04 {label}",
        },
    )
    if response.status_code == 503:
        pytest.skip("registration unavailable (migrations / DB)")
    assert response.status_code == 200, response.text
    body = response.json()
    body["email"] = email
    body["password"] = password
    body["user_id"] = _user_id(email)
    return body


def _headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


def _issue(client: TestClient, access_token: str, user_id: str):
    return client.post(
        f"/api/v1/auth/users/{user_id}/password-reset",
        headers=_headers(access_token),
        json={},
    )


def _token_from_issue(payload: dict[str, str]) -> str:
    path = payload["reset_path"]
    marker = "#token="
    assert marker in path
    assert "?token=" not in path
    token = path.split(marker, 1)[1]
    assert len(token) >= 20
    return token


def _redeem(client: TestClient, token: str, new_password: str):
    return client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": new_password},
    )


def _login(client: TestClient, email: str, password: str):
    return client.post("/api/v1/auth/token", data={"username": email, "password": password})


def _lock_row(email: str) -> tuple[int, object]:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT failed_login_attempts, locked_until
                FROM users
                WHERE lower(email) = lower(%s)
                """,
                (email,),
            )
            row = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    assert row is not None
    return int(row[0]), row[1]


@pytest.mark.asyncio
async def test_admin_issued_reset_replaces_password_and_sessions(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _require_db()
    calls: list[str] = []
    if hasattr(password_reset, "revoke_all_sessions"):
        real_revoke = password_reset.revoke_all_sessions

        async def _spy(session, user_id: str):  # type: ignore[no-untyped-def]
            calls.append(user_id)
            return await real_revoke(session, user_id)

        monkeypatch.setattr(password_reset, "revoke_all_sessions", _spy)

    admin = _register(client, "flow")
    assert _token_version(admin["user_id"]) == 1
    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    token = _token_from_issue(issued.json())
    new_password = _password()
    redeemed = _redeem(client, token, new_password)
    assert redeemed.status_code == 200, redeemed.text
    assert calls == [admin["user_id"]]
    assert _token_version(admin["user_id"]) == 2

    old_me = client.get("/api/v1/auth/me", headers=_headers(admin["access_token"]))
    assert old_me.status_code == 401
    old_refresh = client.post("/api/v1/auth/refresh", json={"refresh_token": admin["refresh_token"]})
    assert old_refresh.status_code == 401
    old_login = _login(client, admin["email"], admin["password"])
    assert old_login.status_code == 401
    new_login = _login(client, admin["email"], new_password)
    assert new_login.status_code == 200, new_login.text
    new_me = client.get(
        "/api/v1/auth/me",
        headers=_headers(new_login.json()["access_token"]),
    )
    assert new_me.status_code == 200


@pytest.mark.asyncio
async def test_reset_clears_a_durable_login_lock(client: TestClient) -> None:
    """A locked account can sign in with the new password, and the lock row is gone."""
    await _require_db()
    from api.auth import LOGIN_MAX_ATTEMPTS

    admin = _register(client, "locked")
    for _ in range(LOGIN_MAX_ATTEMPTS):
        failed = _login(client, admin["email"], "not-the-password")
        assert failed.status_code == 401, failed.text
    attempts, locked_until = _lock_row(admin["email"])
    assert attempts >= LOGIN_MAX_ATTEMPTS
    assert locked_until is not None
    refused = _login(client, admin["email"], admin["password"])
    assert refused.status_code == 403, refused.text

    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    new_password = _password()
    redeemed = _redeem(client, _token_from_issue(issued.json()), new_password)
    assert redeemed.status_code == 200, redeemed.text

    attempts_after, locked_after = _lock_row(admin["email"])
    assert attempts_after == 0
    assert locked_after is None
    signed_in = _login(client, admin["email"], new_password)
    assert signed_in.status_code == 200, signed_in.text


@pytest.mark.asyncio
async def test_reset_token_is_single_use(client: TestClient) -> None:
    await _require_db()
    admin = _register(client, "once")
    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    token = _token_from_issue(issued.json())
    first_password = _password()
    second_password = _password()
    assert _redeem(client, token, first_password).status_code == 200
    reused = _redeem(client, token, second_password)
    assert reused.status_code == 400
    assert _login(client, admin["email"], first_password).status_code == 200
    assert _login(client, admin["email"], second_password).status_code == 401


@pytest.mark.asyncio
async def test_expired_reset_token_is_rejected(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _require_db()
    admin = _register(client, "expired")
    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    token = _token_from_issue(issued.json())

    real_datetime = password_reset.datetime

    class _Ahead(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def]
            return real_datetime.now(tz) + timedelta(hours=2)

    monkeypatch.setattr(password_reset, "datetime", _Ahead)
    rejected = _redeem(client, token, _password())
    assert rejected.status_code == 400
    assert _login(client, admin["email"], admin["password"]).status_code == 200


@pytest.mark.asyncio
async def test_new_reset_link_invalidates_the_previous_one(client: TestClient) -> None:
    await _require_db()
    admin = _register(client, "rotate")
    first = _issue(client, admin["access_token"], admin["user_id"])
    assert first.status_code == 200, first.text
    second = _issue(client, admin["access_token"], admin["user_id"])
    assert second.status_code == 200, second.text
    first_token = _token_from_issue(first.json())
    second_token = _token_from_issue(second.json())
    assert first_token != second_token
    assert _redeem(client, first_token, _password()).status_code == 400
    new_password = _password()
    assert _redeem(client, second_token, new_password).status_code == 200
    assert _login(client, admin["email"], new_password).status_code == 200


@pytest.mark.asyncio
async def test_reset_token_is_stored_only_as_a_hash(client: TestClient) -> None:
    await _require_db()
    admin = _register(client, "hash")
    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    token = _token_from_issue(issued.json())
    rows = _reset_rows(admin["user_id"])
    assert len(rows) == 1
    token_hash, used, _expires = rows[0]
    assert used is False
    assert token_hash == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token not in token_hash
    assert token_hash != token


@pytest.mark.asyncio
async def test_password_reset_audit_row_has_the_user_org(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _require_db()
    import core.tenant as tenant_mod

    observed: list[tuple[str, str | None, str | None, int]] = []
    bound: list[tuple[int, str]] = []
    real_bind = tenant_mod.set_tenant_context

    async def _bind(session, bound_org: str) -> None:  # type: ignore[no-untyped-def]
        bound.append((id(session), bound_org))
        await real_bind(session, bound_org)

    async def _spy(session, **kwargs):  # type: ignore[no-untyped-def]
        if hasattr(password_reset, "append_audit_log"):
            current = (
                await session.execute(text("SELECT current_setting('app.current_org', true)"))
            ).scalar_one()
            observed.append(
                (
                    str(kwargs.get("event_type") or kwargs.get("action")),
                    None if current is None else str(current),
                    None if kwargs.get("org_id") is None else str(kwargs.get("org_id")),
                    id(session),
                )
            )
        return await real_append_audit_log(session, **kwargs)

    monkeypatch.setattr(tenant_mod, "set_tenant_context", _bind)
    if hasattr(password_reset, "append_audit_log"):
        monkeypatch.setattr(password_reset, "append_audit_log", _spy)

    admin = _register(client, "audit")
    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    token = _token_from_issue(issued.json())
    redeemed = _redeem(client, token, _password())
    assert redeemed.status_code == 200, redeemed.text

    assert [(item[0], item[1], item[2]) for item in observed] == [
        ("auth.password_reset.issued", admin["org_id"], admin["org_id"]),
        ("auth.password_reset", admin["org_id"], admin["org_id"]),
    ]
    for _event, _current, _org, session_id in observed:
        assert (session_id, admin["org_id"]) in bound
    rows = _audit_rows(admin["org_id"], admin["user_id"])
    assert [row[0] for row in rows] == ["auth.password_reset.issued", "auth.password_reset"]
    assert {row[1] for row in rows} == {admin["org_id"]}
    for _action, _org, payload in rows:
        assert token not in payload
        assert token[:12] not in payload


@pytest.mark.asyncio
async def test_cross_org_admin_cannot_issue_a_reset(client: TestClient) -> None:
    await _require_db()
    left = _register(client, "left")
    right = _register(client, "right")
    own = _issue(client, left["access_token"], left["user_id"])
    assert own.status_code == 200, own.text
    foreign = _issue(client, left["access_token"], right["user_id"])
    assert foreign.status_code == 404
    assert _reset_rows(right["user_id"]) == []


@pytest.mark.asyncio
async def test_non_admin_cannot_issue_a_reset(client: TestClient) -> None:
    await _require_db()
    admin = _register(client, "admin")
    analyst_email = f"s04-analyst-{uuid.uuid4().hex[:12]}@example.invalid"
    analyst_password = _password()
    invite = client.post(
        "/api/v1/auth/invite",
        headers=_headers(admin["access_token"]),
        json={"email": analyst_email, "full_name": "Analyst", "role": "ANALYST"},
    )
    assert invite.status_code == 200, invite.text
    accepted = client.post(
        "/api/v1/auth/accept-invite",
        json={
            "token": invite.json()["token"],
            "password": analyst_password,
            "full_name": "Analyst",
            "email": analyst_email,
        },
    )
    assert accepted.status_code == 200, accepted.text
    denied = _issue(client, accepted.json()["access_token"], admin["user_id"])
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_forgot_password_does_not_issue_a_token(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _require_db()
    monkeypatch.setenv("CORTEX_DEBUG_RESET_LINK", "1")
    admin = _register(client, "forgot")
    before = len(_reset_rows(admin["user_id"]))
    with capture_logs() as logs:
        response = client.post("/api/v1/auth/forgot-password", json={"email": admin["email"]})
    assert response.status_code == 200, response.text
    message = response.json()["message"].lower()
    assert "administrator" in message
    assert "reset instructions have been recorded" not in message
    assert len(_reset_rows(admin["user_id"])) == before
    blob = json.dumps(logs, default=str)
    assert "token_preview" not in blob


@pytest.mark.asyncio
async def test_reset_token_is_not_logged_when_debug_flag_is_unset(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _require_db()
    monkeypatch.delenv("CORTEX_DEBUG_RESET_LINK", raising=False)
    admin = _register(client, "quiet")
    with capture_logs() as logs:
        issued = _issue(client, admin["access_token"], admin["user_id"])
        assert issued.status_code == 200, issued.text
        token = _token_from_issue(issued.json())
        redeemed = _redeem(client, token, _password())
        assert redeemed.status_code == 200, redeemed.text
    captured = capsys.readouterr()
    blob = json.dumps(logs, default=str) + captured.out + captured.err
    _logs_omit_reset_secret(blob, token)


@pytest.mark.asyncio
async def test_debug_flag_unset_omits_token_from_api_and_cli_logs(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Criterion 4: neither the admin issue/redeem path nor the CLI logs the secret.

    The CLI's own stdout still prints the link. That is the handoff, not a log.
    """
    await _require_db()
    monkeypatch.delenv("CORTEX_DEBUG_RESET_LINK", raising=False)
    admin = _register(client, "both-quiet")

    with capture_logs() as logs:
        issued = _issue(client, admin["access_token"], admin["user_id"])
        assert issued.status_code == 200, issued.text
        api_token = _token_from_issue(issued.json())
        redeemed = _redeem(client, api_token, _password())
        assert redeemed.status_code == 200, redeemed.text
    captured = capsys.readouterr()
    _logs_omit_reset_secret(
        json.dumps(logs, default=str) + captured.out + captured.err,
        api_token,
    )

    env = os.environ.copy()
    env["PYTHONPATH"] = str(_ROOT)
    env.pop("CORTEX_DEBUG_RESET_LINK", None)
    proc = subprocess.run(
        [sys.executable, str(_CLI), "--admin-email", admin["email"], "--user-email", admin["email"]],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    delivery = [line for line in proc.stdout.splitlines() if line.startswith("reset_path=")]
    assert len(delivery) == 1
    cli_token = delivery[0].split("#token=", 1)[1]
    assert cli_token in delivery[0]
    _logs_omit_reset_secret(_cli_log_text(proc.stdout, proc.stderr), cli_token)


@pytest.mark.asyncio
async def test_cli_issues_a_link_for_an_admin_of_the_same_org(client: TestClient) -> None:
    await _require_db()
    assert _CLI.is_file()
    admin = _register(client, "cli")
    other = _register(client, "cli-other")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_ROOT)
    env.pop("CORTEX_DEBUG_RESET_LINK", None)
    proc = subprocess.run(
        [sys.executable, str(_CLI), "--admin-email", admin["email"], "--user-email", admin["email"]],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    line = next(item for item in proc.stdout.splitlines() if item.startswith("reset_path="))
    token = line.split("#token=", 1)[1]
    _logs_omit_reset_secret(_cli_log_text(proc.stdout, proc.stderr), token)
    new_password = _password()
    assert _redeem(client, token, new_password).status_code == 200
    assert _login(client, admin["email"], new_password).status_code == 200

    denied = subprocess.run(
        [sys.executable, str(_CLI), "--admin-email", other["email"], "--user-email", admin["email"]],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert denied.returncode != 0
    assert "#token=" not in denied.stdout
    assert token not in denied.stderr


@pytest.mark.asyncio
async def test_reset_ttl_defaults_to_60_minutes_and_is_configurable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _require_db()
    monkeypatch.delenv("CORTEX_PASSWORD_RESET_TTL_MINUTES", raising=False)
    admin = _register(client, "ttl")
    issued = _issue(client, admin["access_token"], admin["user_id"])
    assert issued.status_code == 200, issued.text
    assert issued.json()["ttl_minutes"] == 60
    default_left = _minutes_until(issued.json()["expires_at"])
    assert 59 <= default_left <= 61

    monkeypatch.setenv("CORTEX_PASSWORD_RESET_TTL_MINUTES", "15")
    shorter = _issue(client, admin["access_token"], admin["user_id"])
    assert shorter.status_code == 200, shorter.text
    assert shorter.json()["ttl_minutes"] == 15
    short_left = _minutes_until(shorter.json()["expires_at"])
    assert 14 <= short_left <= 16
    rows = _reset_rows(admin["user_id"])
    assert len(rows) == 1
    stored_left = _minutes_until(rows[0][2].isoformat())
    assert 14 <= stored_left <= 16


def _logs_omit_reset_secret(log_text: str, token: str) -> None:
    """A log line must not carry the secret, a prefix of it, or a preview field."""
    assert token not in log_text
    assert token[:12] not in log_text
    assert "token_preview" not in log_text.lower()


def _cli_log_text(stdout: str, stderr: str) -> str:
    """stderr plus any stdout that is not the link handoff.

    ``reset_path=`` and ``expires_at=`` are the administrator's copy of the
    link. They are not log lines.
    """
    other_stdout = [
        line
        for line in stdout.splitlines()
        if not line.startswith(("reset_path=", "expires_at="))
    ]
    return stderr + "\n" + "\n".join(other_stdout)


def _minutes_until(iso: str) -> float:
    expires_at = datetime.fromisoformat(iso)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return (expires_at - datetime.now(timezone.utc)).total_seconds() / 60
