# api/limits.py — shared SlowAPI limiter for auth and other sensitive routes.

from __future__ import annotations

import hashlib
import ipaddress
import os
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import jwt
from fastapi import Request
from jwt.exceptions import InvalidTokenError
from slowapi import Limiter

# Same budget the login route has always advertised. Two keys share it:
# source address, and the account being attempted.
LOGIN_RATE_LIMIT = "10/minute"


def _env_enabled(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def _allow_list_entries() -> list[str]:
    raw = os.getenv("FORWARDED_ALLOW_IPS", "").strip()
    if not raw or raw == "*":
        return []
    return [item.strip() for item in raw.split(",") if item.strip() and item.strip() != "*"]


def _is_trusted_proxy(host: str) -> bool:
    """True when host is in FORWARDED_ALLOW_IPS (literal, address, or CIDR)."""
    if not host:
        return False
    literals: set[str] = set()
    addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in _allow_list_entries():
        if "/" in item:
            try:
                networks.append(ipaddress.ip_network(item, strict=False))
            except ValueError:
                literals.add(item)
            continue
        try:
            addresses.add(ipaddress.ip_address(item))
        except ValueError:
            literals.add(item)
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return host in literals
    if parsed in addresses:
        return True
    return any(parsed in network for network in networks)


def _hop_host(value: str) -> str:
    text = value.strip().strip('"')
    if not text:
        return ""
    if text.startswith("["):
        end = text.find("]")
        if end != -1:
            return text[1:end]
    if text.count(":") == 1:
        host, port = text.rsplit(":", 1)
        if port.isdigit():
            return host
    return text


def _forwarded_hops(header: str) -> list[str]:
    return [host for part in header.split(",") if (host := _hop_host(part))]


def _client_from_forwarded(header: str) -> str:
    """Client attested by the trusted proxy: the rightmost hop that is not itself a proxy.

    Proxies append the peer they accepted. Walking from the right and skipping
    addresses in FORWARDED_ALLOW_IPS ignores a caller-supplied prefix. When the
    proxy overwrites the header, that attested peer is the only hop.
    """
    hops = _forwarded_hops(header)
    if not hops:
        return ""
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop):
            return hop
    return hops[0]


def client_ip_rate_limit_key(request: Request) -> str:
    """
    Key anonymous traffic by the direct peer unless a trusted proxy is explicit.

    Blindly accepting the first X-Forwarded-For hop lets callers rotate a header
    to evade auth throttles. With CORTEX_TRUST_PROXY_HEADERS set, the bucket is
    the last hop the trusted proxy attests. If FORWARDED_ALLOW_IPS is set, the
    TCP peer must sit on that list; otherwise the header is ignored.
    """
    peer = request.client.host if request.client else ""
    if _env_enabled("CORTEX_TRUST_PROXY_HEADERS"):
        raw_allow = os.getenv("FORWARDED_ALLOW_IPS", "").strip()
        peer_trusted = (not raw_allow) or raw_allow == "*" or _is_trusted_proxy(peer)
        if peer_trusted:
            hop = _client_from_forwarded(request.headers.get("x-forwarded-for", ""))
            if hop:
                return hop
    return peer or "unknown"


def normalise_login_account(username: str) -> str:
    """Fold case and the legacy admin alias so one account cannot rotate buckets."""
    cleaned = username.strip().lower()
    if cleaned == "admin":
        return "admin@astralabs.com"
    return cleaned


def _username_from_request(request: Request) -> str:
    """Read the login username after FastAPI has parsed the form body.

    SlowAPI checks decorated routes after dependency injection, so the form is
    already cached. The body fallback covers a caller that hit the key earlier.
    """
    form = getattr(request, "_form", None)
    if form is not None:
        value = form.get("username")
        if value:
            return str(value)
    body = getattr(request, "_body", None)
    if isinstance(body, bytes) and body:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type.lower():
            return ""
        parsed = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
        values = parsed.get("username") or []
        if values:
            return values[0]
    return ""


def login_account_rate_limit_key(request: Request) -> str:
    """Key login attempts by the target account, independent of source address.

    One address must not spray many accounts (the IP limit). Many addresses
    must not hammer one account (this key). Missing usernames share a bucket.
    """
    account = normalise_login_account(_username_from_request(request))
    return f"acct:{account or 'unknown'}"


def authenticated_rate_limit_key(request: Request) -> str:
    """Key expensive authenticated work by tenant and principal, never spoofable headers."""
    principal = getattr(request.state, "rate_limit_principal", None)
    if not isinstance(principal, dict):
        # SlowAPI's middleware checks limits before FastAPI resolves auth
        # dependencies. Verify the signed token here so untrusted claims never
        # become attacker-selected buckets. SSE may carry the token in query.
        token = ""
        authorization = request.headers.get("Authorization", "")
        if authorization.startswith("Bearer "):
            token = authorization[7:].strip()
        if not token:
            token = request.query_params.get("token", "").strip()
        if token:
            from core.security import ALGORITHM, SECRET_KEY

            try:
                principal = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            except InvalidTokenError:
                principal = None
    if isinstance(principal, dict):
        org_id = str(principal.get("org_id") or "").strip()
        principal_id = str(
            principal.get("user_id")
            or principal.get("sub")
            or principal.get("api_key_id")
            or principal.get("email")
            or ""
        ).strip()
        if org_id and principal_id:
            return f"org:{org_id}:principal:{principal_id}"
        if org_id:
            return f"org:{org_id}"
    api_key = request.headers.get("X-API-Key", "").strip()
    if api_key:
        digest = hashlib.sha256(api_key.encode()).hexdigest()
        return f"api-key:{digest}"
    return f"ip:{client_ip_rate_limit_key(request)}"


# Pytest + shared TestClient exhaust auth limits — set CORTEX_DISABLE_RATE_LIMIT=1 in tests.
_rate_limits_enabled = os.getenv("CORTEX_DISABLE_RATE_LIMIT", "").lower() not in ("1", "true", "yes")
limiter = Limiter(key_func=client_ip_rate_limit_key, enabled=_rate_limits_enabled)


def limit_login_by_ip(func: Callable[..., Any]) -> Callable[..., Any]:
    """Per-source login budget. Uses the proxy-attested client address."""
    return limiter.limit(LOGIN_RATE_LIMIT)(func)


def limit_login_by_account(func: Callable[..., Any]) -> Callable[..., Any]:
    """Per-account login budget. Independent of how many source addresses try it."""
    return limiter.limit(LOGIN_RATE_LIMIT, key_func=login_account_rate_limit_key)(func)
