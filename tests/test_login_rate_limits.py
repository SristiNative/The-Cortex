"""Login limits are per client IP and per normalised account.

These tests build a tiny app around the same decorators the login route uses.
The full API lifespan needs Postgres; the limiter decision does not.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from api.limits import (
    client_ip_rate_limit_key,
    limit_login_by_account,
    limit_login_by_ip,
    limiter,
    login_account_rate_limit_key,
)


def _build_login_app() -> FastAPI:
    app = FastAPI()
    app.state.limiter = limiter

    @app.exception_handler(RateLimitExceeded)
    async def _limited(request: Request, exc: RateLimitExceeded) -> JSONResponse:
        return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)

    @app.post("/api/v1/auth/token")
    @limit_login_by_account
    @limit_login_by_ip
    async def login(request: Request, username: str = Form(default="")) -> JSONResponse:
        return JSONResponse({"detail": "Invalid email or password"}, status_code=401)

    # Added after the route so it runs before the route, matching api.main.
    app.add_middleware(SlowAPIMiddleware)
    return app


# Built once. Re-applying the decorators would register a second copy of each
# limit and every request would consume the bucket twice.
_LOGIN_APP = _build_login_app()


@pytest.fixture
def login_app(monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    monkeypatch.delenv("CORTEX_TRUST_PROXY_HEADERS", raising=False)
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    previous = limiter.enabled
    limiter.enabled = True
    limiter.reset()
    try:
        yield _LOGIN_APP
    finally:
        limiter.reset()
        limiter.enabled = previous


def _post(app: FastAPI, ip: str, username: str) -> int:
    with TestClient(app, client=(ip, 40000)) as client:
        response = client.post(
            "/api/v1/auth/token",
            data={"username": username, "password": "nope"},
        )
    return response.status_code


def test_login_route_registers_ip_and_account_limits() -> None:
    import inspect

    import api.auth  # noqa: F401 — decorators register on import

    limits = limiter._route_limits["api.auth.login"]
    key_funcs = [item.key_func for item in limits]
    assert client_ip_rate_limit_key in key_funcs
    assert login_account_rate_limit_key in key_funcs
    # Wrappers must still expose the login dependencies (S-03 edits that body).
    signature = inspect.signature(api.auth.login)
    assert "request" in signature.parameters
    assert "form_data" in signature.parameters
    assert "session" in signature.parameters


def test_one_ip_cannot_spray_accounts_and_many_ips_cannot_hammer_one(
    login_app: FastAPI,
) -> None:
    account = "target@example.com"
    many_ips = [f"203.0.113.{index}" for index in range(1, 12)]
    ip_statuses = [_post(login_app, ip, account) for ip in many_ips]
    assert ip_statuses[:10] == [401] * 10
    assert ip_statuses[10] == 429

    limiter.reset()
    spray = [_post(login_app, "198.51.100.10", f"user{index}@example.com") for index in range(11)]
    assert spray[:10] == [401] * 10
    assert spray[10] == 429


def test_login_account_bucket_uses_normalised_email(login_app: FastAPI) -> None:
    mixed_case = [_post(login_app, f"203.0.113.{index}", "User@Example.COM") for index in range(1, 11)]
    folded = _post(login_app, "203.0.113.11", "user@example.com")
    assert mixed_case == [401] * 10
    assert folded == 429

    limiter.reset()
    alias = [_post(login_app, f"198.51.100.{index}", "Admin") for index in range(1, 11)]
    canonical = _post(login_app, "198.51.100.11", "admin@astralabs.com")
    assert alias == [401] * 10
    assert canonical == 429


def test_verify_sh_runs_the_proxy_rate_limit_stack() -> None:
    from pathlib import Path

    script = (Path(__file__).resolve().parents[1] / "scripts" / "verify.sh").read_text(encoding="utf-8")
    assert "verify_proxy_rate_limits.sh" in script
    assert "proxy-limit" in script


def test_release_proxy_identity_is_pinned() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    nginx = (root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    compose = (root / "release" / "compose.yml").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")

    assert "proxy_set_header X-Forwarded-For $remote_addr;" in nginx
    assert "$proxy_add_x_forwarded_for" not in nginx
    assert "--proxy-headers" in dockerfile
    assert "--forwarded-allow-ips" in dockerfile
    assert "172.28.10.0/24" in dockerfile
    assert 'CORTEX_TRUST_PROXY_HEADERS: "1"' in compose
    assert "172.28.10.0/24" in compose
    assert "single API process only" in readme
