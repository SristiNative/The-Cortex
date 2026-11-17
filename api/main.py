# api/main.py — FastAPI app for the Astra learning product.

from __future__ import annotations

import os
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Callable
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from api.errors import (
    error_body,
    json_error,
    request_validation_exception_handler,
    sqlalchemy_exception_handler,
    starlette_http_exception_handler,
    unhandled_exception_handler,
)
from api.auth import router as auth_router
from api.limits import limiter
from api.organisations import router as organisations_router
from api.skills import router as skills_router
from api.learning import router as learning_router
from api.curriculum import router as curriculum_router
from api.diagnostic import router as diagnostic_router
from api.instruction import router as instruction_router
from core.circuit_breaker import load_circuit_breaker_states_from_db
from core.audit_fabric import audit_fabric
from core.agents.option_order import require_shuffle_key
from core.environment import is_production_environment
from db.session import (
    assert_application_role_is_rls_safe,
    assert_schema_current,
    database_ready,
    expected_schema_version,
)

_MAX_BODY_BYTES = int(os.getenv("CORTEX_MAX_BODY_BYTES", str(2 * 1024 * 1024)))
_CSRF_PROTECT = os.getenv("CORTEX_CSRF_PROTECT", "0").lower() in ("1", "true", "yes")
_HTTPS_ENABLED = os.getenv("CORTEX_HTTPS_ENABLED", "").lower() in ("1", "true", "yes")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Opaque choice ids are HMAC-derived. Production must not serve a single
    # request if that key was never installed.
    require_shuffle_key()
    await assert_application_role_is_rls_safe()
    await assert_schema_current()
    await audit_fabric.load_tail()
    await load_circuit_breaker_states_from_db()

    from core.agents.model import log_resolved_agent_provider

    log_resolved_agent_provider()

    yield


app = FastAPI(
    title="Astra GRC Community Edition API",
    version="1.1.0",
    lifespan=lifespan,
)
app.state.limiter = limiter


async def _rate_limit_envelope_handler(request: Request, exc: RateLimitExceeded) -> Response:
    return json_error(
        "TOO_MANY_REQUESTS",
        str(getattr(exc, "detail", "rate limit exceeded")),
        429,
    )


app.add_exception_handler(RateLimitExceeded, _rate_limit_envelope_handler)
app.add_exception_handler(RequestValidationError, request_validation_exception_handler)
app.add_exception_handler(SQLAlchemyError, sqlalchemy_exception_handler)
app.add_exception_handler(StarletteHTTPException, starlette_http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=()",
        )
        if request.url.path.startswith("/api/") or request.url.path in ("/health", "/ready"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'none'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'",
            )
        if is_production_environment() and _HTTPS_ENABLED:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        if request.url.path in {
            "/api/v1/auth/token",
            "/api/v1/auth/refresh",
            "/api/v1/auth/register",
            "/api/v1/auth/accept-invite",
            "/api/v1/auth/logout",
        }:
            response.headers.setdefault("Cache-Control", "no-store")
        return response


class RequestBodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject oversized bodies using Content-Length (first-line DoS mitigation)."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return await call_next(request)
        cl = request.headers.get("content-length")
        if cl:
            try:
                n = int(cl)
                if n > _MAX_BODY_BYTES:
                    return json_error(
                        "PAYLOAD_TOO_LARGE",
                        f"Request body exceeds maximum of {_MAX_BODY_BYTES} bytes",
                        413,
                    )
            except ValueError:
                pass
        return await call_next(request)


class CsrfProtectionMiddleware(BaseHTTPMiddleware):
    """Optional double-submit CSRF when ``CORTEX_CSRF_PROTECT=1``. JWT Bearer clients skip (no cookie)."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if not _CSRF_PROTECT:
            return await call_next(request)
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return await call_next(request)
        path = request.url.path.split("?", 1)[0]
        if not path.startswith("/api/"):
            return await call_next(request)
        auth = (request.headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            return await call_next(request)
        cookie = request.cookies.get("cortex_csrf")
        hdr = request.headers.get("x-csrf-token") or request.headers.get("X-CSRF-Token")
        if cookie and hdr and secrets.compare_digest(cookie, hdr):
            return await call_next(request)
        return json_error(
            "FORBIDDEN",
            "CSRF validation failed — send X-CSRF-Token matching cortex_csrf cookie or use Authorization Bearer",
            403,
        )


class ApiVersionEnforcementMiddleware(BaseHTTPMiddleware):
    """Reject ``/api/...`` routes that are not under ``/api/v1`` (non-versioned paths are not supported)."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if request.method == "OPTIONS":
            return await call_next(request)
        path = request.url.path.split("?", 1)[0]
        if not path.startswith("/api/"):
            return await call_next(request)
        if path == "/api/v1" or path.startswith("/api/v1/"):
            return await call_next(request)
        return JSONResponse(
            status_code=404,
            content=error_body(
                "NOT_FOUND",
                "API routes require the /api/v1 prefix (for example /api/v1/learning/scenarios).",
            ),
        )


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Propagate X-Request-ID for log/trace correlation (client-supplied or generated)."""

    _HEADER = "X-Request-ID"

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        incoming = request.headers.get("x-request-id")
        rid = incoming.strip() if incoming else ""
        if not rid:
            rid = str(uuid.uuid4())
        response = await call_next(request)
        response.headers[self._HEADER] = rid
        return response


def _validated_origin(value: str) -> str:
    origin = value.strip().rstrip("/")
    parsed = urlparse(origin)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or "*" in origin
    ):
        raise RuntimeError("FRONTEND_URL must be an explicit http(s) origin")
    return origin


_frontend = _validated_origin(os.getenv("FRONTEND_URL", "http://localhost:3000"))
_development_origins = [
    "http://localhost:5173",
    "http://localhost:3000",
    "http://localhost:3001",
    "http://localhost:3002",
    "http://localhost:3003",
    "http://localhost:3004",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:3001",
    "http://127.0.0.1:3002",
    "http://127.0.0.1:3003",
    "http://127.0.0.1:3004",
]
_cors_origins = [_frontend]
if not is_production_environment():
    _cors_origins = list(dict.fromkeys([*_development_origins, _frontend]))

app.add_middleware(SlowAPIMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(ApiVersionEnforcementMiddleware)
app.add_middleware(CsrfProtectionMiddleware)
app.add_middleware(RequestBodySizeLimitMiddleware)

# Astra product API boundary. Operational Cortex routers remain in the repository
# for compatibility work but are intentionally not exposed by this application.
app.include_router(auth_router, prefix="/api/v1")
app.include_router(organisations_router)
app.include_router(skills_router, prefix="/api/v1/skills")
app.include_router(learning_router)
app.include_router(curriculum_router)
app.include_router(diagnostic_router)
app.include_router(instruction_router)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: process is up (does not check Postgres)."""
    return {"status": "ok"}


@app.get("/ready", response_model=None)
async def ready() -> dict[str, str] | JSONResponse:
    """Readiness requires both Postgres connectivity and the manifest head."""
    if not await database_ready():
        return json_error(
            "SERVICE_UNAVAILABLE",
            "Database is not reachable",
            503,
        )
    try:
        await assert_schema_current()
    except Exception:
        return json_error(
            "SERVICE_UNAVAILABLE",
            "Database migrations are incomplete",
            503,
        )
    return {
        "status": "ready",
        "database": "ok",
        "schema": expected_schema_version(),
    }
