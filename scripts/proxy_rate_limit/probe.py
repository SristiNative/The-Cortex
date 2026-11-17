# Probe used by scripts/verify_proxy_rate_limits.sh.
# Same login decorators as api.auth.login, without Postgres.

from __future__ import annotations

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from api.limits import (
    client_ip_rate_limit_key,
    limit_login_by_account,
    limit_login_by_ip,
    limiter,
)

app = FastAPI()
app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def _limited(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/auth/token")
@limit_login_by_account
@limit_login_by_ip
async def login(request: Request, username: str = Form(default="")) -> JSONResponse:
    response = JSONResponse({"detail": "Invalid email or password"}, status_code=401)
    # Lets the compose check see the address nginx actually forwarded.
    response.headers["X-Rate-Limit-Key"] = client_ip_rate_limit_key(request)
    response.headers["X-Seen-XFF"] = request.headers.get("x-forwarded-for", "")
    return response


app.add_middleware(SlowAPIMiddleware)
